// FF-13-R001 C3: enroll a horse in a published program from the horse's Training tab. Management and a program's own
// trainer propose it (POST /training-enrollments, core/training_programs.propose_enrollment); the owner side then
// accepts or declines those exact terms in the list above (TrainingEnrollmentsPanel). The program is one of the barn's
// (GET /training-programs, read only when the form opens), never one made for this horse. A delegate, who drafts
// programs, can't propose an enrollment (_require_program_actor), so the action isn't offered to one.
import React, { useRef, useState } from "react";
import { api } from "../../lib/api";
import { can } from "../../lib/permissions";
import { actorKind, newRequestId, refusal, uncertain } from "../../lib/trainingPrograms";
import { ProgramTerms } from "./ProgramTerms";

const FIELD = "rounded border border-equine-hairline p-2";
const blank = (start) => ({ program_id: "", effective_from: start || "", effective_to: "" });
const LOST = "We couldn't confirm the enrollment was proposed. Check Again sends the same request, and the server won't apply it twice.";

// Why the form can't be sent yet, or "" when it can. The server checks the same and more (overlap, terms version).
const problemOf = (form, program) => {
  if (!program) return "Choose a program.";
  if (!form.effective_from) return "Choose the first day.";
  if (form.effective_to && form.effective_to < form.effective_from) return "The last day can't be before the first.";
  return "";
};

export default function EnrollInProgram({ horseId, user, defaultStart, onEnrolled }) {
  const [open, setOpen] = useState(false);
  const [programs, setPrograms] = useState(null);   // the published programs; null while they are read
  const [readFailed, setReadFailed] = useState(false);
  const [form, setForm] = useState(blank(defaultStart));
  const [sending, setSending] = useState(false);
  // The request whose answer wasn't clear: its fields stay as sent and Check Again sends it again, same id and body.
  const [pending, setPending] = useState(null);
  const [problem, setProblem] = useState("");
  const [done, setDone] = useState("");
  const reads = useRef(0);   // counts each read of the programs; only the newest one's answer is shown

  if (!can(user, "training:write") || actorKind(user) === "delegate") return null;

  const readPrograms = () => {
    const n = ++reads.current;
    setPrograms(null); setReadFailed(false);
    return api.get("/training-programs").then((r) => {
      if (n === reads.current) setPrograms((r.data?.items || []).filter((p) => p.status === "active"));
    }).catch(() => { if (n === reads.current) setReadFailed(true); });
  };
  const start = () => { setOpen(true); setDone(""); setProblem(""); setForm(blank(defaultStart)); readPrograms(); };
  const close = () => {
    reads.current += 1;
    const wasPending = Boolean(pending);
    setOpen(false); setPending(null); setProblem("");
    if (wasPending) onEnrolled?.();   // the list shows whether the unconfirmed request landed
  };

  const program = (programs || []).find((p) => p.id === form.program_id) || null;
  const submit = async (event) => {
    event.preventDefault();
    if (sending) return;
    const check = pending ? "" : problemOf(form, program);
    if (check) { setProblem(check); return; }
    const body = pending || {
      request_id: newRequestId(), horse_id: horseId, program_id: program.id, terms_version: program.terms_version,
      effective_from: form.effective_from, ...(form.effective_to ? { effective_to: form.effective_to } : {}),
    };
    setSending(true); setProblem("");
    try {
      await api.post("/training-enrollments", body);
      setPending(null); setOpen(false);
      setDone("Enrollment proposed. It runs once the owner side accepts its terms.");
      await onEnrolled?.();
    } catch (err) {
      if (uncertain(err)) {
        setPending(body); setProblem(LOST);
      } else {
        setPending(null);   // refused: a new try is a new request
        setProblem(refusal(err, "This could not be saved."));
        if (err.response.status === 409) readPrograms();   // the terms or the program moved on: show them as they are now
      }
    } finally {
      setSending(false);
    }
  };

  if (!open) {
    return (
      <div className="mb-3">
        {done && <p role="status" className="text-sm mb-2" data-testid="training-enroll-done">{done}</p>}
        <button type="button" className="btn-secondary" onClick={start} data-testid="training-enroll-open">Enroll in Program</button>
      </div>
    );
  }

  const locked = sending || Boolean(pending);
  const set = (key) => (event) => setForm({ ...form, [key]: event.target.value });
  return (
    <form onSubmit={submit} className="mb-3 grid gap-3" data-testid="training-enroll-form">
      <div className="font-medium">Enroll in Program</div>
      {readFailed && (
        <p role="alert" className="text-sm">Could not load training programs.{" "}
          <button type="button" className="btn-secondary" onClick={readPrograms}>Try Again</button></p>
      )}
      {!readFailed && programs === null && <p className="text-sm text-equine-inkMuted">Loading training programs…</p>}
      {programs && programs.length === 0 && <p className="text-sm text-equine-inkMuted">No published programs to choose from yet.</p>}
      {programs && programs.length > 0 && (
        <fieldset disabled={locked} className="grid gap-3 min-w-0">
          <label className="grid gap-1 text-sm">Program
            <select className={FIELD} value={form.program_id} onChange={set("program_id")} data-testid="training-enroll-program">
              <option value="">Choose a program</option>
              {programs.map((p) => <option key={p.id} value={p.id}>{p.terms?.name} · Terms version {p.terms_version}</option>)}
            </select>
          </label>
          {program && <ProgramTerms terms={program.terms} testId="training-enroll-terms" />}
          <label className="grid gap-1 text-sm">First day
            <input type="date" className={FIELD} value={form.effective_from} onChange={set("effective_from")} data-testid="training-enroll-from" />
          </label>
          <label className="grid gap-1 text-sm">Last day (optional)
            <input type="date" className={FIELD} value={form.effective_to} onChange={set("effective_to")} data-testid="training-enroll-to" />
          </label>
        </fieldset>
      )}
      {problem && <p role="alert" className="text-sm" data-testid="training-enroll-problem">{problem}</p>}
      <div className="flex gap-2">
        {programs && programs.length > 0 && (
          <button type="submit" className="btn-primary" disabled={sending} data-testid="training-enroll-send">
            {sending ? "Saving…" : pending ? "Check Again" : "Propose Enrollment"}</button>
        )}
        <button type="button" className="btn-secondary" disabled={sending} onClick={close}>Cancel</button>
      </div>
    </form>
  );
}
