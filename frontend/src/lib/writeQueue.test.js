// WS-D4 (FD-2026-09-20-06): the device side of "never silently lost, never
// silently duplicated". One test per property the decision states.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {TaskCompletionProtection} from "./taskCompletionProtection";
import {importDraftKey} from "./protectedDraftJournal";
import { api } from "./api";
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
beforeEach(() => {
  jest.spyOn(TaskCompletionProtection.prototype, "openKey").mockImplementation(async function(taskId) {
    return {key: await importDraftKey(Buffer.alloc(32, 9).toString("base64")),
      binding: {draft_id: "fixture-" + taskId, user_id: this.userId, barn_id: this.barnId, subject_id: taskId}};
  });
});
afterEach(() => jest.restoreAllMocks());
import * as wq from "./writeQueue";

let store;
const storageAdapter = () => ({
  get length() { return Object.keys(store).length; },
  key: (index) => Object.keys(store)[index] ?? null,
  getItem: (key) => store[key] ?? null,
  setItem: (key, value) => { store[key] = value; },
  removeItem: (key) => { delete store[key]; },
});
beforeEach(() => {
  store = {};
  wq.__setStorageForTests(storageAdapter);
  wq.setWriteQueueContext({ id: "author", barn_id: "barn" });
  wq.clearAll();
  api.post.mockReset(); api.patch.mockReset(); api.get = jest.fn();
});

const flush = () => new Promise((r) => setTimeout(r, 0));
// An event another tab writes later than anything this module has written:
// the module's own order counter only ever grows by small steps.
let otherTabOrder = 4e15;
const otherTabEvent = (id, change) => {
  otherTabOrder += 1e6;
  store[`${wq.__queueStorageKeyForTests()}other-tab-${otherTabOrder}`] = JSON.stringify({ type: "event", id, eventId: `other-tab-${otherTabOrder}`,
    order: otherTabOrder, change: { ...wq.load().find((x) => x.id === id), ...change } });
};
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
  wq.__setNextAttemptForTests(id, 0);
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
  wq.__setNextAttemptForTests(id, 0);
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
  await taskSync.enqueueComplete("t1", { notes: "done" });
  await flush();
  unsub();
  expect(seen.flat().some(([tid, kind]) => tid === "t1" && kind === "single")).toBe(true);
  expect(api.post.mock.calls[0][0]).toBe("/tasks/t1/complete");
  expect(api.post.mock.calls[0][1].client_completion_id).toBeTruthy();
  expect(api.post.mock.calls[0][1].queued_at).toBeUndefined();   // task bodies are unchanged
  wq.clearAll();
  expect(wq.load()).toEqual([]);
});


test("failed storage never acknowledges a queued submission or starts a request", () => {
  wq.__setStorageForTests(() => ({ getItem: () => "[]", setItem: () => { throw new Error("quota"); } }));
  expect(() => wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { notes: "keep me" } })).toThrow("quota");
  expect(api.post).not.toHaveBeenCalled();
});

test("an unknown author or facility cannot load or replay another queue", async () => {
  api.post.mockRejectedValueOnce(new Error("offline"));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "private" } });
  await flush();
  const oldKey = wq.__queueStorageKeyForTests();
  wq.setWriteQueueContext({ id: "someone_else", barn_id: "barn" });
  expect(wq.load()).toEqual([]);
  await wq.processQueue();
  wq.setWriteQueueContext({ id: "author", barn_id: "other_barn" });
  expect(wq.load()).toEqual([]);
  await wq.processQueue();
  wq.setWriteQueueContext(null);
  expect(() => wq.enqueue("incident", { path: "/incidents" })).toThrow();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(Object.entries(store).some(([key, raw]) => key.startsWith(oldKey) && JSON.parse(raw).id === id)).toBe(true);
});

test("unbound legacy queue is retained without importing or submitting", async () => {
  store[wq.QUEUE_KEY] = JSON.stringify([{ id: "old", path: "/incidents", body: { title: "unknown author" } }]);
  expect(wq.load()).toEqual([]);
  await wq.processQueue();
  expect(api.post).not.toHaveBeenCalled();
  expect(JSON.parse(store[wq.QUEUE_KEY])[0].id).toBe("old");
});


test("an in-flight result cannot erase a second queued item", async () => {
  let finishFirst;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve; }));
  api.post.mockRejectedValueOnce(new Error("offline"));
  const first = wq.enqueue("incident", { path: "/incidents", body: { title: "first" } });
  const second = wq.enqueue("incident", { path: "/incidents", body: { title: "second" } });
  finishFirst({ status: 200, data: { id: "first-record" } });
  await flush();
  expect(wq.load().map((item) => item.id)).toEqual([first, second]);
  expect(wq.load().find((item) => item.id === second).state).toBe("queued");
});

const secondTab = () => {
  let queue, transport;
  jest.isolateModules(() => { queue = require("./writeQueue"); transport = require("./api").api; });
  queue.__setStorageForTests(storageAdapter);
  queue.setWriteQueueContext({ id: "author", barn_id: "barn" });
  return { queue, transport };
};

test("two tabs interleaving enqueue writes retain both immutable commands", async () => {
  const other = secondTab();
  api.post.mockRejectedValue(new Error("offline"));
  other.transport.post.mockRejectedValue(new Error("offline"));
  let interleaved = false;
  const base = storageAdapter();
  wq.__setStorageForTests(() => ({ ...base,
    get length() { return base.length; },
    setItem: (key, raw) => {
      if (!interleaved && JSON.parse(raw).type === "command") {
        interleaved = true;
        other.queue.enqueue("incident", { path: "/incidents", body: { client_write_id: "second-command", title: "second" } });
      }
      base.setItem(key, raw);
    },
  }));
  wq.enqueue("incident", { path: "/incidents", body: { client_write_id: "first-command", title: "first" } });
  await flush();
  expect(new Set(wq.load().map((item) => item.id))).toEqual(new Set(["first-command", "second-command"]));
  expect(new Set(other.queue.load().map((item) => item.id))).toEqual(new Set(["first-command", "second-command"]));
});

test("a competing tab's late timeout cannot downgrade a confirmed receipt", async () => {
  const other = secondTab();
  let failFirst;
  api.post.mockImplementationOnce(() => new Promise((resolve, reject) => { failFirst = reject; }));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "same command" } });
  other.transport.post.mockResolvedValueOnce({ status: 200, data: { id: "one-record", duplicate: true } });
  await other.queue.processQueue();
  failFirst(new Error("late timeout"));
  await flush();
  expect(wq.load().find((item) => item.id === id)).toMatchObject({ state: "synced", result: { id: "one-record" } });
  expect(api.post.mock.calls[0][1].client_write_id).toBe(other.transport.post.mock.calls[0][1].client_write_id);
});

test("a concurrent same-id different-body enqueue is held with both copies", async () => {
  const other = secondTab();
  let finishOther;
  other.transport.post.mockImplementationOnce(() => new Promise((resolve) => { finishOther = resolve; }));
  api.post.mockRejectedValue(new Error("offline"));
  const base = storageAdapter();
  let interleaved = false;
  wq.__setStorageForTests(() => ({ ...base, get length() { return base.length; },
    setItem: (key, raw) => {
      if (!interleaved && JSON.parse(raw).type === "command") {
        interleaved = true;
        other.queue.enqueue("incident", { path: "/incidents", body: { client_write_id: "same-id", title: "second input" } });
      }
      base.setItem(key, raw);
    },
  }));
  wq.enqueue("incident", { path: "/incidents", body: { client_write_id: "same-id", title: "first input" } });
  finishOther({ status: 200, data: { id: "one-record" } });
  await flush();
  expect(wq.load()[0]).toMatchObject({ state: "held" });
  expect(wq.load()[0].commandCopies).toHaveLength(2);
  expect(api.post.mock.calls.every((call) => call[1].title !== "first input")).toBe(true);
});

test("dismissal in another tab cannot be resurrected by an in-flight result", async () => {
  const other = secondTab();
  let finish;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "discarded" } });
  other.queue.dismiss(id);
  finish({ status: 200, data: { id: "record" } });
  await flush();
  expect(wq.load()).toEqual([]);
  expect(Object.values(store).join(" ")).not.toContain("discarded");
});

test("requests carry author and barn fences and late results stay in original context", async () => {
  let finish;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "author's work" } });
  expect(api.post.mock.calls[0][2]).toMatchObject({ _expectedUser: "author", _expectedBarn: "barn" });
  wq.setWriteQueueContext({ id: "replacement", barn_id: "barn" });
  finish({ status: 200, data: { id: "record" } });
  await flush();
  expect(wq.load()).toEqual([]);
  wq.setWriteQueueContext({ id: "author", barn_id: "barn" });
  expect(wq.load().find((row) => row.id === id).state).toBe("synced");
});

test("a storage write without matching readback cannot acknowledge handoff", () => {
  const base = storageAdapter();
  wq.__setStorageForTests(() => ({ ...base, get length() { return base.length; }, setItem: () => {} }));
  expect(() => wq.enqueue("incident", { path: "/incidents", body: { title: "stay here" } })).toThrow(/not be preserved/);
  expect(api.post).not.toHaveBeenCalled();
});


test("queue requires a real facility scope and retains prior work while scope is unavailable", async () => {
  api.post.mockRejectedValue(new Error("offline"));
  const id = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "water", status: "ok" } });
  await flush();
  const persisted = { ...store };
  wq.setWriteQueueContext({ id: "author" });
  expect(wq.load()).toEqual([]);
  expect(() => wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: {} })).toThrow();
  expect(store).toEqual(persisted);
  wq.setWriteQueueContext({ id: "author", primary_barn_id: "barn" });
  expect(wq.load().map((item) => item.id)).toEqual([id]);
  wq.setWriteQueueContext({ id: "author", barn_id: "active", primary_barn_id: "barn" });
  expect(wq.load()).toEqual([]);
  expect(Object.keys(store).some((key) => key.includes(":primary:"))).toBe(false);
});

test("uncertain source-bound turnout is held until exact receipt discovery and never automatically replayed", async () => {
  api.post.mockRejectedValueOnce(new Error("Reply lost after possible commit"));
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "stable-turnout", turnout_source_version: "a".repeat(64), outcome: "done" }, meta: { task_id: "turnout" } });
  await flush(); expect(wq.load().find(item => item.id === id).state).toBe("held");
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(1);
  api.get = jest.fn().mockResolvedValue({ data: { state: "held", completion: { client_completion_id: "stable-turnout", voided: false } } });
  expect(await wq.reconcileTurnout(id)).toBe(false); expect(wq.load().find(item => item.id === id).state).toBe("held");
  api.get.mockResolvedValue({ data: { state: "recorded", completion: { id: "canonical", client_completion_id: "stable-turnout", voided: false } } });
  expect(await wq.reconcileTurnout(id)).toBe(true); expect(wq.load().find(item => item.id === id).state).toBe("synced");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("missing turnout receipt permits only an explicit retry with the original command identity", async () => {
  api.post.mockRejectedValueOnce(new Error("offline"));
  const body = { client_completion_id: "same-turnout", turnout_source_version: "a".repeat(64), completed_at: "2026-10-19T12:00:00Z", outcome: "done" };
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body, meta: { task_id: "turnout" } }); await flush();
  api.get = jest.fn().mockRejectedValue(httpError(404, "No matching outcome"));
  await wq.reconcileTurnout(id); expect(wq.load().find(item => item.id === id).state).toBe("failed");
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(1);
  api.post.mockResolvedValueOnce({ status: 200, data: { completion: { id: "one", client_completion_id: "same-turnout", voided: false }, task: { client_completion_id: "same-turnout", status: "completed" } } });
  wq.retryFailed(); await flush(); expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1]).toEqual(body);
});


test("a source-bound success response with a different or voided command stays held", async () => {
  api.post.mockResolvedValueOnce({ status: 200, data: { completion: { client_completion_id: "other", voided: false }, task: { client_completion_id: "other", status: "completed" } } });
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "exact-command", turnout_source_version: "a".repeat(64) }, meta: { task_id: "turnout" } }); await flush();
  expect(wq.load().find(row => row.id === id).state).toBe("held");
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(1);
});

test("a later uncertain turnout retry holds again despite an earlier explicit missing receipt", async () => {
  api.post.mockRejectedValue(new Error("unconfirmed"));
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "held-again", turnout_source_version: "a".repeat(64) }, meta: { task_id: "turnout" } }); await flush();
  api.get.mockRejectedValue(httpError(404, "missing")); await wq.reconcileTurnout(id);
  wq.retryFailed(); await flush();
  expect(wq.load().find(row => row.id === id).state).toBe("held");
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(2);
});

test("late missing-receipt reads cannot downgrade a known saved turnout outcome", async () => {
  api.post.mockRejectedValue(new Error("uncertain"));
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "receipt-wins", turnout_source_version: "a".repeat(64) }, meta: { task_id: "turnout" } }); await flush();
  let rejectRead; api.get.mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectRead = reject; }));
  const oldRead = wq.reconcileTurnout(id);
  api.get.mockResolvedValueOnce({ data: { state: "recorded", completion: { id: "saved", client_completion_id: id, voided: false } } });
  expect(await wq.reconcileTurnout(id)).toBe(true);
  rejectRead(httpError(404, "old missing")); await oldRead;
  expect(wq.load().find(row => row.id === id).state).toBe("synced");
  wq.retryFailed(); await flush(); expect(api.post).toHaveBeenCalledTimes(1);
});

test('unbound Today turnout metadata holds a lost reply and exact duplicate attribution reconciles without replay', async () => {
  const tasks = require('./taskSync'); api.post.mockRejectedValueOnce(new Error('lost reply'));
  const id = await tasks.enqueueComplete('turnout', { turnout: true, notes: 'original' }); await flush();
  expect(wq.load().find(row => row.id === id).state).toBe('held');
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(1);
  api.get.mockResolvedValue({ data: { state: 'duplicate_recorded', completion: { id: 'losing-submission', client_completion_id: id, voided: true, voided_reason: 'duplicate_concurrent_completion', turnout_duplicate_of: 'canonical' } } });
  expect(await wq.reconcileTurnout(id)).toBe(true);
  expect(wq.load().find(row => row.id === id).state).toBe('synced');
  expect(api.post).toHaveBeenCalledTimes(1);
});

test('a mixed Today bulk confirmation isolates turnout receipts while retaining the original non-turnout bulk command', async () => {
  const tasks = require('./taskSync'); api.post.mockRejectedValue(new Error('offline'));
  const firstId = await tasks.enqueueBulkComplete(['feed', 'turnout-out', 'turnout-in'].map(task_id => ({ task_id, outcome: 'done' })), { shared_note: 'Explicit bulk choice', turnout_task_ids: ['turnout-out', 'turnout-in'] }); await flush();
  const queue = wq.load(); expect(queue).toHaveLength(3);
  const bulk = queue.find(row => row.kind === 'task_bulk_complete');
  expect(firstId).toBe(bulk.id);
  expect(bulk.body.items.map(item => item.task_id)).toEqual(['feed']);
  expect(bulk.meta.turnout).toBeUndefined();
  expect(queue.filter(row => row.meta.turnout).map(row => row.meta.task_id)).toEqual(['turnout-out', 'turnout-in']);
  expect(queue.filter(row => row.meta.turnout).every(row => row.state === 'held')).toBe(true);
  expect(bulk.state).toBe('queued');
});

// FF-21-R005: each row says its own outcome; the queue never fills one in (C5).
test('a bulk row with no outcome, an unknown one, or no reason for a non-done outcome queues nothing at all', async () => {
  const tasks = require('./taskSync'); api.post.mockRejectedValue(new Error('offline'));
  for (const rows of [['feed', 'water'], [{ task_id: 'feed', outcome: 'done' }, { task_id: 'water' }],
    [{ task_id: 'feed', outcome: 'completed' }], [{ task_id: 'feed', outcome: 'done' }, { task_id: 'water', outcome: 'skipped', reason: '  ' }],
    [{ task_id: 'feed', outcome: 'issue' }], [{ task_id: '', outcome: 'done' }],
    // A reason never stands in for the outcome itself.
    [{ task_id: 'feed', outcome: 'completed', reason: 'Fed' }], [{ task_id: 'water', reason: 'Trough frozen' }],
    [{ task_id: 'feed', outcome: '__proto__', reason: 'Fed' }]]) {
    await expect(tasks.enqueueBulkComplete(rows, { shared_note: 'Recorded in bulk on Today' })).rejects.toThrow(tasks.BULK_UNCHOSEN);
  }
  await flush(); expect(wq.load()).toEqual([]); expect(api.post).not.toHaveBeenCalled();
});

test('each bulk row carries its own outcome and reason, a Done row exactly as before, and a turnout row keeps its own', async () => {
  const tasks = require('./taskSync'); api.post.mockRejectedValue(new Error('offline'));
  await tasks.enqueueBulkComplete([{ task_id: 'feed', outcome: 'done', reason: 'ignored for done' },
    { task_id: 'water', outcome: 'skipped', reason: ' Trough frozen ' }, { task_id: 'hay', outcome: 'issue', reason: 'Net torn' },
    { task_id: 'turnout-out', outcome: 'refused', reason: 'Would not leave the stall' }],
  { shared_note: 'Recorded in bulk on Today', turnout_task_ids: ['turnout-out'] }); await flush();
  const queue = wq.load();
  const bulk = queue.find(row => row.kind === 'task_bulk_complete');
  expect(bulk.body.shared_note).toBe('Recorded in bulk on Today');
  expect(bulk.body.items.map(({ task_id, outcome, payload_actual }) => ({ task_id, outcome, payload_actual }))).toEqual([
    { task_id: 'feed', outcome: 'done', payload_actual: undefined },
    { task_id: 'water', outcome: 'skipped', payload_actual: { reason: 'Trough frozen' } },
    { task_id: 'hay', outcome: 'issue', payload_actual: { reason: 'Net torn' } }]);
  expect(Object.keys(bulk.body.items[0]).sort()).toEqual(['client_completion_id', 'completed_at', 'outcome', 'task_id']);
  const turnout = queue.find(row => row.meta.turnout);
  expect(turnout.body).toMatchObject({ outcome: 'refused', payload_actual: { reason: 'Would not leave the stall' }, notes: 'Recorded in bulk on Today' });
});

// FF-39-R005/R007/R008: current authority decides; retry is per eligible item.
test("a refusal by current authority is never retried automatically or by a bulk retry", async () => {
  api.post.mockRejectedValueOnce(httpError(403, "You are not a member of that barn"));
  const id = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "water" }, meta: { horse_id: "h1" } });
  await flush();
  const item = wq.load().find((x) => x.id === id);
  expect(item).toMatchObject({ state: "failed", errorStatus: 403, authorityDenied: true, outcomeUnknown: false });
  expect(wq.isRetryEligible(item)).toBe(false);
  wq.retryFailed(); await flush();
  expect(wq.retryItem(id)).toBe(false); await flush();
  await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(wq.stateLabel(item.state)).toBe("Needs attention");
});

test("a refusal after a lost reply records that the earlier attempt may have been saved", async () => {
  api.post.mockRejectedValueOnce(new Error("network")).mockRejectedValueOnce(httpError(403, "Barn staff only"));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "Cut" } });
  await flush();
  wq.__setNextAttemptForTests(id, 0); await wq.processQueue();
  expect(wq.load().find((x) => x.id === id)).toMatchObject({ state: "failed", authorityDenied: true, outcomeUnknown: true });
});

test("rejected input is not retried in bulk; an ended session is retried only for that item", async () => {
  api.post.mockRejectedValueOnce(httpError(422, "Title is required")).mockRejectedValueOnce(httpError(401, "Not authenticated"));
  const rejected = wq.enqueue("incident", { path: "/incidents", body: { title: "" } }); await flush();
  const signedOut = wq.enqueue("incident", { path: "/incidents", body: { title: "Cut" } }); await flush();
  expect(wq.isRetryEligible(wq.load().find((x) => x.id === rejected))).toBe(false);
  expect(wq.isRetryEligible(wq.load().find((x) => x.id === signedOut))).toBe(true);
  api.post.mockResolvedValueOnce({ status: 200, data: { id: "inc_1" } });
  wq.retryFailed(); await flush(); await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(3);
  expect(api.post.mock.calls[2][1].client_write_id).toBe(signedOut);       // original identity
  expect(wq.load().find((x) => x.id === signedOut).state).toBe("synced");
  expect(wq.load().find((x) => x.id === rejected).state).toBe("failed");
});

test("retry now sends a waiting item immediately with its original identity", async () => {
  api.post.mockRejectedValueOnce(new Error("network"));
  const id = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body: { check_type: "feed" } }); await flush();
  expect(wq.load().find((x) => x.id === id).nextAttemptAt).toBeGreaterThan(Date.now());
  api.post.mockResolvedValueOnce({ status: 200, data: { id: "hdcl_2" } });
  expect(wq.retryItem(id)).toBe(true); await flush(); await wq.processQueue();
  expect(api.post.mock.calls[1][1].client_write_id).toBe(id);
  expect(wq.load().find((x) => x.id === id).state).toBe("synced");
});

test("a bulk completion with refused tasks stays itemized instead of reading saved", async () => {
  const tasks = require("./taskSync");
  api.post.mockResolvedValueOnce({ status: 200, data: { results: [
    { task_id: "feed", ok: true, deduped: false }, { task_id: "water", ok: false, error: "Task not found" },
  ], succeeded: 1, total: 2 } });
  const id = tasks.enqueueBulkComplete(["feed", "water", "hay"].map((task_id) => ({ task_id, outcome: "done" }))); await flush();
  const item = wq.load().find((x) => x.id === id);
  expect(item).toMatchObject({ state: "failed", partial: true, failedTaskIds: ["water", "hay"] });
  expect(item.error).toMatch(/^2 of 3 tasks were not saved: Task not found/);
  expect(wq.isRetryEligible(item)).toBe(false);
  expect(tasks.getPendingForTask("feed")).toEqual([]);
  expect(tasks.getPendingForTask("water")).toHaveLength(1);
  await wq.processQueue(); expect(api.post).toHaveBeenCalledTimes(1);
});

test("a refused retry on the turnout receipt lane is not retryable again", async () => {
  api.post.mockRejectedValueOnce(new Error("offline"));
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "refused-lane", turnout_source_version: "a".repeat(64) }, meta: { task_id: "turnout" } }); await flush();
  api.get.mockRejectedValue(httpError(404, "missing")); await wq.reconcileTurnout(id);
  expect(wq.isRetryEligible(wq.load().find((x) => x.id === id))).toBe(true);
  api.post.mockRejectedValueOnce(httpError(403, "Barn staff only"));
  expect(wq.retryItem(id)).toBe(true); await flush();
  const refused = wq.load().find((x) => x.id === id);
  expect(refused).toMatchObject({ state: "failed", authorityDenied: true });
  expect(wq.isRetryEligible(refused)).toBe(false);
  wq.retryFailed(); await flush(); await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("a refusal another tab recorded stops this tab's stale pass from resending", async () => {
  api.post.mockRejectedValueOnce(new Error("offline")).mockRejectedValueOnce(new Error("offline"));
  const slow = wq.enqueue("incident", { path: "/incidents", body: { title: "first" } }); await flush();
  const other = wq.enqueue("incident", { path: "/incidents", body: { title: "second" } }); await flush();
  expect(api.post).toHaveBeenCalledTimes(2);
  wq.__setNextAttemptForTests(slow, 0); wq.__setNextAttemptForTests(other, 0);
  let release; api.post.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
  const pass = wq.processQueue(); await flush();                 // snapshot holds both as queued
  expect(api.post).toHaveBeenCalledTimes(3);
  // Meanwhile another tab sends `other` and records the server's refusal.
  otherTabEvent(other, { state: "failed", errorStatus: 403, authorityDenied: true });
  release({ status: 200, data: { id: "inc_slow" } }); await pass;
  expect(api.post).toHaveBeenCalledTimes(3);
  expect(wq.load().find((x) => x.id === other).state).toBe("failed");
  expect(wq.load().find((x) => x.id === slow).state).toBe("synced");
});

test("Today's task shape names only the refused tasks of a partly refused bulk", async () => {
  const tasks = require("./taskSync");
  api.post.mockResolvedValueOnce({ status: 200, data: { results: [{ task_id: "feed", ok: true }, { task_id: "water", ok: false, error: "Task not found" }] } });
  const seen = []; const unsub = tasks.subscribeSyncState((q) => seen.push(q));
  tasks.enqueueBulkComplete(["feed", "water"].map((task_id) => ({ task_id, outcome: "done" }))); await flush(); unsub();
  const last = seen[seen.length - 1].find((x) => x.kind === "bulk");
  expect(last.state).toBe("failed"); expect(last.task_ids).toEqual(["water"]);
});

test("checking the saved outcome of a refused turnout item never reopens a retry", async () => {
  api.post.mockRejectedValueOnce(httpError(403, "Barn staff only"));
  const id = await wq.enqueue("task_complete", { path: "/tasks/turnout/complete", body: { client_completion_id: "refused-turnout", turnout_source_version: "a".repeat(64) }, meta: { task_id: "turnout" } }); await flush();
  expect(wq.load().find((x) => x.id === id)).toMatchObject({ state: "failed", authorityDenied: true });
  api.get.mockRejectedValue(httpError(404, "missing"));
  expect(await wq.reconcileTurnout(id)).toBe(false);
  expect(api.get).not.toHaveBeenCalled();
  expect(wq.isRetryEligible(wq.load().find((x) => x.id === id))).toBe(false);
});

test("a send in flight when another tab records a refusal cannot put the item back on the ladder", async () => {
  let fail; api.post.mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }));
  const id = wq.enqueue("incident", { path: "/incidents", body: { title: "in flight" } }); await flush();
  otherTabEvent(id, { state: "failed", errorStatus: 403, authorityDenied: true });
  fail(new Error("network")); await flush(); await flush();
  expect(wq.load().find((x) => x.id === id)).toMatchObject({ state: "failed", authorityDenied: true });
  wq.__setNextAttemptForTests(id, 0); await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a stale pass continues from the item's latest record, keeping another tab's backoff", async () => {
  api.post.mockRejectedValueOnce(new Error("offline")).mockRejectedValueOnce(new Error("offline"));
  const slow = wq.enqueue("incident", { path: "/incidents", body: { title: "first" } }); await flush();
  const other = wq.enqueue("incident", { path: "/incidents", body: { title: "second" } }); await flush();
  wq.__setNextAttemptForTests(slow, 0); wq.__setNextAttemptForTests(other, 0);
  let release; api.post.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
  const pass = wq.processQueue(); await flush();               // snapshot holds `other` as due now
  // Another tab sends `other`, loses the reply and backs it off.
  otherTabEvent(other, { state: "queued", attempts: 2, nextAttemptAt: Date.now() + 60_000, unconfirmedAttempt: true, error: "network" });
  release({ status: 200, data: { id: "inc_slow" } }); await pass;
  expect(api.post).toHaveBeenCalledTimes(3);                   // `other` was not sent early
  expect(wq.load().find((x) => x.id === other)).toMatchObject({ state: "queued", attempts: 2 });
});

// The daily check's held-save exit (#1700): a command this device's queue already finished with, synced then purged
// or dismissed, is named as such, and resending its id is refused with a code the drawer can tell apart.
test("a command the queue already finished with is retired, and sending it again is refused with its code",
  async () => {
  const body = { check_type: "water", status: "ok", client_write_id: "held-check-1" };
  api.post.mockResolvedValueOnce({ status: 200, data: { ok: true, id: "hdcl_held" } });
  const id = wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body, meta: { horse_id: "h1" } });
  expect(wq.retired(id)).toBe(false);   // still in the queue: Record check finds it there
  await flush();
  wq.dismiss(id);   // as the 60-second purge of a synced item retires it
  expect(wq.retired(id)).toBe(true);
  expect(wq.retired("never-queued")).toBe(false);
  let refused;
  try { wq.enqueue("daily_check", { path: "/horse-ledger/h1/daily-checks", body, meta: { horse_id: "h1" } }); }
  catch (error) { refused = error; }
  expect(refused?.code).toBe(wq.SUBMISSION_RETIRED);
  expect(refused?.message).toMatch(/already completed or dismissed/);
  expect(api.post).toHaveBeenCalledTimes(1);   // nothing sent again
});

test("unreadable queue storage answers not retired, rather than throwing into the drawer", () => {
  wq.__setStorageForTests(() => null);
  let answer;
  expect(() => { answer = wq.retired("held-check-2"); }).not.toThrow();
  expect(answer).toBe(false);
});
