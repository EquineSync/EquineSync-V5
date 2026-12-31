import useCareEditor from "../../hooks/useCareEditor";
import { InstructionReviewNotices } from "../InstructionReviewNotice";
import usePrivateAttachments from "../../hooks/usePrivateAttachments";
import CareEditorStatus from "../CareEditorStatus";
import React, { useCallback, useRef, useState } from "react";
import { Check, X, AlertTriangle, Clock, CheckCircle2, Paperclip, MoreHorizontal } from "lucide-react";
import { barnTaskTime } from "../../lib/barnTime";
import { Link, useInRouterContext } from "react-router-dom";
import { CATEGORY_META } from "../../lib/todayMeta";
import { SyncDot } from "./SyncBadges";
import FeedTaskInstructions from "../FeedTaskInstructions";
import useFeedInstructionReview from "../../hooks/useFeedInstructionReview";
import { limitLines, observationPayload } from "../../lib/rehabLimits";
import RehabObservationForm, { emptyObservation } from "../RehabObservationForm";
import TaskOutcomeForm, { emptyChoice, outcomeReady } from "./TaskOutcomeForm";
import OutcomeCorrection from "./OutcomeCorrection";
import { PARTLY_DONE_SO_FAR, completes, labelOf, otherOutcomesFor, outcomesFor, reasonOf, recordedWords, skips } from "../../lib/taskOutcomes";

/**
 * TaskCard — swipe right/left on touch, button on desktop. Bulk-select
 * mode swaps the icon for a checkbox. Preserves operational urgency
 * with the Critical badge and the one-thumb 44px tap target.
 */
// A link to the horse's care plan: through the router where there is one (Back then records where it came from).
function InstructionsLink({ horseId, label }) {
  const routed = useInRouterContext();
  const to = `/horses/${encodeURIComponent(horseId)}?tab=care#care-plan`;
  const props = { className: "min-h-[44px] inline-flex items-center text-sm underline mr-3",
                  "data-testid": `task-instructions-link-${horseId}` };
  return routed ? <Link to={to} {...props}>View current instructions{label}</Link> : <a href={to} {...props}>View current instructions{label}</a>;
}

const TaskCard = ({
  task, horses, onComplete, onSkip, onSelectToggle,
  selected, bulkMode, syncStateForTask, onFeedReviewChange, instructionReviews, timezone, localDate,
  bulkChoice, onBulkChoice, onCorrected,
}) => {
  const meta = CATEGORY_META[task.category] || CATEGORY_META.custom;
  const Icon = meta.icon;
  const horseNames = (task.linked_horse_ids || []).map((id) => horses[id]?.name).filter(Boolean);
  const horsesLabel = horseNames.length === 0 ? "All horses"
    : horseNames.length <= 2 ? horseNames.join(" · ")
    : `${horseNames.slice(0, 2).join(" · ")} +${horseNames.length - 2}`;

  const [dx, setDx] = useState(0);
  const [evidence, setEvidence] = useState([]);
  // FF-10-R007 slice 2 (CARE_REHAB_LIMITS_ENABLED): the limits in force, read with the task, as on the Rehab page.
  // A rehab session with limits asks what was actually done before it is recorded; with none (or the lane off) a
  // tap or a swipe records it as before.
  const limits = limitLines(task.current_limits, horses);
  const observes = task.category === "rehab" && Boolean(task.current_limits);
  const [observing, setObserving] = useState(null);
  // FF-21-R004: another outcome than Done, chosen by the worker with its reason (null while closed).
  const [picking, setPicking] = useState(null);
  const startRef = useRef({ x: 0, t: 0, active: false });
  const completed = task.status === "completed" || task.status === "skipped";
  const readOnly = completed || Boolean(task.pendingFeedOutcome);
  const feedReview = useFeedInstructionReview(task);
  const updateFeedReview = feedReview.update;
  const reportFeedReview = useCallback(state=>{
    updateFeedReview(state);onFeedReviewChange?.(task.id,state);
  },[updateFeedReview,onFeedReviewChange,task.id]);

  const files = usePrivateAttachments({ adapter: "care_editor_task_evidence", subjectId: task.id, sourceVersion: "everyday-editor:v1", enabled: !readOnly });
  const editor = useCareEditor({ name: "task_evidence", subjectId: task.id, form: { files: evidence },
    setForm: saved => setEvidence(saved.files || []), enabled: !readOnly, label: `Evidence for ${task.title}` });
  const [attachmentError, setAttachmentError] = useState("");
  const selectionGate = useRef(false);
  const selectEvidence = async selectedFiles => {
    if (selectionGate.current || !files.ready || editor.locked) return;
    selectionGate.current = true; setAttachmentError("");
    const current = editor.capture();
    try {
      const retained = [];
      for (const file of selectedFiles) retained.push(await files.preserve(file));
      if (current()) setEvidence(previous => [...previous, ...retained]);
    } catch (error) { if (current()) setAttachmentError(error.message); }
    finally { selectionGate.current = false; }
  };
  const completeWithEvidence = async (extra = {}) => {
    if (selectionGate.current || files.busy || editor.locked) return false;
    // Only an outcome that says the care was done waits for the feed instructions to be read (C65's rule too).
    const instructionsCurrent = completes(extra.outcome || "done") ? feedReview.capture() : () => true;
    if (!instructionsCurrent()) return false;
    const current = editor.capture();
    try {
      const references = [];
      for (const file of evidence) references.push(await files.reference(file.attachment_id, "task_evidence", task.id));
      if (!current() || !instructionsCurrent()) return false;
      if (evidence.length) await editor.recovery.flush();
      if (!current() || !instructionsCurrent()) return false;
      const queued = await onComplete(task, { evidence_attachments: references, ...extra });
      if (queued && current()) { setObserving(null); setPicking(null); }
      if (queued && current() && evidence.length) { await editor.recovery.complete(); setEvidence([]); }
      return queued;
    } catch (error) { if (current()) setAttachmentError(error.message || "Evidence could not be preserved. The task was not submitted."); return false; }
  };

  // While the form is open another tap or swipe never clears what was typed.
  const startComplete = () => (observes ? (observing || setObserving(emptyObservation())) : completeWithEvidence());
  const recordObserved = () => completeWithEvidence({ payload_actual: observationPayload(task.current_limits, observing) });
  // The picker opens empty from its button, and at Not Done from a swipe left: never at Done (C5). While it is open,
  // another tap or swipe keeps what was typed.
  const openPicker = (outcome = "") => setPicking((open) => open || emptyChoice(outcome));
  const recordPicked = async () => {
    const choice = picking;
    if (!choice || !outcomeReady(task, choice, observes)) return;
    const reason = reasonOf(choice);
    if (skips(choice.outcome)) {
      if (await onSkip(task, { refused: choice.outcome === "refused", reason })) setPicking(null);
      return;
    }
    const observed = observes && choice.outcome === "partial"
      ? observationPayload(task.current_limits, { minutes: choice.minutes, surface: choice.surface, notes: "" }) : {};
    await completeWithEvidence({ outcome: choice.outcome, payload_actual: { ...observed, reason } });
  };

  const onTouchStart = (e) => {
    if (readOnly || bulkMode) return;
    const t = e.touches[0];
    startRef.current = { x: t.clientX, t: Date.now(), active: true };
  };
  const onTouchMove = (e) => {
    if (!startRef.current.active) return;
    const t = e.touches[0];
    const delta = t.clientX - startRef.current.x;
    setDx(Math.max(-100, Math.min(feedReview.ready ? 160 : 0, delta)));
  };
  const onTouchEnd = () => {
    if (!startRef.current.active) return;
    startRef.current.active = false;
    if (dx > 90) {
      if (!feedReview.capture()()) { setDx(0); return; }
      setDx(180);
      setTimeout(() => { setDx(0); startComplete(); }, 180);
    } else if (dx < -70) {
      setDx(-120);
      setTimeout(() => { setDx(0); openPicker("skipped"); }, 180);
    } else {
      setDx(0);
    }
  };

  const swipeOpacity = Math.min(1, Math.abs(dx) / 90);
  const sync = syncStateForTask(task.id);

  return (
    <div className="relative" data-testid={`task-row-${task.id}`}>
      {dx > 4 && (
        <div className="absolute inset-y-0 left-0 right-0 rounded-2xl bg-equine-sage/15 flex items-center pl-5 pointer-events-none"
             style={{ opacity: swipeOpacity }}>
          <Check strokeWidth={2} className="w-5 h-5 text-equine-sage" />
          <span className="ml-2 text-sm text-equine-ink font-medium tracking-wide">Complete</span>
        </div>
      )}
      {dx < -4 && (
        <div className="absolute inset-y-0 left-0 right-0 rounded-2xl bg-equine-clay/15 flex items-center justify-end pr-5 pointer-events-none"
             style={{ opacity: swipeOpacity }}>
          <span className="mr-2 text-sm text-equine-clay font-medium tracking-wide">Not Done</span>
          <X strokeWidth={2} className="w-5 h-5 text-equine-clay" />
        </div>
      )}

      <div
        className={`relative border rounded-2xl px-4 py-3.5 transition-transform duration-150 ease-out
          ${completed ? "bg-equine-soft/60 border-dashed border-equine-graphite/40" : "bg-equine-card border-equine-hairline"}
          ${selected ? "ring-2 ring-equine-lavender" : ""}`}
        style={{ transform: `translateX(${dx}px)` }}
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onTouchEnd={onTouchEnd}
      >
        <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1">
          {bulkMode ? (
            <button
              onClick={() => onSelectToggle(task.id)}
              data-testid={`bulk-toggle-${task.id}`}
              className={`flex-shrink-0 w-6 h-6 rounded-md border-2 flex items-center justify-center transition-colors
                ${selected ? "bg-equine-chosen border-equine-chosen text-white" : "border-equine-graphite hover:border-equine-navy"}`}
              aria-label={selected ? "Deselect" : "Select"}
            >
              {selected && <Check className="w-3.5 h-3.5" strokeWidth={3} />}
            </button>
          ) : (
            <div className={`w-10 h-10 rounded-xl bg-equine-soft border border-equine-hairline flex items-center justify-center flex-shrink-0 ${completed ? "opacity-60" : ""}`}>
              <Icon strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
            </div>
          )}
          <div className="flex-1 min-w-[10rem]">
            <div className="flex flex-wrap items-center gap-x-2 mb-0.5">
              <div className="text-[15px] text-equine-ink font-medium break-words min-w-0">{task.title}</div>
              {task.priority === "critical" && (
                <span className="inline-flex items-center gap-1 text-sm uppercase tracking-[0.06em] text-equine-clay font-semibold">
                  <AlertTriangle className="w-3 h-3" /> Critical
                </span>
              )}
            </div>
            <div className="flex items-center gap-2 text-sm text-equine-inkMuted flex-wrap">
              <Clock className="w-3 h-3" />
              <span>{barnTaskTime(task.scheduled_at, timezone, localDate)}</span>
              <span className="text-equine-inkMuted">·</span>
              <span className="truncate">{horsesLabel}</span>
              {task.assignee_role && (
                <>
                  <span className="text-equine-inkMuted">·</span>
                  <span className="capitalize">{task.assignee_role.replace(/_/g, " ")}</span>
                </>
              )}
            </div>
          </div>

          <div className="ml-auto flex items-center gap-1.5 flex-shrink-0">
            {sync && <SyncDot state={sync} />}
            {task.pendingFeedOutcome ? (
              <span>{labelOf(task.pendingFeedOutcome) || "Outcome"} awaiting confirmation</span>
            ) : completed ? (
              <span className={`inline-flex items-center gap-1.5 text-sm ${task.status === "skipped" ? "text-equine-inkMuted" : "text-equine-ink"}`}
                data-testid={`task-recorded-${task.id}`}>
                {task.status === "skipped" ? <X aria-hidden="true" className="w-5 h-5" />
                  : task.recorded_outcome === "issue" ? <AlertTriangle aria-hidden="true" className="w-5 h-5" />
                    : <CheckCircle2 aria-hidden="true" className="w-5 h-5" />}
                <span>{recordedWords(task)}</span>
              </span>
            ) : !bulkMode ? (
              <>
                <label
                  data-testid={`task-evidence-label-${task.id}`}
                  className="inline-flex items-center justify-center w-11 h-11 rounded-xl text-equine-inkMuted hover:bg-equine-lilac/10 transition-colors cursor-pointer"
                  aria-label="Attach task evidence"
                  title="Attach task evidence"
                >
                  <Paperclip className="w-4 h-4" strokeWidth={2} />
                  <input
                    type="file"
                    multiple
                    data-testid={`task-evidence-input-${task.id}`}
                    className="sr-only"
                    disabled={(!files.ready || files.busy || editor.locked) || editor.busy || editor.pending || editor.locked}
                    onChange={(e) => { selectEvidence(Array.from(e.target.files || [])); e.target.value = ""; }}
                  />
                </label>
                <button
                  type="button"
                  onClick={() => (picking ? setPicking(null) : openPicker())}
                  data-testid={`other-outcome-btn-${task.id}`}
                  className="inline-flex items-center justify-center w-11 h-11 rounded-xl text-equine-inkMuted hover:bg-equine-lilac/10 transition-colors"
                  aria-label="Other outcome"
                  aria-expanded={Boolean(picking)}
                  title="Other Outcome"
                >
                  <MoreHorizontal className="w-5 h-5" strokeWidth={2} />
                </button>
                <button
                  onClick={startComplete}
                  disabled={files.busy || editor.locked || !feedReview.ready}
                  data-testid={`complete-btn-${task.id}`}
                  className="inline-flex items-center justify-center w-11 h-11 rounded-xl bg-equine-action text-equine-onAction shadow-sm hover:bg-equine-actionHover active:scale-95 transition-all"
                  aria-label="Complete task"
                >
                  <Check className="w-5 h-5" strokeWidth={2.2} />
                </button>
              </>
            ) : null}
          </div>
        </div>
        <FeedTaskInstructions task={task} horses={horses} onReviewChange={reportFeedReview}/>
        {limits.length > 0 && (
          <div className="mt-2 ml-[54px] space-y-0.5" data-testid={`task-limits-${task.id}`}>
            {limits.map((l) => <div key={l.key} className="text-sm text-equine-inkMuted">{l.text}{l.notes ? ` · ${l.notes}` : ""}</div>)}
          </div>
        )}
        {!readOnly && !bulkMode && observing && (
          <RehabObservationForm value={observing} onChange={setObserving} onRecord={recordObserved} onCancel={() => setObserving(null)}
            disabled={files.busy || editor.locked || !feedReview.ready} testPrefix="task-observe" taskId={task.id} className="mt-2 ml-[54px]" />
        )}
        {!readOnly && !bulkMode && picking && (
          <TaskOutcomeForm task={task} choices={otherOutcomesFor(task)} value={picking} onChange={setPicking}
            onRecord={recordPicked} onCancel={() => setPicking(null)} observes={observes}
            disabled={files.busy || editor.locked || (completes(picking.outcome) && !feedReview.ready)}
            testPrefix="task-outcome" className="mt-2 ml-[54px]" />
        )}
        {/* FF-21-R005: in bulk mode each selected row says its own outcome before anything is sent. */}
        {!readOnly && bulkMode && selected && onBulkChoice && (
          <TaskOutcomeForm task={task} choices={outcomesFor(task)} value={bulkChoice || emptyChoice()}
            onChange={(choice) => onBulkChoice(task.id, choice)} observes={false}
            testPrefix="bulk-outcome" className="mt-2 ml-[38px]" />
        )}
        {!readOnly && task.status === "in_progress" && task.recorded_outcome === "partial" && (
          <div className="mt-1 ml-[54px] text-sm text-equine-inkMuted" data-testid={`task-partly-done-${task.id}`}>{PARTLY_DONE_SO_FAR}</div>
        )}
        {/* FF-21-R005 PR 2: a recorded outcome is corrected where the server says this person may. */}
        {/* A fresh progress record for the same task must never inherit another record's draft or retry ID. */}
        {!task.pendingFeedOutcome && !bulkMode && onCorrected && (
          <OutcomeCorrection key={JSON.stringify([task.id, task.recorded?.completion_id])}
            task={task} onCorrected={onCorrected} />
        )}
        {!readOnly && <InstructionReviewNotices task={task} horses={horses} reviews={instructionReviews} />}
        {/* FF-08-R009: the horse's current care plan, one tap from the task. */}
        {(task.linked_horse_ids || []).filter((id) => horses[id]).slice(0, 3).map((id) => (
          <InstructionsLink key={id} horseId={id}
                            label={(task.linked_horse_ids || []).length > 1 ? ` for ${horses[id]?.name || "this horse"}` : ""} />
        ))}
        {!readOnly && !bulkMode && <div className="mt-2"><CareEditorStatus editor={editor} />
          {(attachmentError || files.error) && <div role="alert">{attachmentError || files.error}</div>}
          {files.files.filter(file => !evidence.some(selectedFile => selectedFile.attachment_id === file.attachment_id)).map(file => <button type="button" key={file.attachment_id} className="underline text-sm mr-3" onClick={() => setEvidence(previous => [...previous, file])}>Use retained file: {file.name}</button>)}
        </div>}
        {!readOnly && !bulkMode && evidence.length > 0 && (
          <div
            data-testid={`task-evidence-summary-${task.id}`}
            className="mt-3 ml-[54px] rounded-lg border border-equine-lilac/25 bg-equine-lilac/10 px-3 py-2 text-sm text-equine-inkMuted"
          >
            {evidence.length} evidence file{evidence.length === 1 ? "" : "s"} preserved privately; bound to the task only after completion is recorded
          </div>
        )}
      </div>
    </div>
  );
};

export default TaskCard;
