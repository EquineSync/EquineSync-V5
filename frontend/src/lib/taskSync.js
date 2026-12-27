/**
 * Offline-tolerant Task completion queue.
 *
 * Since WS-D4 this is an adapter over lib/writeQueue.js: task completions,
 * skips and bulk completes ride the same localStorage queue, retry ladder and
 * header badge as the field writes. Idempotent on the server via
 * `client_completion_id`. The public API is unchanged.
 */
import * as wq from "./writeQueue";

const TASK_KINDS = new Set(["task_complete", "task_skip", "task_bulk_complete"]);
const isTaskItem = (x) => TASK_KINDS.has(x.kind);

export const newClientCompletionId = wq.newClientWriteId;

export const subscribeSyncState = (fn) => wq.subscribe((q) => fn(q.filter(isTaskItem).map(_legacyShape)));

// Consumers (Today, engineTasks, SyncBadges) read task_id / task_ids / kind
// "bulk" off the item; keep that shape.
const _legacyShape = (x) => ({
  ...x,
  task_id: x.meta?.task_id,
  // A partly refused bulk answers only for the tasks the server refused.
  task_ids: x.failedTaskIds || x.meta?.task_ids,
  kind: x.kind === "task_bulk_complete" ? "bulk" : "single",
  action: x.kind === "task_skip" ? "skip" : "complete",
});

export const enqueueComplete = (
  task_id,
  { outcome = "done", payload_actual = {}, notes, media_ids = [], evidence_attachments = [], client_completion_id = newClientCompletionId(), completed_at = new Date().toISOString(), turnout_source_version, turnout = false } = {},
) => {
  return wq.enqueue("task_complete", {
    path: `/tasks/${task_id}/complete`,
    body: { client_completion_id, outcome, payload_actual, media_ids, evidence_attachments,
            notes: notes || null, completed_at, ...(turnout_source_version ? { turnout_source_version } : {}) },
    meta: { task_id, ...(turnout ? { turnout: true } : {}) },
  });
};

// completed_at: when the skip was recorded on this device, so a note typed offline is dated by when it was typed
// (owner transparency T4), as enqueueComplete does.
export const enqueueSkip = (task_id, { refused = false, reason, notes, client_completion_id = newClientCompletionId(), completed_at = new Date().toISOString(), turnout_source_version, turnout = false } = {}) => {
  return wq.enqueue("task_skip", {
    path: `/tasks/${task_id}/skip`,
    body: { client_completion_id, refused, reason: reason || null, notes: notes || null, completed_at, ...(turnout_source_version ? { turnout_source_version } : {}) },
    meta: { task_id, ...(turnout ? { turnout: true } : {}) },
  });
};

export const enqueueBulkComplete = (task_ids, { shared_note, turnout_task_ids = [] } = {}) => {
  if (!task_ids.length) return null;
  const turnoutIds = new Set(turnout_task_ids.filter(id => task_ids.includes(id)));
  if (turnoutIds.size) {
    // Each turnout gets its existing exact-receipt reconciliation surface.
    // Non-turnout selections retain the existing bulk command and retries.
    const otherIds = task_ids.filter(id => !turnoutIds.has(id));
    return wq.withCompletionKeys([...turnoutIds], async () => {
      const commands = otherIds.length ? [enqueueBulkComplete(otherIds, { shared_note })] : [];
      for (const id of turnoutIds) commands.push(enqueueComplete(id, { notes: shared_note, turnout: true }));
      const results = await Promise.allSettled(commands);
      const accepted = results.filter(result => result.status === "fulfilled");
      if (accepted.length === results.length) return accepted[0].value;
      if (!accepted.length) throw results[0].reason;
      const error = new Error(`${accepted.length} of ${results.length} submissions were queued. Review their status before submitting the remaining tasks.`);
      error.partialQueueSave = true;
      throw error;
    }, { bulk: otherIds.length > 0 });
  }
  const items = task_ids.map((tid) => ({
    task_id: tid, client_completion_id: newClientCompletionId(), outcome: "done", completed_at: new Date().toISOString(),
  }));
  return wq.enqueue("task_bulk_complete", {
    path: "/tasks/bulk-complete",
    body: { client_completion_id: newClientCompletionId(), items, shared_note: shared_note || null },
    meta: { task_ids },
  });
};

export const getPendingForTask = (task_id) =>
  wq.getPending((x) => isTaskItem(x) && (x.meta?.task_id === task_id || x.meta?.task_ids?.includes(task_id))).map(_legacyShape)
    .filter((x) => x.task_id === task_id || x.task_ids?.includes(task_id));

export const getQueueSummary = () => {
  const q = wq.load().filter(isTaskItem);
  return {
    pending: q.filter((x) => x.state === "queued" || x.state === "syncing").length,
    failed: q.filter((x) => x.state === "failed").length,
    total: q.length,
  };
};

export const retryFailed = wq.retryFailed;
export const clearSynced = wq.clearSynced;

export const reconcileTurnoutForTask = async taskId => {
  const pending = getPendingForTask(taskId).filter(item => item.body?.turnout_source_version || item.meta?.turnout);
  for (const item of pending) await wq.reconcileTurnout(item.id);
};
