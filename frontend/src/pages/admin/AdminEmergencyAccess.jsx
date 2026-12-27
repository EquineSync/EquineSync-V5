import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import useRegisteredEditor from "../../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../../context/InputRecoveryContext";
import { useAuth } from "../../context/AuthContext";
import { api } from "../../lib/api";
import { privilegedSessionCode } from "../../lib/privilegedSession";
import { GRANTS_EVENT } from "./AdminSidebar";

// FF-42-R006: emergency access to one barn. The founder's rules (27 Oct 2026, row A4): super_admin only, after a fresh
// second factor, with a written reason, read only, for 60 minutes; the barn's owner and managers are told the reason
// without the operator's name; reviewed within 7 days, by the operator if need be. The grant is read through Assist.

const BASE = "/admin/break-glass/grants";
const REASON_MIN = 5;
const REASON_MAX = 1000;
const REVIEW_MIN = 10;
const REVIEW_MAX = 2000;
const UNCONFIRMED = "We couldn't confirm that went through. Check the list below before trying again.";
const SETTLED = "That's done: it's in the list below.";
const BEATEN = "Someone else recorded this review first, so yours wasn't saved.";
const ACTIVE = ["open", "pending_audit"];

const when = (iso) => { const d = iso ? new Date(iso) : null; return d && !Number.isNaN(d.getTime()) ? d.toLocaleString() : "—"; };
const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return (detail && detail.message) || (typeof detail === "string" && detail) || fallback;
};
// Only an answer from the server proves nothing happened. With no answer, or a server error, it may have landed.
const unconfirmed = (error) => !error?.response || error.response.status >= 500;
// A 409 means it's already done or already taken, so the list may show the write as finished too.
const listDecides = (error) => unconfirmed(error) || error.response.status === 409;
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
// The review checks the founder's rule that the barn is told, so it has to be able to see whether it was.
const noticeOf = (grant) => {
  if (grant.notice_skipped) return "The barn wasn't told: this access never opened";
  if (grant.notice_gap) return "The barn wasn't told: it has no current owner or manager on record";
  if (!grant.owner_notified_at) return ACTIVE.includes(grant.status) ? "The barn is told once this closes" : "The barn's notice is still going out";
  const count = grant.notice_recipient_count || 0;
  return `The barn was told ${when(grant.owner_notified_at)}: ${count} ${count === 1 ? "person" : "people"}`;
};
const openerOf = (grant, userId) => (grant.operator_user_id === userId ? "Opened by you" : `Opened by ${grant.operator_user_id}`);

const Section = ({ title, children, testId }) => (
  <section className="rounded-xl border border-equinesync-graphite/15 bg-equine-surface p-4" data-testid={testId}>
    <div className="text-[14px] tracking-[0.2em] uppercase text-equinesync-graphite/75 mb-2">{title}</div>
    {children}
  </section>
);

// Each form keeps its own draft, so what's typed for one thing can't reach another. A draft is cleared only once the
// write is known to have landed, and a refused or unconfirmed one stays. Nothing here sends a second time by itself.
function OpenAccess({ userId, checking, attempt, onSent }) {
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
    const barnId = form.barnId.trim();
    const reason = form.reason.trim();
    await attempt({ key: "open", call: () => api.post(BASE, { barn_id: barnId, reason }, editor.requestConfig), success: "Emergency access is open.",
      stepUpNext: "Enter your authenticator code in the box that opened, then press Open access again. Nothing was opened yet.",
      // Only "open": a row still opening can fail to, and the reason would be gone when it's needed most.
      settled: (items) => items.some((g) => g.barn_id === barnId && g.reason === reason && g.operator_user_id === userId && g.status === "open") && SETTLED,
      landed: async () => { await editor.recovery.complete(); onSent(); } });
  };
  return (
    <>
      <RecoveryStatus recovery={editor.recovery} />
      <form onSubmit={submit} className="grid grid-cols-1 sm:grid-cols-4 gap-2">
        <input value={form.barnId} onChange={set("barnId")} placeholder="Barn id" aria-label="Barn id" maxLength={100} className="border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="emergency-access-barn" />
        <input value={form.reason} onChange={set("reason")} placeholder="Why this is needed" aria-label="Why this is needed, which the barn sees" maxLength={REASON_MAX} className="sm:col-span-2 border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="emergency-access-reason" />
        <button type="submit" disabled={checking || editor.locked} className="rounded-lg bg-equinesync-action text-equinesync-onAction px-4 py-2 text-[14px] disabled:opacity-50" data-testid="emergency-access-submit">Open access</button>
      </form>
      <p className="text-[14px] text-equinesync-graphite/75 mt-2">The barn sees your reason. Once it&apos;s open, read the records in <Link to="/admin/portal/assist" className="underline">Assist</Link>.</p>
    </>
  );
}

function ReviewGrant({ grant, checking, attempt, watch, onSent }) {
  const [summary, setSummary] = useState("");
  const editor = useRegisteredEditor({ adapter: "admin_emergency_access_editor", subjectId: grant.id, form: { summary },
    setForm: (v) => setSummary(v.summary || ""), label: "Emergency access review", onLock: () => setSummary("") });
  // Any read of the list may show this grant reviewed, whichever action asked for it, and the list then takes this form.
  const finish = useRef({});
  finish.current = {
    settled: (items) => {
      const row = items.find((g) => g.id === grant.id);
      if (row?.review_status !== "reviewed") return null;
      return row.review_summary === summary.trim() ? SETTLED : BEATEN;
    },
    landed: async () => { await editor.recovery.complete(); onSent(); },
  };
  useEffect(() => watch(grant.id, finish), [watch, grant.id]);
  const submit = async () => {
    if (summary.trim().length < REVIEW_MIN) { toast.error("Say what was looked at and why it was needed."); return; }
    if (editor.locked) return;
    await attempt({ key: grant.id, call: () => api.post(`${BASE}/${grant.id}/review`, { summary: summary.trim() }, editor.requestConfig),
      success: "Review recorded.", settled: finish.current.settled, landed: finish.current.landed });
  };
  return (
    <div className="space-y-2 pt-1">
      <RecoveryStatus recovery={editor.recovery} />
      <textarea autoFocus value={summary} onChange={(e) => setSummary(e.target.value)} rows={3} maxLength={REVIEW_MAX} aria-label={`What was looked at at ${grant.barn_name || grant.barn_id}, and why it was needed`} placeholder="What was looked at and why it was needed" className="w-full border border-equinesync-graphite/20 rounded-lg px-3 py-2 text-[14px]" data-testid="emergency-review-summary" />
      <button type="button" disabled={checking || editor.locked} onClick={submit} className="rounded-lg bg-equinesync-action text-equinesync-onAction px-4 py-2 text-[14px] disabled:opacity-50" data-testid="emergency-review-submit">Record review</button>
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
  const [unread, setUnread] = useState(false);
  const generation = useRef(0);
  const finishing = useRef(new Map());
  const listRef = useRef(null);

  const watch = useCallback((key, finish) => {
    finishing.current.set(key, finish);
    return () => finishing.current.delete(key);
  }, []);

  // Every successful read settles what it can while the list is still unseen: the list can take a form away, and a form
  // that's gone can't finish its draft. A write with no answer waits here, so a later "Try again" settles it too.
  const load = useCallback(async () => {
    const current = ++generation.current;
    try {
      const r = await api.get(BASE);
      if (current !== generation.current) return;
      const items = r.data.items || [];
      let said = null;
      for (const [key, finish] of [...finishing.current]) {
        const message = finish.current.settled?.(items);
        if (!message) continue;
        finishing.current.delete(key);
        said = message;
        await finish.current.landed?.();
      }
      if (current !== generation.current) return;
      setGrants(items); setProblem(null); setUnread(false);
      if (said) { setNotice(said); listRef.current?.focus(); }
      window.dispatchEvent(new CustomEvent(GRANTS_EVENT, { detail: items }));
    } catch (error) {
      if (current !== generation.current) return;
      const status = error?.response?.status;
      setProblem(status === 404 ? "off" : status === 403 ? "denied" : "unreadable");
      setUnread(true);
    }
  }, []);
  useEffect(() => { load(); return () => { generation.current += 1; }; }, [load]);

  // The actions stay off until the list has been read, so an unconfirmed write is looked at before any retry. A draft is
  // finished before the list is read, for the same reason as above.
  const attempt = async ({ key, call, success, stepUpNext, settled, landed }) => {
    if (checking || unread) return;
    setChecking(true); setNotice(null);
    let done = false;
    let refusal = null;
    try {
      await call();
      done = true;
      toast.success(success);
    } catch (error) {
      if (listDecides(error)) finishing.current.set(key, { current: { settled, landed } });
      if (unconfirmed(error)) setNotice(UNCONFIRMED);
      else if (stepUpNext && privilegedSessionCode(error) === "step_up_required") setNotice(stepUpNext);
      else if (listDecides(error)) refusal = detailOf(error, "That didn't go through.");
      else toast.error(detailOf(error, "That didn't go through."));
    }
    if (done) { finishing.current.delete(key); await landed?.(); }
    await load();
    if (refusal && finishing.current.has(key)) toast.error(refusal);   // not settled by the list, so it stands
    if (done) listRef.current?.focus();   // the button pressed has gone
    setChecking(false);
  };
  const close = (grant) => attempt({ key: `close:${grant.id}`, call: () => api.post(`${BASE}/${grant.id}/close`, {}), success: "Emergency access is closed.",
    settled: (items) => !ACTIVE.includes(items.find((g) => g.id === grant.id)?.status) && SETTLED });
  const busy = checking || unread;

  return (
    <div className="space-y-4" data-testid="admin-emergency-access-page">
      <div>
        <h1 className="text-xl font-semibold text-equinesync-graphite">Emergency access</h1>
        <p className="text-[14px] text-equinesync-graphite/75 mt-1 max-w-3xl">
          Read one barn&apos;s horse and facility records for 60 minutes, when a person or a horse can&apos;t wait. You can
          open it for one barn at a time, and nothing can be changed through it. The barn&apos;s owner and managers are told
          your reason, not your name. Every use needs a review within 7 days.
        </p>
      </div>

      {problem === "off" && <p className="text-[14px] text-equinesync-graphite/75" data-testid="emergency-access-off">Emergency access isn&apos;t switched on here.</p>}
      {problem === "denied" && <p className="text-[14px] text-equinesync-graphite/75" data-testid="emergency-access-denied">Only a super admin can use emergency access.</p>}
      {problem === "unreadable" && (
        <div role="alert" className="text-[14px] font-medium text-equinesync-graphite space-y-2" data-testid="emergency-access-error">
          <p>Emergency access couldn&apos;t be loaded.</p>
          <button type="button" onClick={() => load()} className="underline" data-testid="emergency-access-retry">Try again</button>
        </div>
      )}
      {notice && <p role="status" className="text-[14px] text-equinesync-graphite" data-testid="emergency-access-notice">{notice}</p>}

      {grants && (
        <>
          <Section title="Open emergency access" testId="emergency-access-open">
            <OpenAccess key={`${userId}:${openForm}`} userId={userId} checking={busy} attempt={attempt} onSent={() => setOpenForm((n) => n + 1)} />
          </Section>

          <div ref={listRef} tabIndex={-1} className="outline-none" data-testid="emergency-access-list-focus">
          <Section title="Recent emergency access" testId="emergency-access-list">
            {grants.length === 0 && <p className="text-[14px] text-equinesync-graphite/75">There&apos;s no emergency access on record.</p>}
            <ul className="divide-y divide-equinesync-graphite/10">
              {grants.map((grant) => {
                const place = grant.barn_name || grant.barn_id;
                const reviewable = grant.status === "closed" && grant.review_status === "pending";
                return (
                  <li key={grant.id} className="py-3 space-y-1 text-[14px]" data-testid={`emergency-grant-${grant.id}`}>
                    <div className="font-medium text-equinesync-graphite">{place}</div>
                    <div className="text-equinesync-graphite/85">{grant.reason}</div>
                    <div className="text-equinesync-graphite/75">{stateOf(grant)} · {reviewOf(grant)} · {grant.reads || 0} read{grant.reads === 1 ? "" : "s"}</div>
                    <div className="text-equinesync-graphite/75">{openerOf(grant, userId)} · <span className={grant.notice_gap ? "font-medium text-equinesync-graphite" : undefined} data-testid={`emergency-notice-${grant.id}`}>{noticeOf(grant)}</span></div>
                    {grant.review_summary && <div className="text-equinesync-graphite/75">Review: {grant.review_summary}</div>}
                    <div className="flex flex-wrap gap-2 pt-1">
                      {["open", "pending_audit"].includes(grant.status) && grant.operator_user_id === userId && (
                        <button type="button" disabled={busy} onClick={() => close(grant)} aria-label={`Close access to ${place} opened ${when(grant.opened_at)}`} className="underline text-equinesync-graphite disabled:opacity-50" data-testid={`emergency-close-${grant.id}`}>Close now</button>
                      )}
                      {reviewable && reviewing !== grant.id && (
                        <button type="button" disabled={busy} onClick={() => setReviewing(grant.id)} aria-label={`Review access to ${place} opened ${when(grant.opened_at)}`} className="underline text-equinesync-graphite disabled:opacity-50" data-testid={`emergency-review-${grant.id}`}>Review</button>
                      )}
                    </div>
                    {reviewable && reviewing === grant.id && (
                      <ReviewGrant key={`${userId}:${grant.id}`} grant={grant} checking={busy} attempt={attempt} watch={watch} onSent={() => setReviewing(null)} />
                    )}
                  </li>
                );
              })}
            </ul>
          </Section>
          </div>
        </>
      )}
    </div>
  );
}

export default function AdminEmergencyAccess() {
  const { user } = useAuth();
  return <EmergencyAccess key={user?.id} userId={user?.id} />;
}
