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
const REVIEW_MIN = 10;
const EMPTY = { barnId: "", reason: "", summary: "" };

const when = (iso) => { const d = iso ? new Date(iso) : null; return d && !Number.isNaN(d.getTime()) ? d.toLocaleString() : "—"; };
const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return (detail && detail.message) || (typeof detail === "string" && detail) || fallback;
};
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

export default function AdminEmergencyAccess() {
  const { user } = useAuth();
  const [form, setForm] = useState(EMPTY);
  const [grants, setGrants] = useState(null);
  const [problem, setProblem] = useState(null);
  const [notice, setNotice] = useState(null);
  const [reviewing, setReviewing] = useState(null);
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const editor = useRegisteredEditor({ adapter: "admin_emergency_access_editor", subjectId: "emergency-access", form,
    setForm: (v) => setForm({ ...EMPTY, ...v }), label: "Emergency access request",
    onLock: () => { generation.current += 1; setForm(EMPTY); setGrants(null); setReviewing(null); } });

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
  useEffect(() => { load(); }, [load]);

  const set = (field) => (e) => setForm((f) => ({ ...f, [field]: e.target.value }));

  // A refusal asks for a code in the dialog the portal opens; what was typed stays, and nothing is sent again by itself.
  const run = async (call, success, stepUpNext) => {
    if (busy || editor.locked) return;
    setBusy(true); setNotice(null);
    try {
      await call();
      toast.success(success);
      return true;
    } catch (error) {
      if (privilegedSessionCode(error) === "step_up_required") setNotice(stepUpNext);
      else toast.error(detailOf(error, "That didn't go through."));
      return false;
    } finally {
      setBusy(false);
      load();
    }
  };

  const open = async (e) => {
    e.preventDefault();
    if (!form.barnId.trim()) { toast.error("Enter the barn id."); return; }
    if (form.reason.trim().length < 5) { toast.error("Say why this access is needed."); return; }
    const opened = await run(() => api.post(BASE, { barn_id: form.barnId.trim(), reason: form.reason.trim() }, editor.requestConfig),
      "Emergency access is open.", "Enter your authenticator code in the box that opened, then press Open access again. Nothing was opened yet.");
    if (opened) setForm((f) => ({ ...f, barnId: "", reason: "" }));
  };
  const close = (grant) => run(() => api.post(`${BASE}/${grant.id}/close`, {}, editor.requestConfig), "Emergency access is closed.",
    "Enter your authenticator code in the box that opened, then press Close again.");
  const review = async (grant) => {
    if (form.summary.trim().length < REVIEW_MIN) { toast.error("Say what was looked at and why it was needed."); return; }
    const saved = await run(() => api.post(`${BASE}/${grant.id}/review`, { summary: form.summary.trim() }, editor.requestConfig),
      "Review recorded.", "Enter your authenticator code in the box that opened, then press Record review again.");
    if (saved) { setForm((f) => ({ ...f, summary: "" })); setReviewing(null); }
  };

  return (
    <div className="space-y-4" data-testid="admin-emergency-access-page">
      <RecoveryStatus recovery={editor.recovery} />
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
      {problem === "unreadable" && <p role="alert" className="text-[13px] text-red-700" data-testid="emergency-access-error">Emergency access couldn&apos;t be loaded. Try again.</p>}
      {notice && <p role="status" className="text-[13px] text-slate-800" data-testid="emergency-access-notice">{notice}</p>}

      {grants && (
        <>
          <Section title="Open emergency access" testId="emergency-access-open">
            <form onSubmit={open} className="grid grid-cols-1 sm:grid-cols-4 gap-2">
              <input value={form.barnId} onChange={set("barnId")} placeholder="Barn id" aria-label="Barn id" className="border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-access-barn" />
              <input value={form.reason} onChange={set("reason")} placeholder="Why this is needed (the barn sees this)" aria-label="Why this is needed" className="sm:col-span-2 border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-access-reason" />
              <button type="submit" disabled={busy || editor.locked} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="emergency-access-submit">Open access</button>
            </form>
            <p className="text-[12px] text-slate-500 mt-2">Once it&apos;s open, read the records in <Link to="/admin/portal/assist" className="underline">Assist</Link>.</p>
          </Section>

          <Section title="Recent emergency access" testId="emergency-access-list">
            {grants.length === 0 && <p className="text-[13px] text-slate-500">There&apos;s no emergency access on record.</p>}
            <ul className="divide-y divide-slate-100">
              {grants.map((grant) => (
                <li key={grant.id} className="py-3 space-y-1 text-[13px]" data-testid={`emergency-grant-${grant.id}`}>
                  <div className="font-medium text-slate-900">{grant.barn_name || grant.barn_id}</div>
                  <div className="text-slate-700">{grant.reason}</div>
                  <div className="text-slate-600">{stateOf(grant)} · {reviewOf(grant)} · {grant.reads || 0} read{grant.reads === 1 ? "" : "s"}</div>
                  {grant.review_summary && <div className="text-slate-600">Review: {grant.review_summary}</div>}
                  <div className="flex flex-wrap gap-2 pt-1">
                    {["open", "pending_audit"].includes(grant.status) && grant.operator_user_id === user?.id && (
                      <button type="button" disabled={busy || editor.locked} onClick={() => close(grant)} className="underline text-slate-800 disabled:opacity-50" data-testid={`emergency-close-${grant.id}`}>Close now</button>
                    )}
                    {grant.status === "closed" && grant.review_status === "pending" && reviewing !== grant.id && (
                      <button type="button" onClick={() => setReviewing(grant.id)} className="underline text-slate-800" data-testid={`emergency-review-${grant.id}`}>Review</button>
                    )}
                  </div>
                  {reviewing === grant.id && (
                    <div className="space-y-2 pt-1">
                      <textarea value={form.summary} onChange={set("summary")} rows={3} aria-label="What was looked at and why it was needed" placeholder="What was looked at and why it was needed" className="w-full border border-slate-300 rounded-lg px-3 py-2 text-[13px]" data-testid="emergency-review-summary" />
                      <button type="button" disabled={busy || editor.locked} onClick={() => review(grant)} className="rounded-lg bg-slate-900 text-white px-4 py-2 text-[13px] disabled:opacity-50" data-testid="emergency-review-submit">Record review</button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </Section>
        </>
      )}
    </div>
  );
}
