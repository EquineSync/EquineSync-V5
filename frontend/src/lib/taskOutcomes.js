// FF-21-R004 / FF-21-R005 / FF-09-R003: what a worker records for a care task on Today, in the words shown, keyed by
// the server's outcomes (task_engine CompleteBody). Done is its own button; no row is ever set to Done for the worker
// (C5): a bulk row has no outcome until one is chosen. Every outcome but Done asks why (care_task_outcomes.REASON_REQUIRED).

export const DONE = { outcome: "done", label: "Done" };
export const OTHER_OUTCOMES = [
  { outcome: "partial", label: "Partly Done" },
  { outcome: "skipped", label: "Not Done" },
  { outcome: "refused", label: "Refused" },
  { outcome: "issue", label: "Issue" },
];

// The longest reason kept, as the server keeps a correction's (care_task_outcomes.CorrectionIn).
export const REASON_LIMIT = 1000;

const TURNOUT = new Set(["turnout_out", "turnout_in"]);
export const isTurnout = (task) => TURNOUT.has(task?.category);

// Turnout records through its own writer (core/turnout_recording), which closes the task whatever the outcome, so a
// partial turnout is recorded on the Turnout screen's steps, never here.
export const otherOutcomesFor = (task) => (isTurnout(task) ? OTHER_OUTCOMES.filter((c) => c.outcome !== "partial") : OTHER_OUTCOMES);
export const outcomesFor = (task) => [DONE, ...otherOutcomesFor(task)];

export const labelOf = (outcome) => [DONE, ...OTHER_OUTCOMES].find((c) => c.outcome === outcome)?.label || "";
export const needsReason = (outcome) => Boolean(outcome) && outcome !== "done";
// Done and Partly Done say the care was done (care_instruction_reviews.COMPLETING_OUTCOMES): only those wait for the
// feed instructions to be reviewed, meet the urgent-change hold, or ask a rehab session what was done.
export const completes = (outcome) => outcome === "done" || outcome === "partial";
// Not Done and Refused go to the skip route, which keeps the reason as it always has.
export const skips = (outcome) => outcome === "skipped" || outcome === "refused";

// The status shown until the server answers. A partial shows none: with outcomes on it leaves the task open.
export const optimisticStatus = (outcome) => (skips(outcome) ? "skipped" : outcome === "partial" ? null : "completed");

export const reasonOf = (choice) => String(choice?.reason || "").trim();
// A choice is ready to send once it has an outcome this task offers, and a reason where one is asked.
export const choiceReady = (task, choice) => outcomesFor(task).some((c) => c.outcome === choice?.outcome)
  && (!needsReason(choice.outcome) || reasonOf(choice).length > 0)
  && reasonOf(choice).length <= REASON_LIMIT;

// What a recorded task's record says (GET /tasks/today's recorded_outcome). Without one, the status says it, as before.
const RECORDED = {
  done: "Recorded complete",
  partial: "Recorded partly done",
  skipped: "Not completed",
  refused: "Recorded as refused",
  issue: "Recorded as an issue",
};
export const recordedWords = (task) => (Object.prototype.hasOwnProperty.call(RECORDED, task?.recorded_outcome)
  ? RECORDED[task.recorded_outcome]
  : task?.status === "skipped" ? "Not completed" : "Recorded complete");
// A task still open with a partial on record.
export const PARTLY_DONE_SO_FAR = "Partly done so far. Record the rest when it is finished.";
