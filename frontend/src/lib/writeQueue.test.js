// WS-D4 (FD-2026-09-20-06): the device side of "never silently lost, never
// silently duplicated". One test per property the decision states.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import { api } from "./api";
import * as wq from "./writeQueue";

let store;
beforeEach(() => {
  store = {};
  wq.__setStorageForTests(() => ({
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; },
  }));
  wq.clearAll();
  api.post.mockReset(); api.patch.mockReset();
});

const flush = () => new Promise((r) => setTimeout(r, 0));
const httpError = (status, detail) => Object.assign(new Error(`HTTP ${status}`), { response: { status, data: { detail } } });

test("a queued write is never silently lost: unsent state shown, retried, surfaced on a permanent failure", async () => {
  api.post.mockRejectedValueOnce(new Error("network"));
  const id = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "water", status: "ok" }, meta: { horse_id: "h1", label: "Water" } });
  await flush();
  let item = wq.load().find((x) => x.id === id);
  expect(item.state).toBe("queued");                       // visible unsent state, retry scheduled
  expect(item.attempts).toBe(1);
  expect(item.nextAttemptAt).toBeGreaterThan(Date.now());
  expect(wq.getQueueSummary().pending).toBe(1);
  // the retry succeeds
  item.nextAttemptAt = 0; wq.__setStorageForTests(() => ({ getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; }, removeItem: () => {} }));
  store[wq.QUEUE_KEY] = JSON.stringify([item]);
  api.post.mockResolvedValueOnce({ status: 200, data: { ok: true, id: "hdcl_1" } });
  await wq.processQueue();
  item = wq.load().find((x) => x.id === id);
  expect(item.state).toBe("synced");
  expect(item.result.id).toBe("hdcl_1");
  // a permanent failure stays visible with its reason until dismissed
  api.post.mockRejectedValueOnce(httpError(403, "Insufficient role for daily checks."));
  const id2 = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "feed", status: "ok" }, meta: { horse_id: "h1" } });
  await flush();
  const failed = wq.load().find((x) => x.id === id2);
  expect(failed.state).toBe("failed");
  expect(failed.error).toBe("Insufficient role for daily checks.");
  expect(wq.getQueueSummary().failed).toBe(1);
  wq.dismiss(id2);
  expect(wq.load().find((x) => x.id === id2)).toBeUndefined();
});

test("a queued write is idempotent on the client key across retries", async () => {
  api.post.mockRejectedValueOnce(new Error("network"));
  const id = wq.enqueue("incident", { path: "/incidents", body: { type: "injury", title: "Cut" }, meta: {} });
  await flush();
  const firstBody = api.post.mock.calls[0][1];
  expect(firstBody.client_write_id).toBe(id);
  expect(typeof firstBody.queued_at).toBe("string");
  const item = wq.load().find((x) => x.id === id); item.nextAttemptAt = 0;
  store[wq.QUEUE_KEY] = JSON.stringify([item]);
  api.post.mockResolvedValueOnce({ status: 200, data: { id: "inc_1", duplicate: true } });
  await wq.processQueue();
  const secondBody = api.post.mock.calls[1][1];
  expect(secondBody.client_write_id).toBe(firstBody.client_write_id); // same key on the retry
  expect(secondBody.queued_at).toBe(firstBody.queued_at);
  expect(wq.load().find((x) => x.id === id).result.duplicate).toBe(true);
});

test("a held duplicate surfaces for review and is never a second record on the device either", async () => {
  api.post.mockResolvedValueOnce({ status: 202, data: { ok: false, conflict: true, code: "sync_conflict_review_required",
    sync_conflict_id: "sc_1", kind: "medication_log", existing_id: "ml_0", differences: ["notes"] } });
  const id = wq.enqueue("medication_log", { path: "/medication-logs", body: { medication_id: "m1", scheduled_time: "2026-09-22T07:00:00Z", status: "given" }, meta: { horse_id: "h1" } });
  await flush();
  const item = wq.load().find((x) => x.id === id);
  expect(item.state).toBe("held");
  expect(item.conflictId).toBe("sc_1");
  expect(item.result.differences).toEqual(["notes"]);
  expect(api.post).toHaveBeenCalledTimes(1);                // no retry of a held write
  await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(wq.getQueueSummary().held).toBe(1);
  expect(wq.stateLabel("held")).toMatch(/review/i);
});

test("task completions ride the same queue and keep their shape for Today", async () => {
  const taskSync = require("./taskSync");
  api.post.mockResolvedValueOnce({ status: 200, data: { task: {}, completion: {}, deduped: false } });
  const seen = [];
  const unsub = taskSync.subscribeSyncState((q) => seen.push(q.map((x) => [x.task_id, x.kind, x.state])));
  taskSync.enqueueComplete("t1", { notes: "done" });
  await flush();
  unsub();
  expect(seen.flat().some(([tid, kind]) => tid === "t1" && kind === "single")).toBe(true);
  expect(api.post.mock.calls[0][0]).toBe("/tasks/t1/complete");
  expect(api.post.mock.calls[0][1].client_completion_id).toBeTruthy();
  expect(api.post.mock.calls[0][1].queued_at).toBeUndefined();   // task bodies are unchanged
  wq.clearAll();
  expect(wq.load()).toEqual([]);
});
