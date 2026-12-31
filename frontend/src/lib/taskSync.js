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

// FF-21-R005: each row is {task_id, outcome, reason}, its outcome chosen by the worker. Nothing here sets one (C5): a
// row with no outcome, or with no reason where one is asked, refuses the whole send before anything is queued.
const OUTCOMES = new Set(["done", "partial", "skipped", "refused", "issue"]);
const reasonText = (row) => String(row?.reason || "").trim();
const rowProblem = (row) => !row || typeof row !== "object" || typeof row.task_id !== "string" || !row.task_id
  || !OUTCOMES.has(row.outcome) || (row.outcome !== "done" && !reasonText(row));
// A Done row is sent exactly as before this change, with no payload of its own; any other carries its reason, where
// the skip route has always put it (task_engine.skip_task).
const reasonPayload = (row) => (row.outcome === "done" ? {} : { payload_actual: { reason: reasonText(row) } });
export const BULK_UNCHOSEN = "Choose an outcome for each selected task, with a reason where one is asked.";

export const enqueueBulkComplete = (rows, { shared_note, turnout_task_ids = [] } = {}) => {
  if (!rows.length) return null;
  if (rows.some(rowProblem)) return Promise.reject(new Error(BULK_UNCHOSEN));
  const task_ids = rows.map((row) => row.task_id);
  const byId = new Map(rows.map((row) => [row.task_id, row]));
  const turnoutIds = new Set(turnout_task_ids.filter(id => byId.has(id)));
  if (turnoutIds.size) {
    // Each turnout gets its existing exact-receipt reconciliation surface.
    // Non-turnout selections retain the existing bulk command and retries.
    const others = rows.filter(row => !turnoutIds.has(row.task_id));
    return wq.withCompletionKeys([...turnoutIds], async () => {
      const commands = others.length ? [enqueueBulkComplete(others, { shared_note })] : [];
      for (const id of turnoutIds) {
        const row = byId.get(id);
        commands.push(enqueueComplete(id, { outcome: row.outcome, ...reasonPayload(row), notes: shared_note, turnout: true }));
      }
      const results = await Promise.allSettled(commands);
      const accepted = results.filter(result => result.status === "fulfilled");
      if (accepted.length === results.length) return accepted[0].value;
      if (!accepted.length) throw results[0].reason;
      const error = new Error(`${accepted.length} of ${results.length} submissions were queued. Review their status before submitting the remaining tasks.`);
      error.partialQueueSave = true;
      throw error;
    });
  }
  const items = rows.map((row) => ({
    task_id: row.task_id, client_completion_id: newClientCompletionId(), outcome: row.outcome,
    ...reasonPayload(row), completed_at: new Date().toISOString(),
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
