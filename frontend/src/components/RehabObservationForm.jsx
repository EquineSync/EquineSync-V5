// FF-10-R007 slice 2: what was actually done in a rehab session with limits in force, asked before it is recorded,
// on the Rehab page and on Today. A form: Enter records, Escape cancels; minutes that cannot be read as a number
// are refused with a message, never dropped. Touches inside it never reach a swipeable card around it.
import React from "react";
import { minutesProblem } from "../lib/rehabLimits";

const field = "min-h-[44px] bg-equine-soft border border-equine-hairline rounded-lg px-2.5 text-[12.5px] text-equine-ink outline-none focus:border-equine-navy focus:ring-2 focus:ring-equine-navy/30";

export const emptyObservation = () => ({ minutes: "", surface: "", notes: "" });

export default function RehabObservationForm({ value, onChange, onRecord, onCancel, disabled = false, testPrefix,
  taskId, className = "" }) {
  const problem = minutesProblem(value.minutes);
  const [shown, setShown] = React.useState(false);
  const submit = (e) => {
    e.preventDefault();
    if (problem) { setShown(true); return; }
    onRecord();
  };
  const stop = (e) => e.stopPropagation();
  return (
    <form onSubmit={submit} onKeyDown={(e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } }}
      onTouchStart={stop} onTouchMove={stop} onTouchEnd={stop} role="group" aria-label="What was done"
      className={`flex flex-wrap items-center gap-2 ${className}`} data-testid={`${testPrefix}-${taskId}`}>
      <input autoFocus aria-label="Minutes done" inputMode="decimal" value={value.minutes} placeholder="Minutes done"
        aria-invalid={Boolean(shown && problem)} aria-describedby={shown && problem ? `${testPrefix}-problem-${taskId}` : undefined}
        onChange={(e) => onChange({ ...value, minutes: e.target.value })} data-testid={`${testPrefix}-minutes-${taskId}`} className={`${field} w-28`} />
      <input aria-label="Surface" value={value.surface} placeholder="Surface"
        onChange={(e) => onChange({ ...value, surface: e.target.value })} data-testid={`${testPrefix}-surface-${taskId}`} className={`${field} w-28`} />
      <input aria-label="Notes" value={value.notes} placeholder="Notes"
        onChange={(e) => onChange({ ...value, notes: e.target.value })} data-testid={`${testPrefix}-notes-${taskId}`} className={`${field} flex-1 min-w-[8rem]`} />
      <button type="submit" disabled={disabled} data-testid={`${testPrefix}-save-${taskId}`}
        className="min-h-[44px] px-3 rounded-lg bg-equine-navy text-white text-[12px] disabled:opacity-40">Record</button>
      <button type="button" onClick={onCancel} className="min-h-[44px] px-2 text-[12px] text-equine-inkMuted">Cancel</button>
      {shown && problem && <div role="alert" id={`${testPrefix}-problem-${taskId}`} className="w-full text-[12px] text-equine-clay"
        data-testid={`${testPrefix}-problem-${taskId}`}>{problem}</div>}
    </form>
  );
}
