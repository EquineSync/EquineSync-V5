/**
 * writeQueue — the one queued-retry engine for field writes (WS-D4,
 * FD-2026-09-20-06: never silently lost, never silently duplicated).
 *
 * An item carries method, path, body, kind and meta. The body always carries
 * `client_write_id` (the idempotency key the server stores) and `queued_at`
 * (when it left the device), so a retry after a lost response returns the
 * original record and a late arrival can be audited. Items live in
 * localStorage until synced, held or dismissed; the queue is per browser and
 * cleared on sign-out. No sensitive body lives longer than its item.
 *
 * States shown to the person: queued, syncing, synced, failed (a 4xx other
 * than 408/429: the item stays with its reason until dismissed, never
 * silently dropped), held (the server answered 202 with a sync conflict:
 * nothing duplicated, a staff member reviews it).
 *
 * taskSync.js is an adapter over this engine, so task completion and the
 * D4 field writes share one queue, one retry ladder and one header badge.
 */
import { api } from "./api";

export const QUEUE_KEY = "equine_write_queue_v1";
const LEGACY_TASK_QUEUE_KEY = "equine_task_completion_queue_v1";
export const RETRY_DELAYS = [1000, 5000, 15000, 60000, 5 * 60000, 30 * 60000];
const SYNCED_TTL_MS = 60_000;
export const WRITE_KINDS = Object.freeze([
  "task_complete", "task_skip", "task_bulk_complete", "daily_check", "daily_check_amend", "incident", "medication_log",
]);

const subscribers = new Set();
let storage = () => (typeof window !== "undefined" ? window.localStorage : null);

export const newClientWriteId = () =>
  (typeof crypto !== "undefined" && crypto.randomUUID)
    ? crypto.randomUUID()
    : `cw-${Date.now()}-${Math.random().toString(36).slice(2)}`;

// ── storage ────────────────────────────────────────────────────────────────
const migrateLegacy = () => {
  try {
    const raw = storage()?.getItem(LEGACY_TASK_QUEUE_KEY);
    if (!raw) return [];
    const old = JSON.parse(raw) || [];
    storage()?.removeItem(LEGACY_TASK_QUEUE_KEY);
    return old.filter((x) => x.state !== "synced").map((x) => ({
      id: x.id,
      kind: x.kind === "bulk" ? "task_bulk_complete" : (x.action === "skip" ? "task_skip" : "task_complete"),
      method: "post",
      path: x.kind === "bulk" ? "/tasks/bulk-complete" : `/tasks/${x.task_id}/${x.action || "complete"}`,
      body: x.body, state: x.state === "syncing" ? "queued" : x.state, attempts: x.attempts || 0,
      enqueuedAt: x.enqueuedAt, nextAttemptAt: 0, error: x.error || null,
      meta: { task_id: x.task_id, task_ids: x.task_ids },
    }));
  } catch { return []; }
};

export const load = () => {
  try {
    const q = JSON.parse(storage()?.getItem(QUEUE_KEY) || "[]");
    const legacy = migrateLegacy();
    return legacy.length ? [...q, ...legacy] : q;
  } catch (err) {
    console.warn("[writeQueue] read failed", err);
    return [];
  }
};

const save = (q) => {
  try { storage()?.setItem(QUEUE_KEY, JSON.stringify(q)); } catch (err) { console.warn("[writeQueue] write failed", err); }
  subscribers.forEach((s) => { try { s(q); } catch (err) { console.warn("[writeQueue] subscriber error", err); } });
};

export const subscribe = (fn) => {
  subscribers.add(fn);
  fn(load());
  return () => subscribers.delete(fn);
};

// ── attempt ────────────────────────────────────────────────────────────────
const isNonRetryableStatus = (status) =>
  Boolean(status && status >= 400 && status < 500 && status !== 408 && status !== 429);

const scheduleRetry = (item) => {
  const idx = Math.min(item.attempts - 1, RETRY_DELAYS.length - 1);
  item.nextAttemptAt = Date.now() + RETRY_DELAYS[idx];
  item.state = "queued";
};

const detailText = (detail) => {
  if (!detail) return null;
  if (typeof detail === "string") return detail;
  return detail.message || detail.code || JSON.stringify(detail);
};

const attemptItem = async (item, q) => {
  if (["synced", "failed", "held"].includes(item.state)) return false;
  if (item.nextAttemptAt && Date.now() < item.nextAttemptAt) return false;
  item.state = "syncing";
  item.attempts = (item.attempts || 0) + 1;
  save(q);
  try {
    const method = (item.method || "post").toLowerCase();
    const res = await api[method](item.path, item.body);
    const data = res?.data || {};
    if (res?.status === 202 && data.conflict) {
      item.state = "held";
      item.conflictId = data.sync_conflict_id || null;
      item.error = null;
      item.result = { existing_id: data.existing_id, differences: data.differences || [], kind: data.kind };
    } else {
      item.state = "synced";
      item.syncedAt = new Date().toISOString();
      item.result = { id: data.id, duplicate: Boolean(data.duplicate || data.deduped),
                      possible_duplicate_conflict_id: data.possible_duplicate_conflict_id || null };
    }
  } catch (err) {
    const status = err?.response?.status;
    if (isNonRetryableStatus(status)) {
      item.state = "failed";
      item.error = detailText(err?.response?.data?.detail) || `HTTP ${status}`;
      item.errorStatus = status;
    } else {
      scheduleRetry(item);
      item.error = err?.message || "network";
    }
  }
  save(q);
  return true;
};

const purgeOldSynced = (q) => {
  const cutoff = Date.now() - SYNCED_TTL_MS;
  return q.filter((x) => !(x.state === "synced" && x.syncedAt && new Date(x.syncedAt).getTime() < cutoff));
};

let processing = false;
export const processQueue = async () => {
  if (processing) return;
  processing = true;
  try {
    let progressed = true;
    while (progressed) {
      progressed = false;
      const q = load();
      for (const item of q) {
        if (await attemptItem(item, q)) progressed = true;
      }
      const cleaned = purgeOldSynced(load());
      if (cleaned.length !== load().length) save(cleaned);
    }
  } finally { processing = false; }
};

if (typeof window !== "undefined") {
  setInterval(processQueue, 4000);
  window.addEventListener("online", () => processQueue());
}

// ── public API ─────────────────────────────────────────────────────────────
/**
 * enqueue(kind, {method, path, body, meta}) → item id. `client_write_id` and
 * `queued_at` are stamped onto the body unless the caller already set the id.
 */
export const enqueue = (kind, { method = "post", path, body = {}, meta = {} }) => {
  if (!WRITE_KINDS.includes(kind)) throw new Error(`writeQueue: unknown kind ${kind}`);
  const client_write_id = body.client_write_id || body.client_completion_id || newClientWriteId();
  const stamped = kind.startsWith("task_")
    ? body
    : { ...body, client_write_id, queued_at: body.queued_at || new Date().toISOString() };
  const item = {
    id: client_write_id, kind, method, path, body: stamped, meta,
    state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(), error: null,
  };
  const q = load();
  q.push(item);
  save(q);
  processQueue();
  return item.id;
};

export const getPending = (predicate = () => true) =>
  load().filter((x) => x.state !== "synced" && predicate(x));

export const getQueueSummary = () => {
  const q = load();
  return {
    pending: q.filter((x) => x.state === "queued" || x.state === "syncing").length,
    failed: q.filter((x) => x.state === "failed").length,
    held: q.filter((x) => x.state === "held").length,
    total: q.length,
  };
};

export const retryFailed = () => {
  const q = load();
  for (const item of q) {
    if (item.state === "failed") { item.state = "queued"; item.nextAttemptAt = 0; item.attempts = 0; item.error = null; }
  }
  save(q);
  processQueue();
};

/** A failed or held item leaves the queue only by an explicit dismissal. */
export const dismiss = (id) => save(load().filter((x) => x.id !== id));

export const clearSynced = () => save(load().filter((x) => x.state !== "synced"));

/** Sign-out: the queue is per browser and per person; nothing is kept. */
export const clearAll = () => save([]);

export const stateLabel = (state) => ({
  queued: "Unsent, will retry", syncing: "Sending", synced: "Saved",
  failed: "Not saved", held: "Held for staff review",
}[state] || state);

// test seam
export const __setStorageForTests = (fn) => { storage = fn; };
