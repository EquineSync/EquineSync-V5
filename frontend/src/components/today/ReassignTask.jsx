/**
 * ReassignTask — FF-21-R003: move one open care task to a person on the barn's staff or to a staff role, with a
 * reason (POST /tasks/{task_id}/reassign, core/care_task_reassignment.py). Today offers it only where its own read,
 * GET /tasks/today, says care_reassignment_enabled is true, and only to barn leads (core/barn_scope.require_barn_lead).
 * With the switch off the server would move the task with no reason, no staff check, no protection against two moves
 * at once and no reassignment record (only the task's event log notes the move), so nothing is offered (the lead's
 * ruling C, B22).
 *
 * - The move names the person and the staff role the task had when the form opened (expected_assignee_user_id and
 *   expected_assignee_role, which the server's stale check compares). A board read while the form is open never
 *   changes them, so if the task's person or role changed meanwhile the move is refused (409). A task held by a role
 *   has no person, so the role is what shows that another lead moved it.
 *   After a 409 the form stays open with the server's words, and only the lead's "Try again" takes the task as the
 *   board now shows it.
 * - client_reassign_id: one id per attempt, kept with the move it was made for. A resend of that same move after no
 *   clear answer sends the same id, so the server replays it; another move, a refusal or closing the form ends it.
 * - The forms live in Today (useReassignForms), keyed by task id, so a card that remounts (its group changes or
 *   collapses, a filter, bulk mode) keeps its choice, reason and attempt, and an answer still out lands in its form.
 * - Answers that arrive after the page's sign-in or barn changed are ignored (useOperationalContext's capture()).
 */
import React, { useRef, useState } from "react";
import { api } from "../../lib/api";
import { normalizeStaffDirectory, staffLabel, staffNameById } from "../../lib/staffDirectory";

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
// The body sends null for the field not chosen, which the server stores as cleared (care_task_reassignment.reassign).
export const TO_PERSON = "The task moves to this person only; its staff role is cleared.";
export const TO_ROLE = "The task moves to anyone with this role; its assigned person is cleared.";

const EMPTY = { open: false, expected: null, expectedRole: null, target: "", reason: "", attempt: null, attemptFor: null,
  busy: false, problem: "", done: "", moved: false, refusal: null };

const newAttemptId = () => globalThis.crypto?.randomUUID?.()
  || `reassign-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// A refusal's words: a string detail or a {code, message} detail is shown as the server words it; FastAPI's
// list-shaped 422, and a refusal with no words, get the page's own line.
export const refusalWords = (error) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  if (Array.isArray(detail)) return "The server could not read this move. Check the choices and try again.";
  return "The server refused this move.";
};

const roleLabel = (role) => (STAFF_ROLE_CHOICES.find(([value]) => value === role) || [role, String(role).replace(/_/g, " ")])[1];
const split = (target) => [target.slice(0, target.indexOf(":")), target.slice(target.indexOf(":") + 1)];

/** Every task's reassign form, for one Today page. The staff list is read once per form opened and shared. */
export function useReassignForms({ capture, requestConfig, locked, onChanged }) {
  const store = useRef({});
  const [, redraw] = useState(0);
  const sending = useRef(new Set());
  const [staff, setStaff] = useState(null);   // null, "loading", "failed", "refused" (403) or the staff rows
  const reads = useRef(0);

  const get = (id) => store.current[id] || EMPTY;
  const patch = (id, changes) => {
    store.current = { ...store.current, [id]: { ...get(id), ...changes } };
    redraw((n) => n + 1);
  };
  const people = Array.isArray(staff) ? staff : [];
  const nameOf = (id) => (id ? staffNameById(people, id) : "");

  // Two forms opened together read twice; only the newest answer is kept. A list already read stays while it reads.
  const readStaff = async () => {
    const mine = ++reads.current;
    const current = capture();
    setStaff((previous) => (Array.isArray(previous) ? previous : "loading"));
    try {
      const { data } = await api.get("/staff-portal/staff-directory", requestConfig);
      if (!current() || mine !== reads.current) return;
      setStaff(normalizeStaffDirectory(data).filter((row) => row && typeof row.id === "string" && row.id));
    } catch (error) {
      if (!current() || mine !== reads.current) return;
      const refused = error?.response?.status === 403;
      setStaff((previous) => (refused ? "refused" : Array.isArray(previous) ? previous : "failed"));
    }
  };

  const open = (task) => {
    if (locked || get(task.id).busy) return;
    // The person and role the task has now: the move expects these, whatever later board reads show.
    patch(task.id, { open: true, expected: task.assignee_user_id || null, expectedRole: task.assignee_role || null,
      target: "", reason: "", problem: "", done: "", moved: false });
    readStaff();
  };

  const edit = (id, changes) => {
    const form = get(id);
    if (form.busy) return;
    // The server's 409 words stay until Try again; the form's own words go on the next edit, as before a 409.
    patch(id, { ...changes, problem: form.moved && form.problem === form.refusal ? form.problem : "" });
  };

  const send = async (task) => {
    const id = task.id;
    const form = get(id);
    if (locked || sending.current.has(id) || !form.open) return;
    const words = form.reason.trim();
    if (!form.target) { patch(id, { problem: "Choose a person or a staff role." }); return; }
    if (!words) { patch(id, { problem: REASON_REQUIRED }); return; }
    if (words.length > REASON_LIMIT) { patch(id, { problem: REASON_TOO_LONG }); return; }
    // After a 409, "Try again" is the lead's choice to move the task from where the board now shows it.
    const expected = form.moved ? (task.assignee_user_id || null) : form.expected;
    const expectedRole = form.moved ? (task.assignee_role || null) : form.expectedRole;
    const move = JSON.stringify([form.target, words]);
    const attempt = form.attempt && form.attemptFor === move ? form.attempt : newAttemptId();
    const [kind, value] = split(form.target);
    const person = kind === "person" ? people.find((row) => row.id === value) : null;
    const where = kind === "role" ? `anyone with the ${roleLabel(value).toLowerCase()} role`
      : person ? staffLabel(person) : "the person you chose";
    const current = capture();
    sending.current.add(id);
    patch(id, { expected, expectedRole, moved: false, refusal: null, attempt, attemptFor: move, busy: true, problem: "" });
    try {
      const { data } = await api.post(`/tasks/${encodeURIComponent(id)}/reassign`, {
        assignee_user_id: kind === "person" ? value : null,
        assignee_role: kind === "role" ? value : null,
        reason: words,
        client_reassign_id: attempt,
        expected_assignee_user_id: expected,
        expected_assignee_role: expectedRole,
      }, requestConfig);
      if (!current()) return;
      // Only a governed move answers with its record; any other answer is said as it is.
      patch(id, { ...EMPTY, done: data && typeof data === "object" && data.reassignment
        ? `Moved to ${where}. Your reason is recorded with the move.`
        : "The task moved, but the server did not record a reason for it." });
      onChanged?.();
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (status === 401) {
        patch(id, { attempt: null, attemptFor: null, problem: "Sign in again, then try this move again." });
      } else if (status === 409) {   // the task changed since the form opened: said, and the board is read again
        const words = refusalWords(error);
        patch(id, { attempt: null, attemptFor: null, problem: words, refusal: words, moved: true });
        onChanged?.();
      } else if (status && status < 500) {   // a refusal: this attempt is over, and another try is a new move
        patch(id, { attempt: null, attemptFor: null, problem: refusalWords(error) });
      } else {   // no clear answer: it may have landed, so the same move resent carries the same id and is replayed
        patch(id, { problem: "This move may not have gone through. Try again: the same move is sent, never a second one." });
      }
    } finally {
      sending.current.delete(id);
      if (current()) patch(id, { busy: false });
    }
  };

  const keep = (id) => {
    const form = get(id);
    if (form.busy) return;
    patch(id, { open: false, target: "", reason: "", problem: "", moved: false, refusal: null, attempt: null, attemptFor: null });
    if (form.attempt) onChanged?.();   // an unanswered attempt may have landed: the board reads what is true now
  };

  return { get, staff, people, nameOf, locked, readStaff, open, edit, send, keep };
}

export default function ReassignTask({ task, reassign }) {
  const form = reassign.get(task.id);
  const closed = CLOSED.includes(task.status);
  const { busy, problem, done, target, reason, moved } = form;
  // A closed task offers no move; a refusal or result already said stays.
  if (closed && !problem && !done) return null;
  const showForm = form.open && !closed;
  const testid = `reassign-${task.id}`;
  const title = task.title || "this task";
  // Who has it, as the move expects: named only where the staff list this reader can see names them.
  // The holder the move is sent from (the same choice send() makes). Right after a 409, while the board shows the same
  // holder the move was sent from (it hasn't been read again yet, or the 409 wasn't about the holder), nobody is named.
  const from = moved ? (task.assignee_user_id || null) : form.expected;
  const holder = moved && from === form.expected ? "" : reassign.nameOf(from);
  const staff = reassign.staff;
  return (
    <div className="ml-[54px] mt-1 text-[12.5px] text-equine-ink" data-testid={testid}>
      {done && <p role="status" data-testid={`${testid}-done`}>{done}</p>}
      {!showForm && problem && <p role="alert" data-testid={`${testid}-problem`}>{problem}</p>}
      {!showForm && !closed && (
        <button type="button" className="btn-secondary min-h-[44px] mt-1" onClick={() => reassign.open(task)}
          disabled={reassign.locked || busy} aria-label={`Reassign ${title}`} data-testid={`${testid}-open`}>Reassign</button>
      )}
      {showForm && (
        <div role="group" aria-label={`Reassign ${title}`} className="mt-2 rounded-xl border border-equine-hairline bg-equine-card p-3 space-y-2">
          <p className="text-equine-inkMuted">The move is recorded with your reason.</p>
          {/* `holder` is the person the next send moves the task from (see `from` above). */}
          {holder && <p data-testid={`${testid}-holder`}>This moves it from {holder}.</p>}
          <label className="block">
            <span className="block font-medium">Move to</span>
            <select value={target} onChange={(e) => reassign.edit(task.id, { target: e.target.value })} disabled={busy}
              className="mt-1 w-full min-h-[44px] rounded-lg border border-equine-hairline bg-equine-card text-equine-ink px-2"
              data-testid={`${testid}-target`}>
              <option value="">Choose a person or a staff role</option>
              {reassign.people.length > 0 && (
                <optgroup label="A person on the barn's staff">
                  {reassign.people.map((person) => <option key={person.id} value={`person:${person.id}`}>{staffLabel(person)}</option>)}
                </optgroup>
              )}
              <optgroup label="Anyone with a staff role">
                {STAFF_ROLE_CHOICES.map(([value, label]) => <option key={value} value={`role:${value}`}>{label}</option>)}
              </optgroup>
            </select>
          </label>
          {target && <p className="text-equine-inkMuted" data-testid={`${testid}-clears`}>{target.startsWith("person:") ? TO_PERSON : TO_ROLE}</p>}
          {staff === "loading" && <p role="status" className="text-equine-inkMuted">Loading the barn's staff…</p>}
          {staff === "refused" && <p className="text-equine-inkMuted" data-testid={`${testid}-staff-refused`}>The staff list isn't open to your role, so choose a staff role.</p>}
          {staff === "failed" && (
            <p role="alert" data-testid={`${testid}-staff-failed`}>
              The staff list could not be loaded, so only staff roles are listed.{" "}
              <button type="button" className="underline" onClick={reassign.readStaff} disabled={busy}
                data-testid={`${testid}-staff-retry`}>Try again</button>
            </p>
          )}
          <label className="block">
            <span className="block font-medium">Why is it moving? (required)</span>
            <textarea value={reason} onChange={(e) => reassign.edit(task.id, { reason: e.target.value })} disabled={busy}
              maxLength={REASON_LIMIT} rows={2}
              className="mt-1 w-full rounded-lg border border-equine-hairline bg-equine-card text-equine-ink px-2 py-1.5"
              data-testid={`${testid}-reason`} />
            <span className="block text-[11.5px] text-equine-inkMuted">{reason.length} of {REASON_LIMIT} characters</span>
          </label>
          {problem && <p role="alert" data-testid={`${testid}-problem`}>{problem}</p>}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary min-h-[44px]" onClick={() => reassign.send(task)}
              disabled={busy || reassign.locked} data-testid={`${testid}-send`}>
              {busy ? "Moving…" : moved ? "Try again" : "Move this task"}</button>
            <button type="button" className="btn-secondary min-h-[44px]" onClick={() => reassign.keep(task.id)} disabled={busy}
              data-testid={`${testid}-keep`}>Keep it as it is</button>
          </div>
        </div>
      )}
    </div>
  );
}
