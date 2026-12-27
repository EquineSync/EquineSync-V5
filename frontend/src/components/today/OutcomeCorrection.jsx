// FF-21-R005 PR 2 / FF-09-R007: correct a recorded outcome from Today. Whether this person may is the server's answer
// (task.recorded.can_correct, from the rule its correction route applies); the screen never works it out from roles.
// recorded.corrected_by names how the record is put right: "correction" here; "own_record" for a turnout, vet or
// farrier task, which keeps its own record; "medications" for a dose (C58/C59). For those two the server's
// recorded.corrected_where says where it is corrected, or that it isn't corrected here, and the card shows that line.
// With the switch off Today's read carries no block, so nothing here shows.
import React, { useRef, useState } from "react";
import { toast } from "sonner";
import TaskOutcomeForm, { emptyChoice } from "./TaskOutcomeForm";
import { labelOf, outcomesFor } from "../../lib/taskOutcomes";
import { newCorrectionId, readCorrections, refusalWords, sendCorrection } from "../../lib/outcomeCorrections";

export default function OutcomeCorrection({ task, onCorrected }) {
  const recorded = task.recorded;
  const [choice, setChoice] = useState(null);   // null while closed
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [history, setHistory] = useState([]);
  const attempt = useRef(null);

  if (!recorded) return null;
  const where = typeof recorded.corrected_where === "string" ? recorded.corrected_where.trim() : "";
  if (recorded.corrected_by !== "correction" && where) {
    return <div className="mt-1 ml-[54px] text-sm text-equine-inkMuted" data-testid={`task-corrected-where-${task.id}`}>{where}</div>;
  }
  if (recorded.can_correct !== true) return null;

  const open = () => {
    attempt.current = newCorrectionId();
    setProblem("");
    setChoice(emptyChoice());
    readCorrections(task.id).then(setHistory, () => setHistory([]));   // the history is a help, never a gate
  };
  const close = () => { setChoice(null); attempt.current = null; };
  const save = async () => {
    if (busy || !choice?.outcome || !choice.reason.trim()) return;
    setBusy(true);
    setProblem("");
    try {
      await sendCorrection(task.id, { client_correction_id: attempt.current, completion_id: recorded.completion_id,
        outcome: choice.outcome, reason: choice.reason.trim() });
      toast.success(`${task.title || "Task"}: corrected to ${labelOf(choice.outcome)}`);
      close();
      onCorrected?.();
    } catch (error) {
      setProblem(refusalWords(error));   // the same id is kept, so trying again replays this correction
    } finally {
      setBusy(false);
    }
  };
  // A history row names both its outcomes. One this copy can't name (an outcome it doesn't know, or none) is left out,
  // never given a stand-in word.
  const lines = history.map((item) => ({ item, from: labelOf(item.before?.outcome), to: labelOf(item.after?.outcome) }))
    .filter((row) => row.from && row.to);

  return (
    <div className="mt-1 ml-[54px]">
      {!choice && (
        <button type="button" onClick={open} data-testid={`correct-btn-${task.id}`}
          className="min-h-[44px] px-2 text-sm text-equine-ink underline underline-offset-2">
          Correct
        </button>
      )}
      {choice && (
        <>
          <TaskOutcomeForm task={task} choices={outcomesFor(task).filter((c) => c.outcome !== recorded.outcome)}
            value={choice} onChange={setChoice} onRecord={save} onCancel={close} disabled={busy} reasonAlways
            recordLabel="Save Correction" testPrefix="task-correct" className="mt-1" />
          {problem && <div role="alert" className="mt-1 text-sm text-equine-clay" data-testid={`task-correct-problem-${task.id}`}>{problem}</div>}
          {lines.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-sm text-equine-inkMuted" data-testid={`task-corrections-${task.id}`}>
              {lines.map(({ item, from, to }) => (
                <li key={item.id}>
                  {`${from} to ${to}: ${item.reason}`}
                  {item.corrected_by_name ? ` (${item.corrected_by_name})` : ""}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
