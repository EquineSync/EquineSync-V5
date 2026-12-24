// FF-21-R004 / FF-21-R005: what happened on one task, chosen by the worker, never preset to Done (C5). Every outcome but
// Done asks why. On a task card it records on its own ("Record Outcome"); in bulk mode it is one row's choice, and the
// bulk bar records them all. A rehab session with limits in force, recorded Partly Done, also says what was done
// (FF-10-R007). Touches inside it never reach the swipeable card around it.
import React from "react";
import { minutesProblem } from "../../lib/rehabLimits";
import { REASON_LIMIT, choiceReady, needsReason } from "../../lib/taskOutcomes";

const field = "min-h-[44px] bg-equine-soft border border-equine-hairline rounded-lg px-2.5 text-sm text-equine-ink outline-none focus:border-equine-navy focus:ring-2 focus:ring-equine-navy/30";

export const emptyChoice = (outcome = "") => ({ outcome, reason: "", minutes: "", surface: "" });

// Whether a choice can be sent: TaskCard and Today both ask, so the button and the send never disagree.
export const outcomeReady = (task, choice, observes = false) => choiceReady(task, choice)
  && !(observes && choice.outcome === "partial" && minutesProblem(choice.minutes));

export default function TaskOutcomeForm({ task, choices, value, onChange, onRecord, onCancel, disabled = false,
  observes = false, reasonAlways = false, recordLabel = "Record Outcome", testPrefix, className = "" }) {
  const id = task.id;
  const set = (patch) => onChange({ ...value, ...patch });
  // A correction asks why whatever the new outcome is (the server refuses one without a reason).
  const asking = needsReason(value.outcome) || (reasonAlways && Boolean(value.outcome));
  const observing = observes && value.outcome === "partial";
  const problem = observing ? minutesProblem(value.minutes) : "";
  const ready = outcomeReady(task, value, observes) && (!reasonAlways || Boolean(value.reason.trim()));
  const stop = (e) => e.stopPropagation();
  const Shell = onRecord ? "form" : "div";
  const submit = (e) => { e.preventDefault(); if (ready && !disabled) onRecord(); };
  return (
    <Shell {...(onRecord ? { onSubmit: submit } : {})}
      onKeyDown={onCancel ? (e) => { if (e.key === "Escape") { e.stopPropagation(); onCancel(); } } : undefined}
      onTouchStart={stop} onTouchMove={stop} onTouchEnd={stop}
      className={`space-y-2 ${className}`} data-testid={`${testPrefix}-${id}`}>
      <fieldset>
        <legend className="text-sm text-equine-inkMuted mb-1">What happened</legend>
        <div className="flex flex-wrap gap-2">
          {choices.map((c) => {
            const chosen = value.outcome === c.outcome;
            return (
              <label key={c.outcome}
                className={`min-h-[44px] inline-flex items-center gap-2 px-3 rounded-full border text-sm cursor-pointer ${
                  chosen ? "bg-equine-chosen text-white border-equine-chosen" : "bg-equine-card text-equine-ink border-equine-hairline"}`}>
                <input type="radio" name={`${testPrefix}-outcome-${id}`} value={c.outcome} checked={chosen}
                  onChange={() => set({ outcome: c.outcome })} className="sr-only"
                  data-testid={`${testPrefix}-choice-${c.outcome}-${id}`} />
                {c.label}
              </label>
            );
          })}
        </div>
      </fieldset>
      {asking && (
        <label className="block text-sm text-equine-inkMuted">
          Reason
          <textarea value={value.reason} maxLength={REASON_LIMIT} rows={2} required
            onChange={(e) => set({ reason: e.target.value })} placeholder="What happened, and why"
            data-testid={`${testPrefix}-reason-${id}`} className={`${field} block w-full mt-1 py-2`} />
        </label>
      )}
      {observing && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="What was done">
          <input aria-label="Minutes done" inputMode="decimal" value={value.minutes} placeholder="Minutes done"
            aria-invalid={Boolean(problem)} onChange={(e) => set({ minutes: e.target.value })}
            data-testid={`${testPrefix}-minutes-${id}`} className={`${field} w-28`} />
          <input aria-label="Surface" value={value.surface} placeholder="Surface"
            onChange={(e) => set({ surface: e.target.value })} data-testid={`${testPrefix}-surface-${id}`} className={`${field} w-28`} />
          {problem && <div role="alert" className="w-full text-sm text-equine-clay">{problem}</div>}
        </div>
      )}
      {onRecord && (
        <div className="flex flex-wrap items-center gap-2">
          <button type="submit" disabled={disabled || !ready} data-testid={`${testPrefix}-record-${id}`}
            className="min-h-[44px] px-3 rounded-lg bg-equine-action text-equine-onAction text-sm disabled:opacity-40">
            {recordLabel}
          </button>
          {onCancel && <button type="button" onClick={onCancel} className="min-h-[44px] px-2 text-sm text-equine-inkMuted">Cancel</button>}
        </div>
      )}
    </Shell>
  );
}
