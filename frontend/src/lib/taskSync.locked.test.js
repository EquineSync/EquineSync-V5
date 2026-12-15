// A stored task outcome is encrypted under a key only the server holds. After a
// reload, a sign-in or a return to the app this device must fetch that key again
// before it can send the outcome. These tests cover what the queue does when the
// key does not come back, and what an edited status record can change.
import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "./api";
import * as queue from "./writeQueue";
import {enqueueComplete, getPendingForTask} from "./taskSync";
import {UNSAVED_TASK} from "./taskCompletionProtection";
jest.mock("./api", () => ({api: {post: jest.fn()}}));
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;

const user = {id: "fixture-user", barn_id: "fixture-barn"};
const task = "fixture-task";
const id = "fixture-completion";
const ROUTE = "/tasks/fixture-task/complete";
const DAY = 86400000;
const options = {client_completion_id: id, notes: "fictional-kept-note",
  payload_actual: {observed: {minutes: 12, notes: "fictional-observation"}, limits_version: {"order-id": 3}}};
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const tick = async () => { await flush(); await queue.processQueue(); await flush(); };
const refusal = status => Object.assign(new Error("fixture key refusal"), {response: {status}});
const keyRequests = () => api.post.mock.calls.filter(([path]) => path === "/recovery-drafts/open").length;
// What a reload, a sign-in or a return to the app does: the keys and decrypted copies leave memory.
const reopen = () => { queue.setWriteQueueContext(null); queue.setWriteQueueContext(user); };
let keyFailure;
let offline;
let sent;

beforeEach(() => {
  localStorage.clear();
  queue.__setStorageForTests(() => localStorage);
  keyFailure = null;
  offline = true;
  sent = [];
  api.post.mockReset().mockImplementation(async (path, body, config) => {
    if (path === "/recovery-drafts/open") {
      if (keyFailure) throw keyFailure();
      const binding = {...body, user_id: config._expectedUser, barn_id: config._expectedBarn,
        subject_id: task, draft_id: "fixture-draft", record_id: null, schema_version: 1};
      return {data: {draft_id: binding.draft_id, binding, key_b64: Buffer.alloc(32, 47).toString("base64")}};
    }
    sent.push({path, body: JSON.parse(JSON.stringify(body))});
    // A pass that keeps resending is stopped by ending the session, so a queue
    // without these fixes fails its assertions here instead of never returning.
    if (sent.length > 12) queue.setWriteQueueContext(null);
    if (offline) throw new Error("offline");
    return {status: 200, data: {completion: {id: "fixture-receipt"}}};
  });
  queue.setWriteQueueContext(user);
});
afterEach(() => { queue.setWriteQueueContext(null); jest.restoreAllMocks(); });

// One outcome recorded with no connection, then the app reopened: stored, unsent and locked.
// `due` puts its next attempt at once; without it the item still waits out its first retry delay.
const storedAndLocked = async ({due = true} = {}) => {
  await enqueueComplete(task, options);
  await tick();
  expect(sent).toHaveLength(1);
  reopen();
  if (due) queue.__setNextAttemptForTests(id, 0);
  expect(queue.load()[0].body).toBeUndefined();
  return sent[0];
};

test("a stored outcome whose key the server refuses reads as not sent, is not asked for again, and goes once a retry gets the key", async () => {
  const original = await storedAndLocked({due: false});
  expect(queue.load()[0].nextAttemptAt).toBeGreaterThan(Date.now());
  keyFailure = () => refusal(404);
  const before = keyRequests();
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: 404, attempts: 1});
  expect(queue.getQueueSummary()).toMatchObject({pending: 0, failed: 1});
  expect(keyRequests()).toBe(before + 1);
  await tick();
  await tick();
  expect(keyRequests()).toBe(before + 1);
  expect(sent).toHaveLength(1);
  expect(queue.isRetryEligible(queue.load()[0])).toBe(true);
  keyFailure = null;
  offline = false;
  expect(queue.retryItem(id)).toBe(true);
  await tick();
  expect(sent).toEqual([original, original]);
  expect(queue.load()[0]).toMatchObject({id, state: "synced", attempts: 2});
  expect(queue.load()[0].keyRefused).toBeFalsy();
  expect(JSON.stringify(localStorage)).not.toMatch(/keyRefused|keyWait|keyStatus/);
});

test("a stored outcome whose key the server refuses can be dismissed, and then no longer blocks the task", async () => {
  await storedAndLocked();
  keyFailure = () => refusal(403);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: 403});
  // Current access refused it: as for a refused outcome, no retry, only a dismissal.
  expect(queue.isRetryEligible(queue.load()[0])).toBe(false);
  expect(queue.retryItem(id)).toBe(false);
  expect(getPendingForTask(task)).toHaveLength(1);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
  expect(getPendingForTask(task)).toEqual([]);
  await tick();
  expect(sent).toHaveLength(1);
});

test.each([[null], [503], [401], [429]])("a key request answered with %s leaves the outcome waiting with its reason, backs off and writes nothing", async status => {
  await storedAndLocked();
  keyFailure = () => (status ? refusal(status) : new Error("fixture no connection"));
  const stored = JSON.stringify(localStorage);
  const before = keyRequests();
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  expect(queue.load()[0].keyRefused).toBeFalsy();
  expect(keyRequests()).toBe(before + 1);
  await tick();
  expect(keyRequests()).toBe(before + 1);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0]);
  await tick();
  expect(keyRequests()).toBe(before + 2);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0] + queue.RETRY_DELAYS[1] - 1);
  await tick();
  expect(keyRequests()).toBe(before + 2);
  expect(JSON.stringify(localStorage)).toBe(stored);
  expect(sent).toHaveLength(1);
  keyFailure = null;
  offline = false;
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0] + queue.RETRY_DELAYS[1]);
  await tick();
  expect(sent).toHaveLength(2);
  expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  expect(queue.load()[0].keyWait).toBeFalsy();
});

test("Retry now asks for a waiting outcome's key at once", async () => {
  await storedAndLocked();
  keyFailure = () => new Error("fixture no connection");
  await tick();
  const before = keyRequests();
  await tick();
  expect(keyRequests()).toBe(before);
  keyFailure = null;
  offline = false;
  queue.retryFailed();
  await tick();
  expect(keyRequests()).toBe(before + 1);
  expect(queue.load()[0]).toMatchObject({id, state: "synced"});
});

test("when the connection returns, a waiting outcome's key is asked for at once", async () => {
  const original = await storedAndLocked();
  keyFailure = () => new Error("fixture no connection");
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  const before = keyRequests();
  keyFailure = null;
  offline = false;
  window.dispatchEvent(new Event("online"));
  await flush();
  await flush();
  expect(keyRequests()).toBe(before + 1);
  expect(sent).toEqual([original, original]);
  expect(queue.load()[0]).toMatchObject({id, state: "synced"});
});

test("the connection returning does not ask again for a key the server refused", async () => {
  await storedAndLocked();
  keyFailure = () => refusal(404);
  await tick();
  const before = keyRequests();
  window.dispatchEvent(new Event("online"));
  await flush();
  await flush();
  expect(keyRequests()).toBe(before);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true});
});

test("a stored copy the released key cannot read is shown as unreadable and can be dismissed", async () => {
  await storedAndLocked();
  const prefix = queue.__queueStorageKeyForTests();
  const key = Object.keys(localStorage).find(name => name.startsWith(prefix) && JSON.parse(localStorage.getItem(name)).type === "command");
  const record = JSON.parse(localStorage.getItem(key));
  // The storage medium returns a damaged ciphertext (one character differs).
  const cipher = record.item.protectedBody.ciphertext_b64;
  record.item.protectedBody.ciphertext_b64 = (cipher[0] === "A" ? "B" : "A") + cipher.slice(1);
  localStorage.setItem(key, JSON.stringify(record));
  const before = keyRequests();
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: null});
  await tick();
  expect(keyRequests()).toBe(before + 1);
  expect(sent).toHaveLength(1);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
});

test("confirming an aged outcome whose key cannot be fetched leaves it confirmable and dismissible, and sends it when the key arrives", async () => {
  const original = await storedAndLocked();
  const aged = Date.parse(queue.load()[0].enqueuedAt) + 14 * DAY + 1;
  const clock = jest.spyOn(Date, "now").mockReturnValue(aged);
  keyFailure = () => new Error("fixture no connection");
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, keyWait: true});
  const before = keyRequests();
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  // The confirmation asked for the key at once, and without it the item is still the person's to confirm or dismiss.
  expect(keyRequests()).toBe(before + 1);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, keyWait: true});
  expect(sent).toHaveLength(1);
  keyFailure = null;
  offline = false;
  clock.mockReturnValue(aged + queue.RETRY_DELAYS[0]);
  await tick();
  expect(sent).toEqual([original, original]);
  // The receipt is stamped with the real time, 14 days before this test's clock, so the same pass clears it.
  expect(queue.getPending()).toEqual([]);
});

test("recording the same outcome again once the key is back reopens the stored copy, and it is sent", async () => {
  const original = await storedAndLocked();
  keyFailure = () => refusal(409);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: 409});
  keyFailure = null;
  offline = false;
  await expect(enqueueComplete(task, {...options, completed_at: original.body.completed_at})).resolves.toBe(id);
  expect(queue.load()[0].keyRefused).toBeFalsy();
  await tick();
  expect(sent).toEqual([original, original]);
  expect(queue.load()[0]).toMatchObject({id, state: "synced"});
});

test("a held turnout outcome that cannot be opened says why and can be dismissed once the server refuses its key", async () => {
  await enqueueComplete(task, {...options, turnout: true});
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "held"});
  reopen();
  keyFailure = () => new Error("fixture no connection");
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "held", keyWait: true});
  expect(queue.load()[0].body).toBeUndefined();
  keyFailure = () => refusal(404);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0]);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "held", keyRefused: true, keyStatus: 404});
  expect(queue.isRetryEligible(queue.load()[0])).toBe(true);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
  expect(sent).toHaveLength(1);
});

test("an outcome queued by the build before this one waits with its reason, then reads as not sent once its key is refused", async () => {
  const prefix = queue.__queueStorageKeyForTests();
  const item = {id, kind: "task_complete", method: "post", path: ROUTE,
    body: {client_completion_id: id, notes: "previously retained"}, meta: {task_id: task},
    attempts: 0, state: "queued", nextAttemptAt: 0, enqueuedAt: new Date().toISOString()};
  localStorage.setItem(prefix + "legacy", JSON.stringify({id, type: "command", item, order: 1, eventId: "legacy"}));
  keyFailure = () => refusal(503);
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true, keyStatus: 503});
  keyFailure = () => refusal(404);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0]);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: 404});
  expect(sent).toHaveLength(0);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
});

test("a save that joins a key request already in flight is told 'not saved', not the transport error", async () => {
  let fail;
  keyFailure = () => new Promise((_, reject) => { fail = () => reject(new Error("fixture transport failure")); });
  api.post.mockImplementation(async path => {
    if (path !== "/recovery-drafts/open") throw new Error("Unexpected test route");
    return keyFailure();
  });
  const prepared = queue.prepareTaskCompletions([{id: task}]);
  await flush();
  const saved = enqueueComplete(task, options);
  await flush();
  expect(keyRequests()).toBe(1);
  fail();
  await expect(saved).rejects.toThrow(UNSAVED_TASK);
  await prepared;
  expect(queue.load()).toEqual([]);
});

// The app never writes a status record like this one. The test edits storage by hand,
// because the point is what someone who can edit this device's storage can change.
test("an edited status record cannot make an old outcome look recent, redirect it or replace what is sent", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = sent[0];
  const stored = queue.load()[0];
  const enqueued = Date.parse(stored.enqueuedAt);
  const prefix = queue.__queueStorageKeyForTests();
  // An order far ahead of any clock makes this the item's latest status record, whichever tests ran before.
  localStorage.setItem(prefix + "zz-edited", JSON.stringify({type: "event", id, eventId: "zz-edited", order: 8e15,
    change: {id: "another-command", kind: "task_skip", state: "queued", attempts: 1, nextAttemptAt: 0,
      enqueuedAt: new Date(enqueued + 14 * DAY).toISOString(), method: "post", path: "/tasks/another-task/complete",
      meta: {task_id: "another-task"}, body: {client_completion_id: id, notes: "replaced"}}}));
  jest.spyOn(Date, "now").mockReturnValue(enqueued + 14 * DAY + 1);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, kind: "task_complete", enqueuedAt: stored.enqueuedAt, state: "failed", tooOld: true});
  expect(sent).toEqual([original]);
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(sent).toEqual([original, original]);
  expect(original).toMatchObject({path: ROUTE, body: {client_completion_id: id, notes: options.notes}});
});

test.each([
  ["the outcome", {payload_actual: {amount: "1 g", mood: "calm"}}],
  ["an observation", {payload_actual: {observed: {minutes: 12, weather: "wet"}}}],
  ["a horse result", {payload_actual: {horse_results: [{horse_id: "fixture-horse", moved: true, gear_outcome: "ok", stall: "4"}]}}],
])("a field in %s that this build does not know is refused, and nothing is stored or sent", async (_where, extra) => {
  offline = false;
  await expect(enqueueComplete(task, {...options, ...extra})).rejects.toThrow(UNSAVED_TASK);
  await tick();
  expect(queue.load()).toEqual([]);
  expect(sent).toEqual([]);
  expect(Object.keys(localStorage)).toEqual([]);
});
