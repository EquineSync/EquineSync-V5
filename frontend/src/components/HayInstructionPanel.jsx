// FF-08-R001/R003/R010, FF-21-R001/R008: one meal's versioned hay instruction on the horse's Feed tab, for the people
// who set one. What is in force, what comes next and what came before, each with who set it; and, where a new one can
// start, a private form, a review of the exact feedings it plans, and a save that is never sent twice.
import React, { useCallback, useEffect, useRef, useState } from "react";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import { RecoveryStatus } from "../context/InputRecoveryContext";
import { api } from "../lib/api";
import { clockText, instructionDay } from "../lib/hayInstruction";

const EMPTY = { start: "", end: "", time: "", before: "30", after: "120" };
const FIELDS = [["start", "First day", "date"], ["end", "Last day", "date"], ["time", "Feeding time", "time"],
  ["before", "Minutes before", "text"], ["after", "Minutes after", "text"]];
const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[15px]";
// A save's receipt names the version it made and how many feedings it planned (core/care_instruction_versions).
const savedVersion = (result) => typeof result?.version_id === "string" && Number.isInteger(result?.created);

// Told only once every notice is written; never whether anyone read it (core/care_hay_notices).
const OWNER_SIDE = { told: "The horse's owners have been told", owed: "The horse's owners have not been told yet" };
const versionLine = (v, zone) => `${v.hay} at ${clockText(v.local_time)}, ${instructionDay(v.effective_from, v.zone || zone)} to ${instructionDay(v.effective_until, v.zone || zone, { last: true })}`
  + (v.set_by?.name ? `. Set by ${v.set_by.name}` : "")
  + (v.owner_side?.state === "told" && !v.owner_side.people ? "" : OWNER_SIDE[v.owner_side?.state] ? `. ${OWNER_SIDE[v.owner_side.state]}` : "");
// What is saved must be what was read: the feedings, the hay and its window, the zone, and the command itself. Only
// the moment it is asked (as_of) and a start of "from now" (effective_from, today) move between two asks.
const planOf = (p) => { const { as_of, effective_from, ...data } = p?.command?.data || {};   // eslint-disable-line no-unused-vars
  return JSON.stringify([(p?.feedings || []).map((f) => f.scheduled_at), p?.instruction, p?.zone, data]); };

export default function HayInstructionPanel({ horseId, row, zone, zoneChosen, onSaved, openOnLoad = false }) {
  const [open, setOpen] = useState(openOnLoad);
  const showHistory = row.history.length > 0;
  return (
    <div className="mt-2 space-y-2 text-sm" data-testid={`hay-instruction-${row.meal_id}`}>
      {row.state === "unreadable" && <p role="status" className="text-equine-inkMuted">This meal's hay instruction cannot be read right now. Feedings follow what was saved. Refresh before changing anything.</p>}
      {row.current && <p className="text-equine-ivory" data-testid={`hay-current-${row.meal_id}`}>Now: {versionLine(row.current, zone)}.</p>}
      {row.scheduled.map((v) => <p key={v.version_id} className="text-equine-ivory">Starts {instructionDay(v.effective_from, v.zone || zone)}: {versionLine(v, zone)}.</p>)}
      {row.open_feedings.length > 0 && <p className="text-equine-inkMuted">{row.open_feedings.length} {row.open_feedings.length === 1 ? "feeding" : "feedings"} still to record.</p>}
      {showHistory && <details><summary className="cursor-pointer text-equine-inkMuted min-h-[44px] py-2">Earlier Instructions</summary>
        <ul className="space-y-1">{row.history.map((v) => <li key={v.version_id} className="text-equine-inkMuted">Ended {instructionDay(v.effective_until, v.zone || zone, { last: true })}: {versionLine(v, zone)}.</li>)}</ul>
      </details>}
      {row.can_start && !open && <button type="button" className="btn-secondary text-sm !py-2 !px-3 min-h-[44px]" onClick={() => setOpen(true)} data-testid={`hay-start-${row.meal_id}`}>Set Hay Instruction</button>}
      {!row.can_start && row.state === "none" && row.reason && row.reason.code !== "create_not_open" && <p className="text-equine-inkMuted">{row.reason.message}</p>}
      {open && <HayInstructionForm horseId={horseId} mealId={row.meal_id} zone={zone} zoneChosen={zoneChosen}
        onClose={() => setOpen(false)} onSaved={() => { setOpen(false); return onSaved?.(); }} />}
    </div>
  );
}

function HayInstructionForm({ horseId, mealId, zone, zoneChosen, onClose, onSaved }) {
  const [form, setForm] = useState(EMPTY);
  const [review, setReview] = useState(null);   // the preview the person is reading
  const [notice, setNotice] = useState("");
  const [checking, setChecking] = useState(false);
  const editor = useRegisteredEditor({ adapter: "care_hay_assignment", subjectId: horseId, recordId: mealId,
    sourceVersion: "care-hay:v1", form, setForm, emptyForm: EMPTY, label: "Hay instruction", retainOriginalScope: true,
    settlesRejected: true, validateDomainResult: savedVersion, holdsInput: (f) => Boolean(f.start || f.end || f.time),
    onSuccess: () => onSaved(), onRejected: () => setReview(null) });
  const asking = useRef(0);
  const preview = useCallback(async (values) => {
    const attempt = ++asking.current;
    const r = await api.get(`/care/w1/horses/${encodeURIComponent(horseId)}/instructions/${encodeURIComponent(mealId)}/preview`,
      { ...editor.requestConfig, params: values });
    return attempt === asking.current ? r.data : null;
  }, [horseId, mealId, editor.requestConfig]);
  useEffect(() => { setReview(null); setNotice(""); }, [form]);   // a review is of what was typed, not of an older form

  const ask = async () => {
    setChecking(true); setNotice("");
    try { const answer = await preview(form); if (answer) setReview(answer); }
    catch { setNotice("The plan could not be checked. Nothing was saved. Try again."); }
    finally { setChecking(false); }
  };
  const save = async () => {
    if (editor.disabled || !review?.can_start) return;
    setChecking(true); setNotice("");
    try {
      // The command is only good for a few minutes, so it is asked for again; what it plans must be what was read.
      const fresh = await preview(form);
      if (!fresh) return;
      if (!fresh.can_start || !fresh.command || planOf(fresh) !== planOf(review)) {
        setReview(fresh); setNotice("The plan changed since you read it. Read it again before saving."); return;
      }
      setChecking(false);
      await editor.execute(fresh.command.action, fresh.command.data);
    } catch { setNotice("The plan could not be checked. Nothing was saved. Try again."); }
    finally { setChecking(false); }
  };
  const problems = Object.fromEntries((review?.problems || []).map((p) => [p.field, p.message]));
  const locked = editor.busy || editor.pending || editor.locked || checking;

  return (
    <div className="rounded-lg border border-equine-graphite/60 p-3 space-y-3" data-testid={`hay-form-${mealId}`}>
      <RecoveryStatus recovery={editor.recovery} />
      {!zoneChosen && <p role="status">This barn has not chosen its time zone, so these times are in {zone}. Set the barn's time zone in Settings first if that is wrong.</p>}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
        {FIELDS.map(([name, label, type]) => <label key={name} className="block">
          <div className="label-eyebrow mb-1.5">{label}</div>
          <input type={type} inputMode={type === "text" ? "numeric" : undefined} disabled={locked} value={form[name]}
            onChange={(e) => setForm({ ...form, [name]: e.target.value })} aria-invalid={Boolean(problems[name])}
            aria-describedby={problems[name] ? `hay-${mealId}-${name}-problem` : undefined} data-testid={`hay-${name}`} className={input} />
          {problems[name] && <p id={`hay-${mealId}-${name}-problem`} role="alert" className="mt-1">{problems[name]}</p>}
        </label>)}
      </div>
      {editor.error && <p role="alert">{editor.error}</p>}
      {notice && <p role="alert">{notice}</p>}
      {editor.pending && !editor.busy && <div role="status" data-testid="hay-checking">
        <p>This save has not been confirmed. What you entered is kept, and it is not sent again.</p>
        <button type="button" className="btn-secondary mt-1 min-h-[44px]" disabled={editor.locked} onClick={editor.check}>Check Saved Instruction</button>
      </div>}
      {review && !review.problems.length && review.instruction && <section aria-label="Review" className="space-y-1" data-testid="hay-review">
        <p className="text-equine-ivory">{review.instruction.hay} at {clockText(review.instruction.local_time)}, {review.feedings.length} {review.feedings.length === 1 ? "feeding" : "feedings"}:</p>
        <ul className="list-disc pl-5">{review.feedings.map((f) => <li key={f.scheduled_at}>{instructionDay(f.scheduled_at, review.zone || zone)}</li>)}</ul>
        <p className="text-equine-inkMuted">Each feeding can be recorded from {review.instruction.window_minutes_before} minutes before to {review.instruction.window_minutes_after} minutes after its time. Saving it sends a notice to the horse's owners.</p>
        {!review.can_start && review.reason && <p role="status">{review.reason.message}</p>}
      </section>}
      <div className="flex flex-wrap gap-2">
        {!review || review.problems.length ? <button type="button" className="btn-primary text-sm !py-2 !px-3 min-h-[44px] disabled:opacity-40" disabled={locked} onClick={ask} data-testid="hay-review-button">Review Plan</button>
          : <button type="button" className="btn-primary text-sm !py-2 !px-3 min-h-[44px] disabled:opacity-40" disabled={locked || editor.disabled || !review.can_start} onClick={save} data-testid="hay-save">Save Instruction</button>}
        <button type="button" className="btn-secondary text-sm !py-2 !px-3 min-h-[44px]" disabled={editor.busy} onClick={() => editor.guardLeave(onClose)}>Keep as Is</button>
      </div>
    </div>
  );
}
