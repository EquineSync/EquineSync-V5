// #1587 PR 5b (IDENTITY_FEATURES=terms_hold), the lead's addition (15 Dec): someone may be held while their device still
// has saved work waiting to send. The hold's answer leaves that work queued, never failed or dropped, and it sends
// after they agree. The real write queue; only the network is mocked.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import { webcrypto } from "crypto";
import { TextEncoder, TextDecoder } from "util";
import { TaskCompletionProtection } from "./taskCompletionProtection";
import { importDraftKey } from "./protectedDraftJournal";
import { api } from "./api";
import { TERMS_HOLD_REFUSAL, TERMS_HOLD_WAITING } from "./termsHold";
import * as wq from "./writeQueue";

Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;

let store;
const storageAdapter = () => ({
  get length() { return Object.keys(store).length; },
  key: (index) => Object.keys(store)[index] ?? null,
  getItem: (key) => store[key] ?? null,
  setItem: (key, value) => { store[key] = value; },
  removeItem: (key) => { delete store[key]; },
});
beforeEach(() => {
  jest.spyOn(TaskCompletionProtection.prototype, "openKey").mockImplementation(async function (taskId) {
    return { key: await importDraftKey(Buffer.alloc(32, 9).toString("base64")),
      binding: { draft_id: "fixture-" + taskId, user_id: this.userId, barn_id: this.barnId, subject_id: taskId } };
  });
  store = {};
  wq.__setStorageForTests(storageAdapter);
  wq.setWriteQueueContext({ id: "author", barn_id: "barn" });
  wq.clearAll();
  api.post.mockReset(); api.patch.mockReset(); api.get = jest.fn();
});
afterEach(() => jest.restoreAllMocks());

const flush = () => new Promise((r) => setTimeout(r, 0));
const httpError = (status, detail) => Object.assign(new Error(`HTTP ${status}`), { response: { status, data: { detail } } });
const held = () => httpError(403, TERMS_HOLD_REFUSAL);
const CHECK = { path: "/horse-ledger/h1/daily-checks", body: { check_type: "water", status: "ok" }, meta: { horse_id: "h1" } };
const item = (id) => wq.load().find((x) => x.id === id);

test("work the hold refuses stays queued with the hold's reason, and sends once the person agrees", async () => {
  api.post.mockRejectedValueOnce(held());
  const id = await wq.enqueue("daily_check", CHECK);
  await flush();
  const waiting = item(id);
  expect(waiting.state).toBe("queued");                    // never failed or dropped
  expect(waiting.termsHold).toBe(true);
  expect(waiting.error).toBe(TERMS_HOLD_WAITING);
  expect(waiting.errorStatus ?? null).toBeNull();
  expect(waiting.authorityDenied).toBeFalsy();
  expect(waiting.unconfirmedAttempt).toBeFalsy();         // the hold answers before the route runs: nothing was saved
  expect(waiting.nextAttemptAt).toBeGreaterThan(Date.now());
  expect(wq.getQueueSummary()).toMatchObject({ pending: 1, failed: 0 });
  expect(wq.isRetryEligible(waiting)).toBe(true);

  api.post.mockResolvedValueOnce({ status: 200, data: { ok: true, id: "hdcl_1" } });
  wq.resumeAfterTermsHold();                               // the person agreed: due now, not on the ladder
  await flush(); await flush();
  expect(item(id).state).toBe("synced");
  expect(item(id).result.id).toBe("hdcl_1");
  expect(api.post).toHaveBeenCalledTimes(2);
  const [first, second] = api.post.mock.calls;
  expect(second[0]).toBe(first[0]);
  expect(second[1].client_write_id).toBe(first[1].client_write_id);   // the same write, once
});

test("a task completion, stored encrypted, keeps the hold's reason too, and sends after agreeing", async () => {
  const taskSync = require("./taskSync");
  api.post.mockRejectedValueOnce(held());
  const id = await taskSync.enqueueComplete("t1", { notes: "done" });
  await flush(); await flush();
  const stored = wq.load().find((x) => x.id === id);
  expect(stored.state).toBe("queued");
  expect(stored.error).toBe(TERMS_HOLD_WAITING);          // not "Waiting for a connection."
  api.post.mockResolvedValueOnce({ status: 200, data: { task: { status: "completed" }, completion: { id: "c1" }, deduped: false } });
  wq.resumeAfterTermsHold();
  await flush(); await flush(); await flush();
  expect(wq.load().find((x) => x.id === id).state).toBe("synced");
  expect(api.post.mock.calls.map(([path]) => path)).toEqual(["/tasks/t1/complete", "/tasks/t1/complete"]);
});

test("another 403 is still a refusal, and the hold's words only count on a 403", async () => {
  api.post.mockRejectedValueOnce(httpError(403, "Insufficient role for daily checks."));
  const refused = await wq.enqueue("daily_check", CHECK);
  await flush();
  expect(item(refused)).toMatchObject({ state: "failed", authorityDenied: true });
  api.post.mockRejectedValueOnce(httpError(409, TERMS_HOLD_REFUSAL));
  const other = await wq.enqueue("daily_check", { ...CHECK, body: { check_type: "feed", status: "ok" } });
  await flush();
  expect(item(other).state).toBe("failed");
  expect(item(other).termsHold).toBeFalsy();
});

test("a later attempt that fails for another reason says so, not the hold", async () => {
  api.post.mockRejectedValueOnce(held());
  const id = await wq.enqueue("daily_check", CHECK);
  await flush();
  wq.__setNextAttemptForTests(id, 0);
  api.post.mockRejectedValueOnce(new Error("network"));
  await wq.processQueue();
  // Stored encrypted (FF-39-R003): an error with no status keeps the queue's own words, not the exception's.
  expect(item(id)).toMatchObject({ state: "queued", error: "Waiting for a connection." });
  expect(item(id).termsHold).toBeFalsy();
});

test("agreeing makes only the work the hold refused due now", async () => {
  api.post.mockRejectedValueOnce(new Error("network"));
  const offline = await wq.enqueue("daily_check", CHECK);
  await flush();
  const due = item(offline).nextAttemptAt;
  wq.resumeAfterTermsHold();
  await flush();
  expect(item(offline).nextAttemptAt).toBe(due);
  expect(api.post).toHaveBeenCalledTimes(1);
});

// What an installed app or an open tab older than this change stored for the same answer: a refusal, kept until
// dismissed. The current code knows it by the hold's exact words on a 403 (review H2). Shown on an incident that older
// app queued readable (one this version queues is stored encrypted, FF-39-R003): the statuses that app recorded before
// this version seals it in place keep counting, while its status for an entry this version sealed would not.
const queuedByAnOlderBundle = (id) => {
  store[`${wq.__queueStorageKeyForTests()}${id}`] = JSON.stringify({ type: "command", id, eventId: id, order: 1, item: {
    id, kind: "incident", method: "post", path: "/incidents", body: { type: "injury", title: "Cut", client_write_id: id },
    meta: { horse_id: "h1" }, state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(),
    error: null } });
  return id;
};
let olderOrder = 4e15;
const storedByAnOlderBundle = (id, change) => {
  olderOrder += 1e6;
  store[`${wq.__queueStorageKeyForTests()}older-bundle-${olderOrder}`] = JSON.stringify({ type: "event", id,
    eventId: `older-bundle-${olderOrder}`, order: olderOrder, change: { ...item(id), ...change } });
};

test("work an older app stored as refused by the hold can be retried, and goes when the person agrees", async () => {
  const id = queuedByAnOlderBundle("older-incident-1");
  storedByAnOlderBundle(id, { state: "failed", error: TERMS_HOLD_REFUSAL, errorStatus: 403, authorityDenied: true });
  expect(item(id).state).toBe("failed");
  expect(wq.isRetryEligible(item(id))).toBe(true);
  api.post.mockResolvedValueOnce({ status: 200, data: { ok: true, id: "hdcl_2" } });
  wq.resumeAfterTermsHold();
  await flush(); await flush(); await flush();
  expect(item(id)).toMatchObject({ state: "synced" });
  expect(item(id).result.id).toBe("hdcl_2");
});

test("a real refusal an older app stored stays a refusal", async () => {
  const id = queuedByAnOlderBundle("older-incident-2");
  storedByAnOlderBundle(id, { state: "failed", error: "Insufficient role for incident reports.", errorStatus: 403, authorityDenied: true });
  expect(wq.isRetryEligible(item(id))).toBe(false);
  wq.resumeAfterTermsHold();
  await flush(); await flush();
  expect(item(id).state).toBe("failed");
  expect(api.post).not.toHaveBeenCalled();
});
