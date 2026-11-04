import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import useRegisteredEditor from "../../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../../context/InputRecoveryContext";
import { useAuth } from "../../context/AuthContext";
import { api } from "../../lib/api";
import { privilegedSessionCode } from "../../lib/privilegedSession";

// FF-42-R006: emergency access to one barn. The founder's rules (27 Oct 2026, row A4): super_admin only, after a fresh
// second factor, with a written reason, read only, for 60 minutes; the barn's owner and managers are told the reason
// without the operator's name; reviewed within 7 days, by the operator if need be. The grant is read through Assist.

const BASE = "/admin/break-glass/grants";
const REASON_MIN = 5;
const REASON_MAX = 1000;
const REVIEW_MIN = 10;
const REVIEW_MAX = 2000;
const UNCONFIRMED = "We couldn't confirm that went through. Check the list below before trying again.";

const when = (iso) => { const d = iso ? new Date(iso) : null; return d && !Number.isNaN(d.getTime()) ? d.toLocaleString() : "—"; };
const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return (detail && detail.message) || (typeof detail === "string" && detail) || fallback;
};
// Only an answer from the server proves nothing happened. With no answer, or a server error, it may have landed.
const unconfirmed = (error) => !error?.response || error.response.status >= 500;
const stateOf = (grant) => {
  if (grant.status === "open") return `Open until ${when(grant.expires_at)}`;
  if (grant.status === "pending_audit") return "Opening";
  return `Closed ${when(grant.closed_at)}`;
};
const reviewOf = (grant) => {
  if (grant.review_status === "reviewed") return `Reviewed ${when(grant.reviewed_at)}`;
  if (grant.review_status !== "pending") return "No review needed";
  return `${new Date(grant.review_due_at) < new Date() ? "Review overdue since" : "Review due by"} ${when(grant.review_due_at)}`;
};

const Section = ({ title, children, testId }) => (
  <section className="rounded-xl border border-slate-200 bg-white p-4" data-testid={testId}>
    <div className="text-[11px] tracking-[0.2em] uppercase text-slate-500 mb-2">{title}</div>
    {children}
  </section>
);

// Each form keeps its own draft, so what's typed for one thing can't reach another. A draft is cleared only once the
// write is known to have landed, and a refused or unconfirmed one stays. Nothing here sends a second time by itself.
function OpenAccess({ checking, attempt, onSent }) {
  const [form, setForm] = useState({ barnId: "", reason: "" });
  const editor = useRegisteredEditor({ adapter: "admin_emergency_access_editor", subjectId: "open", form,
    setForm: (v) => setForm({ barnId: v.barnId || "", reason: v.reason || "" }), label: "Emergency access request",
    onLock: () => setForm({ barnId: "", reason: "" }) });
  const set = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));
  const submit = async (e) => {
    e.preventDefault();
    if (!form.barnId.trim()) { toast.error("Enter the barn id."); return; }
    if (form.reason.trim().length < REASON_MIN) { toast.error("Say why this access is needed."); return; }
    if (editor.locked) return;
    const opened = await attempt(() => api.post(BASE, { barn_id: form.barnId.trim(), reason: form.reason.trim() }, editor.requestConfig),
      "Emergency access is open.", "Enter your authenticator code in the box that opened, then press Open access again. Nothing was opened yet.");
    if (opened) { await editor.recovery.complete(); onSent(); }
  };
  return (
    <>
      <RecoveryStatus recovery={editor.recovery} />
      <form onSubmit={submit} className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <input value={form.barnId} onChange={set("barnId")} placeholder="Barn id" aria-label="Barn id" maxLength={100} className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-access-barn" />
        <input value={form.reason} onChange={set("reason")} placeholder="Why this is needed" aria-label="Why this is needed, which the barn sees" maxLength={REASON_MAX} className="sm:col-span-2 border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-access-reason" />
        <button type="submit" disabled={checking || editor.locked} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="emergency-access-submit">Open access</button>
      </form>
      <p className="text-[12px] text-slate-500 mt-2">The barn sees your reason. Once it&apos;s open, read the records in <Link to="/admin/portal/assist" className="underline">Assist</Link>.</p>
    </>
  );
}

function ReviewGrant({ grant, checking, attempt, onSent }) {
  const [summary, setSummary] = useState("");
  const editor = useRegisteredEditor({ adapter: "admin_emergency_access_editor", subjectId: grant.id, form: { summary },
    setForm: (v) => setSummary(v.summary || ""), label: "Emergency access review", onLock: () => setSummary("") });
  const submit = async () => {
    if (summary.trim().length < REVIEW_MIN) { toast.error("Say what was looked at and why it was needed."); return; }
    if (editor.locked) return;
    const saved = await attempt(() => api.post(`${BASE}/${grant.id}/review`, { summary: summary.trim() }, editor.requestConfig), "Review recorded.");
    if (saved) { await editor.recovery.complete(); onSent(); }
  };
  return (
    <div className="space-y-2 pt-1">
      <RecoveryStatus recovery={editor.recovery} />
      {/* eslint-disable-next-line jsx-a11y/no-autofocus -- the Review button that opened this has gone */}
      <textarea autoFocus value={summary} onChange={(e) => setSummary(e.target.value)} rows={3} maxLength={REVIEW_MAX} aria-label={`What was looked at at ${grant.barn_name || grant.barn_id}, and why it was needed`} placeholder="What was looked at and why it was needed" className="w-full border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-review-summary" />
      <button type="button" disabled={checking || editor.locked} onClick={submit} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="emergency-review-submit">Record review</button>
    </div>
  );
}

function EmergencyAccess({ userId }) {
  const [grants, setGrants] = useState(null);
  const [problem, setProblem] = useState(null);
  const [notice, setNotice] = useState(null);
  const [reviewing, setReviewing] = useState(null);
  const [checking, setChecking] = useState(false);
  const [openForm, setOpenForm] = useState(0);
  const generation = useRef(0);

  const load = useCallback(async () => {
    const attempt = ++generation.current;
    try {
      const r = await api.get(BASE);
      if (attempt === generation.current) { setGrants(r.data.items || []); setProblem(null); }
    } catch (error) {
      if (attempt !== generation.current) return;
      const status = error?.response?.status;
      setProblem(status === 404 ? "off" : status === 403 ? "denied" : "unreadable");
    }
  }, []);
  useEffect(() => { load(); return () => { generation.current += 1; }; }, [load]);

  // The actions stay off until the list has been read again, so an unconfirmed write is looked at before any retry.
  const attempt = async (call, success, stepUpNext) => {
    if (checking) return false;
    setChecking(true); setNotice(null);
    let done = false;
    try {
      await call();
      done = true;
      toast.success(success);
    } catch (error) {
      if (unconfirmed(error)) setNotice(UNCONFIRMED);
      else if (stepUpNext && privilegedSessionCode(error) === "step_up_required") setNotice(stepUpNext);
      else toast.error(detailOf(error, "That didn't go through."));
    }
    await load();
    setChecking(false);
    return done;
  };
  const close = (grant) => attempt(() => api.post(`${BASE}/${grant.id}/close`, {}), "Emergency access is closed.");

  return (
    <div className="space-y-4" data-testid="admin-emergency-access-page">
      <div>
        <h1 className="text-xl font-semibold text-slate-900">Emergency access</h1>
        <p className="text-[13px] text-slate-600 mt-1 max-w-3xl">
          Read one barn&apos;s horse and facility records for 60 minutes, when a person or a horse can&apos;t wait. You can
          open it for one barn at a time, and nothing can be changed through it. The barn&apos;s owner and managers are told
          your reason, not your name. Every use needs a review within 7 days.
        </p>
      </div>

      {problem === "off" && <p className="text-[13px] text-slate-600" data-testid="emergency-access-off">Emergency access isn&apos;t switched on here.</p>}
      {problem === "denied" && <p className="text-[13px] text-slate-600" data-testid="emergency-access-denied">Only a super admin can use emergency access.</p>}
      {problem === "unreadable" && (
        <div role="alert" className="text-[13px] text-red-700 space-y-2" data-testid="emergency-access-error">
          <p>Emergency access couldn&apos;t be loaded.</p>
          <button type="button" onClick={load} className="underline" data-testid="emergency-access-retry">Try again</button>
        </div>
      )}
      {notice && <p role="status" className="text-[13px] text-slate-800" data-testid="emergency-access-notice">{notice}</p>}

      {grants && (
        <>
          <Section title="Open emergency access" testId="emergency-access-open">
            <OpenAccess key={`${userId}:${openForm}`} checking={checking} attempt={attempt} onSent={() => setOpenForm((n) => n + 1)} />
          </Section>

          <Section title="Recent emergency access" testId="emergency-access-list">
            {grants.length === 0 && <p className="text-[13px] text-slate-500">There&apos;s no emergency access on record.</p>}
            <ul className="divide-y divide-slate-100">
              {grants.map((grant) => {
                const place = grant.barn_name || grant.barn_id;
                const reviewable = grant.status === "closed" && grant.review_status === "pending";
                return (
                  <li key={grant.id} className="py-3 space-y-1 text-[13px]" data-testid={`emergency-grant-${grant.id}`}>
                    <div className="font-medium text-slate-900">{place}</div>
                    <div className="text-slate-700">{grant.reason}</div>
                    <div className="text-slate-600">{stateOf(grant)} · {reviewOf(grant)} · {grant.reads || 0} read{grant.reads === 1 ? "" : "s"}</div>
                    {grant.review_summary && <div className="text-slate-600">Review: {grant.review_summary}</div>}
                    <div className="flex flex-wrap gap-2 pt-1">
                      {["open", "pending_audit"].includes(grant.status) && grant.operator_user_id === userId && (
                        <button type="button" disabled={checking} onClick={() => close(grant)} aria-label={`Close access to ${place}`} className="underline text-slate-800 disabled:opacity-50" data-testid={`emergency-close-${grant.id}`}>Close now</button>
                      )}
                      {reviewable && reviewing !== grant.id && (
                        <button type="button" onClick={() => setReviewing(grant.id)} aria-label={`Review access to ${place}`} className="underline text-slate-800" data-testid={`emergency-review-${grant.id}`}>Review</button>
                      )}
                    </div>
                    {reviewable && reviewing === grant.id && (
                      <ReviewGrant key={`${userId}:${grant.id}`} grant={grant} checking={checking} attempt={attempt} onSent={() => setReviewing(null)} />
                    )}
                  </li>
                );
              })}
            </ul>
          </Section>
        </>
      )}
    </div>
  );
}

export default function AdminEmergencyAccess() {
  const { user } = useAuth();
  return <EmergencyAccess key={user?.id} userId={user?.id} />;
}
