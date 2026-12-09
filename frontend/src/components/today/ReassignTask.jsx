/**
 * ReassignTask — FF-21-R003: move one open care task to a person on the barn's staff or to a staff role, with a
 * reason (POST /tasks/{task_id}/reassign, core/care_task_reassignment.py). Today offers it only where its own read,
 * GET /tasks/today, says care_reassignment_enabled is true, and only to barn leads (core/barn_scope.require_barn_lead).
 * With the switch off the server would move the task with no reason, no staff check, no protection against two moves
 * at once and no record, so nothing is offered (the lead's ruling C, B22).
 *
 * - The move names the person it expects the task to have now (expected_assignee_user_id, the compare-and-set the
 *   server reads), so a move made since the board was read is refused with a 409; the board is then read again.
 * - client_reassign_id: one id per attempt. A resend after no clear answer sends the same id, so the server replays the
 *   move instead of making a second one; a change to the form, or a refusal, starts a new attempt.
 * - Answers that arrive after the page's sign-in or barn changed are ignored (useOperationalContext's capture()).
 */
import React, { useRef, useState } from "react";
import { api } from "../../lib/api";
import { normalizeStaffDirectory, staffLabel } from "../../lib/staffDirectory";

// core/permissions.STAFF_ASSIGNMENT_TARGET_ROLES: the roles the server lets a task move to.
export const STAFF_ROLE_CHOICES = [
  ["groom", "Groom"], ["working_student", "Working student"], ["trainer", "Trainer"],
  ["barn_manager", "Barn manager"], ["admin", "Admin"], ["barn_owner", "Barn owner"],
];
// core/care_task_reassignment._reason: the server's own words and limit.
export const REASON_LIMIT = 500;
export const REASON_REQUIRED = "Say why this task is moving.";
export const REASON_TOO_LONG = "The reason must be at most 500 characters.";
// TERMINAL_TASK_STATUSES in task_engine.py: a closed task cannot be moved.
const CLOSED = ["completed", "skipped", "cancelled"];

const newAttemptId = () => globalThis.crypto?.randomUUID?.()
  || `reassign-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// A refusal in the server's own words: a string detail, a {code, message} detail, or FastAPI's list-shaped 422.
export const refusalWords = (error) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  if (Array.isArray(detail)) return "The server could not read this move. Check the choices and try again.";
  return "The server refused this move.";
};

const roleLabel = (role) => (STAFF_ROLE_CHOICES.find(([value]) => value === role) || [role, String(role).replace(/_/g, " ")])[1];

export default function ReassignTask({ task, capture, requestConfig, locked, onChanged }) {
  const [open, setOpen] = useState(false);
  const [staff, setStaff] = useState(null);   // null, "loading", "failed", "refused" (403) or the staff rows
  const [target, setTarget] = useState("");   // "person:<id>" or "role:<role>"
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");
  const attempt = useRef(null);
  const sending = useRef(false);
  const reads = useRef(0);
  const closed = CLOSED.includes(task.status);

  const readStaff = async () => {
    const mine = ++reads.current;
    const current = capture();
    setStaff("loading");
    try {
      const { data } = await api.get("/staff-portal/staff-directory", requestConfig);
      if (!current() || mine !== reads.current) return;
      setStaff(normalizeStaffDirectory(data).filter((row) => row && typeof row.id === "string" && row.id));
    } catch (error) {
      if (!current() || mine !== reads.current) return;
      setStaff(error?.response?.status === 403 ? "refused" : "failed");
    }
  };

  const start = () => {
    if (locked) return;
    setOpen(true); setDone(""); setProblem("");
    readStaff();
  };

  // Another choice or other words are another move: an attempt's id stays with the move it was sent for.
  const choose = (value) => { if (value !== target) attempt.current = null; setTarget(value); setProblem(""); };
  const explain = (value) => { if (value !== reason) attempt.current = null; setReason(value); setProblem(""); };

  const people = Array.isArray(staff) ? staff : [];
  const describe = (value) => {
    const [kind, id] = [value.slice(0, value.indexOf(":")), value.slice(value.indexOf(":") + 1)];
    if (kind === "role") return `anyone with the ${roleLabel(id).toLowerCase()} role`;
    const person = people.find((row) => row.id === id);
    return person ? staffLabel(person) : "the person you chose";
  };

  const send = async () => {
    if (sending.current || locked) return;
    const words = reason.trim();
    if (!target) { setProblem("Choose a person or a staff role."); return; }
    if (!words) { setProblem(REASON_REQUIRED); return; }
    if (words.length > REASON_LIMIT) { setProblem(REASON_TOO_LONG); return; }
    const current = capture();
    sending.current = true; setBusy(true); setProblem("");
    attempt.current = attempt.current || newAttemptId();
    const kind = target.slice(0, target.indexOf(":"));
    const value = target.slice(target.indexOf(":") + 1);
    const where = describe(target);
    try {
      const { data } = await api.post(`/tasks/${encodeURIComponent(task.id)}/reassign`, {
        assignee_user_id: kind === "person" ? value : null,
        assignee_role: kind === "role" ? value : null,
        reason: words,
        client_reassign_id: attempt.current,
        expected_assignee_user_id: task.assignee_user_id || null,
      }, requestConfig);
      if (!current()) return;
      attempt.current = null;
      setOpen(false); setTarget(""); setReason(""); setStaff(null);
      // Only a governed move answers with its record; any other answer is said as it is.
      setDone(data && typeof data === "object" && data.reassignment
        ? `Moved to ${where}. Your reason is recorded with the move.`
        : "The task moved, but the server did not record a reason for it.");
      onChanged?.();
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (status === 401) {
        attempt.current = null;
        setProblem("Sign in again, then try this move again.");
      } else if (status && status < 500) {   // a refusal: this attempt is over, and another try is a new move
        attempt.current = null;
        setProblem(refusalWords(error));
        if (status === 409) onChanged?.();   // the task changed since it was read: show it as it is now
      } else {   // no clear answer: it may have landed, so a retry sends the same id and the server replays it
        setProblem("This move may not have gone through. Try again: the same move is sent, never a second one.");
      }
    } finally {
      sending.current = false;
      if (current()) setBusy(false);
    }
  };

  const keep = () => {
    if (busy) return;
    reads.current += 1;   // a staff read still out is set aside
    const unsure = Boolean(attempt.current);
    attempt.current = null;
    setOpen(false); setTarget(""); setReason(""); setProblem(""); setStaff(null);
    if (unsure) onChanged?.();   // an unanswered attempt may have landed: the board reads what is true now
  };

  // A closed task offers no move; a refusal or result already said stays until the card goes.
  if (closed && !problem && !done) return null;
  const showForm = open && !closed;
  const testid = `reassign-${task.id}`;
  return (
    <div className="ml-[54px] mt-1 text-[12.5px] text-equine-ink" data-testid={testid}>
      {done && <p role="status" data-testid={`${testid}-done`}>{done}</p>}
      {!showForm && problem && <p role="alert" data-testid={`${testid}-problem`}>{problem}</p>}
      {!showForm && !closed && (
        <button type="button" className="btn-secondary min-h-[44px] mt-1" onClick={start} disabled={locked}
          data-testid={`${testid}-open`}>Reassign</button>
      )}
      {showForm && (
        <div role="group" aria-label={`Reassign ${task.title || "this task"}`} className="mt-2 rounded-xl border border-equine-hairline bg-equine-card p-3 space-y-2">
          <p className="text-equine-inkMuted">The move is recorded with your reason.</p>
          <label className="block">
            <span className="block font-medium">Move to</span>
            <select value={target} onChange={(e) => choose(e.target.value)} disabled={busy}
              className="mt-1 w-full min-h-[44px] rounded-lg border border-equine-hairline bg-equine-card text-equine-ink px-2"
              data-testid={`${testid}-target`}>
              <option value="">Choose a person or a staff role</option>
              {people.length > 0 && (
                <optgroup label="A person on the barn's staff">
                  {people.map((person) => <option key={person.id} value={`person:${person.id}`}>{staffLabel(person)}</option>)}
                </optgroup>
              )}
              <optgroup label="Anyone with a staff role">
                {STAFF_ROLE_CHOICES.map(([value, label]) => <option key={value} value={`role:${value}`}>{label}</option>)}
              </optgroup>
            </select>
          </label>
          {staff === "loading" && <p role="status" className="text-equine-inkMuted">Loading the barn's staff…</p>}
          {staff === "refused" && <p className="text-equine-inkMuted" data-testid={`${testid}-staff-refused`}>The staff list isn't open to your role, so choose a staff role.</p>}
          {staff === "failed" && (
            <p role="alert" data-testid={`${testid}-staff-failed`}>
              The staff list could not be loaded, so only staff roles are listed.{" "}
              <button type="button" className="underline" onClick={readStaff} disabled={busy}>Try again</button>
            </p>
          )}
          <label className="block">
            <span className="block font-medium">Why is it moving? (required)</span>
            <textarea value={reason} onChange={(e) => explain(e.target.value)} disabled={busy} maxLength={REASON_LIMIT}
              rows={2} className="mt-1 w-full rounded-lg border border-equine-hairline bg-equine-card text-equine-ink px-2 py-1.5"
              data-testid={`${testid}-reason`} />
            <span className="block text-[11.5px] text-equine-inkMuted">{reason.length} of {REASON_LIMIT} characters</span>
          </label>
          {problem && <p role="alert" data-testid={`${testid}-problem`}>{problem}</p>}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary min-h-[44px]" onClick={send} disabled={busy || locked}
              data-testid={`${testid}-send`}>{busy ? "Moving…" : "Move this task"}</button>
            <button type="button" className="btn-secondary min-h-[44px]" onClick={keep} disabled={busy}
              data-testid={`${testid}-keep`}>Keep it as it is</button>
          </div>
        </div>
      )}
    </div>
  );
}
