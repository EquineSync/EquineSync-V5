// A stored task outcome is encrypted under a key only the server holds. After a
// reload, a sign-in or a return to the app this device must fetch that key again
// before it can send the outcome. These tests cover what the queue does when the
// key does not come back, and what an edited status record can change.
import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "./api";
import * as queue from "./writeQueue";
import {enqueueComplete, getPendingForTask} from "./taskSync";
import {UNSAVED_TASK, __setKeyRequestLimitForTests} from "./taskCompletionProtection";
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
// A pass that gets the key back goes on to decrypt the stored copy. That is real crypto work, done
// off the main thread, and on a busy machine it is not finished within a fixed number of turns. So
// what such a pass leads to is waited for, turn by turn, and is not expected at once.
const eventually = async check => {
  for (let turn = 0; ; turn++) {
    try { return check(); } catch (error) { if (turn >= 2000) throw error; }
    await flush();
  }
};
const refusal = status => Object.assign(new Error("fixture key refusal"), {response: {status}});
const keyRequests = () => api.post.mock.calls.filter(([path]) => path === "/recovery-drafts/open").length;
// What a reload, a sign-in or a return to the app does: the keys and decrypted copies leave memory.
const reopen = () => { queue.setWriteQueueContext(null); queue.setWriteQueueContext(user); };
let keyFailure;
let offline;
let sent;
let stalled;        // tasks whose key request is never answered: the connection is up but passes nothing
let wrongBinding;   // what a key answer says differently from what was asked

beforeEach(() => {
  localStorage.clear();
  queue.__setStorageForTests(() => localStorage);
  keyFailure = null;
  offline = true;
  sent = [];
  stalled = new Set();
  wrongBinding = {};
  api.post.mockReset().mockImplementation(async (path, body, config) => {
    if (path === "/recovery-drafts/open") {
      if (stalled.has(body.subject_id)) return new Promise(() => {});
      if (keyFailure) throw keyFailure();
      const binding = {...body, user_id: config._expectedUser, barn_id: config._expectedBarn,
        draft_id: body.draft_id || "fixture-draft", record_id: null, schema_version: 1, ...wrongBinding};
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
afterEach(() => { queue.setWriteQueueContext(null); jest.restoreAllMocks(); jest.useRealTimers(); __setKeyRequestLimitForTests(); });
const storedCommandKey = () => Object.keys(localStorage).find(name => name.startsWith(queue.__queueStorageKeyForTests())
  && JSON.parse(localStorage.getItem(name)).type === "command");
const CYCLE = queue.RETRY_DELAYS.reduce((sum, delay) => sum + delay, 0);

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
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.load()[0]).toMatchObject({id, state: "synced", attempts: 2});
  });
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
  await eventually(() => {
    expect(sent).toHaveLength(2);
    expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  });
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
  await eventually(() => expect(queue.load()[0]).toMatchObject({id, state: "synced"}));
  expect(keyRequests()).toBe(before + 1);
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
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  });
  expect(keyRequests()).toBe(before + 1);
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

test("a key the server refused is not asked for again when the longest retry delay has passed", async () => {
  await storedAndLocked();
  keyFailure = () => refusal(404);
  await tick();
  const before = keyRequests();
  jest.spyOn(Date, "now").mockReturnValue(Date.now() + queue.RETRY_DELAYS[queue.RETRY_DELAYS.length - 1] + 1);
  await tick();
  await tick();
  expect(keyRequests()).toBe(before);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: 404});
  expect(sent).toHaveLength(1);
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
  await eventually(() => expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: null}));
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
  // The receipt is stamped with the real time, 14 days before this test's clock, so the same pass clears it.
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.getPending()).toEqual([]);
  });
});

test("a confirmation covers one attempt: an aged outcome that fails again waits for the person again", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = sent[0];
  const aged = Date.parse(queue.load()[0].enqueuedAt) + 14 * DAY + 1;
  const clock = jest.spyOn(Date, "now").mockReturnValue(aged);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, attempts: 1});
  expect(sent).toHaveLength(1);
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  // The confirmed attempt went and got no answer. Its retry is due, but nobody has approved it.
  expect(sent).toEqual([original, original]);
  clock.mockReturnValue(aged + queue.RETRY_DELAYS[queue.RETRY_DELAYS.length - 1] + 1);
  await tick();
  await tick();
  expect(sent).toHaveLength(2);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, attempts: 2});
  offline = false;
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(sent).toEqual([original, original, original]);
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
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  });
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

test("a held turnout outcome whose key arrives after a reload is shown again as readable, with nothing sent", async () => {
  await enqueueComplete(task, {...options, turnout: true});
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "held"});
  reopen();
  // What a screen holds: the latest list the queue gave it.
  let shown;
  const stop = queue.subscribe(items => { shown = items; });
  expect(shown[0]).toMatchObject({id, state: "held"});
  expect(shown[0].body).toBeUndefined();
  await tick();
  await eventually(() => expect(shown[0]).toMatchObject({id, state: "held", body: {client_completion_id: id}, meta: {turnout: true}}));
  stop();
  expect(shown[0].keyWait || shown[0].keyRefused).toBeFalsy();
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

// The app never writes a status record like these. The tests edit storage by hand, because the
// point is what someone who can edit this device's storage can change. The edited record is
// placed just after the item's latest status record, so it is the one the queue reads.
const editStatus = change => {
  const prefix = queue.__queueStorageKeyForTests();
  const latest = Math.max(...Object.keys(localStorage).filter(key => key.startsWith(prefix))
    .map(key => JSON.parse(localStorage.getItem(key)).order || 0));
  localStorage.setItem(prefix + "zz-edited", JSON.stringify({type: "event", id, eventId: "zz-edited", order: latest + 0.5, change}));
};

test("an edited status record cannot make an old outcome look recent or pass as another command", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = sent[0];
  const stored = queue.load()[0];
  const enqueued = Date.parse(stored.enqueuedAt);
  editStatus({id: "another-command", kind: "task_skip", state: "queued", attempts: 1, nextAttemptAt: 0,
    enqueuedAt: new Date(enqueued + 14 * DAY).toISOString()});
  jest.spyOn(Date, "now").mockReturnValue(enqueued + 14 * DAY + 1);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, kind: "task_complete", enqueuedAt: stored.enqueuedAt, state: "failed", tooOld: true});
  expect(sent).toEqual([original]);
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(sent).toEqual([original, original]);
  expect(original).toMatchObject({path: ROUTE, body: {client_completion_id: id, notes: options.notes}});
});

test("an edited status record cannot redirect an outcome, change how it is sent or replace its content", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = sent[0];
  const stored = queue.load()[0];
  // It asks for the next attempt at once, which a status record may do. It also names another route, method,
  // task and content, and says the outcome is not an encrypted one.
  editStatus({state: "queued", attempts: 1, nextAttemptAt: 0, method: "put", path: "/tasks/another-task/complete",
    meta: {task_id: "another-task", turnout: true}, body: {client_completion_id: id, notes: "replaced"}, protectedBody: null});
  const read = queue.load()[0];
  expect(read).toMatchObject({id, state: "queued", nextAttemptAt: 0, method: "post", path: ROUTE});
  expect(read.meta).toEqual({task_id: task});
  expect(read.body).toEqual(stored.body);
  expect(read.protectedBody).toEqual(stored.protectedBody);
  expect(read.protectedBody.ciphertext_b64).toEqual(expect.any(String));
  expect(getPendingForTask(task)).toHaveLength(1);
  offline = false;
  await tick();
  expect(sent).toEqual([original, original]);
  expect(original).toMatchObject({path: ROUTE, body: {client_completion_id: id, notes: options.notes}});
  expect(queue.load()[0]).toMatchObject({id, state: "synced"});
});

test("an edited command record that carries its own route and content is still read from its ciphertext", async () => {
  const original = await storedAndLocked();
  const key = storedCommandKey();
  const record = JSON.parse(localStorage.getItem(key));
  Object.assign(record.item, {method: "post", path: "/tasks/another-task/complete", body: {client_completion_id: id, notes: "replaced"}});
  localStorage.setItem(key, JSON.stringify(record));
  keyFailure = () => new Error("fixture no connection");
  offline = false;
  await tick();
  // Without the key nothing goes, and the row is a locked one: the plain fields in the record count for nothing.
  expect(sent).toEqual([original]);
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  expect(queue.load()[0].body).toBeUndefined();
  expect(queue.load()[0].path).toBeUndefined();
  keyFailure = null;
  queue.retryFailed();
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  });
});

test("an edited status record cannot confirm an aged outcome", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = sent[0];
  const stored = queue.load()[0];
  jest.spyOn(Date, "now").mockReturnValue(Date.parse(stored.enqueuedAt) + 14 * DAY + 1);
  editStatus({state: "queued", attempts: stored.attempts, nextAttemptAt: 0, confirmedAttempt: stored.attempts + 1});
  offline = false;
  await tick();
  expect(sent).toEqual([original]);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true});
  // The person's own confirmation is what sends it, and it leaves nothing in storage that says so.
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(sent).toEqual([original, original]);
});

test("a confirmation is kept in memory only: after a reload the aged outcome waits for the person again", async () => {
  await enqueueComplete(task, options);
  await tick();
  jest.spyOn(Date, "now").mockReturnValue(Date.parse(queue.load()[0].enqueuedAt) + 14 * DAY + 1);
  keyFailure = () => new Error("fixture no connection");
  reopen();
  await tick();
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(JSON.stringify(localStorage)).not.toMatch(/(?<!un)confirmedAttempt/);   // "unconfirmedAttempt" is another field
  reopen();
  keyFailure = null;
  offline = false;
  await tick();
  await eventually(() => expect(queue.load()[0].body).toBeDefined());
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true});
  expect(sent).toHaveLength(1);
});

test("an aged outcome whose key the server refused cannot be confirmed, and its key is not asked for again", async () => {
  await storedAndLocked();
  jest.spyOn(Date, "now").mockReturnValue(Date.parse(queue.load()[0].enqueuedAt) + 14 * DAY + 1);
  keyFailure = () => refusal(403);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, keyRefused: true, keyStatus: 403});
  const before = keyRequests();
  expect(queue.confirmAgedCompletion(id)).toBe(false);
  await tick();
  expect(keyRequests()).toBe(before);
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true, keyRefused: true, keyStatus: 403});
  expect(sent).toHaveLength(1);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
  expect(getPendingForTask(task)).toEqual([]);
});

// No build stores a command like this one. It stands for an outcome kept by an earlier build
// that this build's own check of the record turns down, before any key is asked for.
test("an outcome queued by an earlier build that fails this build's check reads as unreadable and can be dismissed", async () => {
  const item = {id, kind: "task_complete", method: "post", path: "/tasks/fixture-task/skip",
    body: {client_completion_id: id, notes: "previously retained"}, meta: {task_id: task},
    attempts: 0, state: "queued", nextAttemptAt: 0, enqueuedAt: new Date().toISOString()};
  localStorage.setItem(queue.__queueStorageKeyForTests() + "legacy", JSON.stringify({id, type: "command", item, order: 1, eventId: "legacy"}));
  offline = false;
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", keyRefused: true, keyStatus: null});
  expect(keyRequests()).toBe(0);
  expect(sent).toEqual([]);
  expect(getPendingForTask(task)).toHaveLength(1);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
  expect(getPendingForTask(task)).toEqual([]);
});

test("an outcome that has waited more than a full retry cycle for its key can be dismissed, and then no longer blocks the task", async () => {
  await storedAndLocked();
  keyFailure = () => refusal(503);
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true, keyStatus: 503});
  expect(queue.load()[0].keyOverdue).toBeFalsy();
  clock.mockReturnValue(start + CYCLE);
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  expect(queue.load()[0].keyOverdue).toBeFalsy();
  clock.mockReturnValue(start + CYCLE + 1);
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true, keyOverdue: true});
  // A retry asked for by the person does not start the wait again.
  queue.retryFailed();
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true, keyOverdue: true});
  expect(JSON.stringify(localStorage)).not.toMatch(/keyOverdue/);
  expect(getPendingForTask(task)).toHaveLength(1);
  queue.dismiss(id);
  expect(queue.load()).toEqual([]);
  expect(getPendingForTask(task)).toEqual([]);
  await tick();
  expect(sent).toHaveLength(1);
});

test("a key request that is never answered is given up after ten seconds, with the usual 'not saved'", async () => {
  jest.useFakeTimers();
  const turns = async () => { for (let turn = 0; turn < 50; turn++) await Promise.resolve(); };
  stalled.add(task);
  let answer;
  enqueueComplete(task, options).catch(error => { answer = error.message; });
  await turns();
  jest.advanceTimersByTime(9999);
  await turns();
  expect(answer).toBeUndefined();
  jest.advanceTimersByTime(1);
  await turns();
  expect(answer).toBe(UNSAVED_TASK);
  expect(queue.load()).toEqual([]);
});

test("an answer that arrives after its request was given up is dropped, and the key in it is not kept", async () => {
  __setKeyRequestLimitForTests(25);
  let arrive;
  const late = {data: {draft_id: "fixture-draft", key_b64: Buffer.alloc(32, 47).toString("base64")}};
  api.post.mockImplementation((path, body, config) => new Promise(resolve => {
    arrive = () => resolve({...late, data: Object.assign(late.data, {binding: {...body, user_id: config._expectedUser,
      barn_id: config._expectedBarn, draft_id: "fixture-draft", record_id: null, schema_version: 1}})});
  }));
  await expect(enqueueComplete(task, options)).rejects.toThrow(UNSAVED_TASK);
  // The request itself was told to stop, so the browser drops the connection.
  expect(api.post.mock.calls[0][2].signal.aborted).toBe(true);
  arrive();
  await flush();
  expect(late.data.key_b64).toBeUndefined();
  expect(queue.load()).toEqual([]);
  expect(Object.keys(localStorage)).toEqual([]);
});

test("after a key request that is never answered, a later save for a task whose key is in memory still stores", async () => {
  __setKeyRequestLimitForTests(25);
  const ready = "fixture-ready-task";
  await queue.prepareTaskCompletions([{id: ready}]);
  stalled.add(task);
  const first = enqueueComplete(task, options);
  const second = enqueueComplete(ready, {client_completion_id: "fixture-ready-completion", notes: "fictional-second-note"});
  await expect(first).rejects.toThrow(UNSAVED_TASK);
  await expect(second).resolves.toBe("fixture-ready-completion");
  expect(queue.load().map(item => item.id)).toEqual(["fixture-ready-completion"]);
  // The stalled request left nothing behind: the next save asks afresh and stores.
  stalled.clear();
  await expect(enqueueComplete(task, options)).resolves.toBe(id);
  expect(queue.load().map(item => item.id).sort()).toEqual([id, "fixture-ready-completion"].sort());
});

test("a key request that is never answered for a stored outcome does not hold the other writes in the queue", async () => {
  __setKeyRequestLimitForTests(25);
  await storedAndLocked();
  const stored = JSON.stringify(localStorage);
  stalled.add(task);
  offline = false;
  await tick();
  await eventually(() => expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true, keyStatus: null}));
  expect(JSON.stringify(localStorage)).toBe(stored);
  await queue.enqueue("incident", {path: "/incidents", body: {client_write_id: "fixture-incident", title: "fictional"}});
  await eventually(() => expect(sent.map(row => row.path)).toEqual([ROUTE, "/incidents"]));
  expect(queue.load().find(item => item.id === id)).toMatchObject({state: "queued", keyWait: true});
});

test("a refresh does not ask again for a listed task's key that got no usable answer, until its retry is due", async () => {
  keyFailure = () => refusal(503);
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(1);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(1);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0]);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(2);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0] + queue.RETRY_DELAYS[1] - 1);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(2);
  keyFailure = null;
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0] + queue.RETRY_DELAYS[1]);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(3);
  // The key is in memory now: recording the outcome asks for nothing.
  await enqueueComplete(task, options);
  expect(keyRequests()).toBe(3);
});

test.each([[403], [404], [409], [422]])("a listed task's key that the server refused with %s is never prefetched again, and a save still asks", async status => {
  keyFailure = () => refusal(status);
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await queue.prepareTaskCompletions([{id: task}]);
  clock.mockReturnValue(start + CYCLE + 1);
  await queue.prepareTaskCompletions([{id: task}]);
  window.dispatchEvent(new Event("online"));
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(1);
  await expect(enqueueComplete(task, options)).rejects.toThrow(UNSAVED_TASK);
  expect(keyRequests()).toBe(2);
});

test("an ended session is not a refusal: the listed task's key is prefetched again when its retry is due", async () => {
  keyFailure = () => refusal(401);
  const start = Date.now();
  const clock = jest.spyOn(Date, "now").mockReturnValue(start);
  await queue.prepareTaskCompletions([{id: task}]);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(1);
  clock.mockReturnValue(start + queue.RETRY_DELAYS[0]);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(2);
});

test("when the connection returns, a listed task's key that got no answer is asked for at the next refresh", async () => {
  keyFailure = () => new Error("fixture no connection");
  jest.spyOn(Date, "now").mockReturnValue(Date.now());
  await queue.prepareTaskCompletions([{id: task}]);
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(1);
  keyFailure = null;
  window.dispatchEvent(new Event("online"));
  await queue.prepareTaskCompletions([{id: task}]);
  expect(keyRequests()).toBe(2);
});

test.each([
  ["another person", {user_id: "another-user"}],
  ["another barn", {barn_id: "another-barn"}],
  ["another task", {subject_id: "another-task"}],
  ["another kind of draft", {adapter: "another-adapter"}],
  ["another source version", {source_version: "another-version"}],
  ["a saved record", {record_id: "another-record"}],
  ["another schema", {schema_version: 2}],
])("a key answered for %s is refused: nothing is stored or sent", async (_whose, wrong) => {
  wrongBinding = wrong;
  offline = false;
  await expect(enqueueComplete(task, options)).rejects.toThrow(UNSAVED_TASK);
  await tick();
  expect(queue.load()).toEqual([]);
  expect(Object.keys(localStorage)).toEqual([]);
  expect(sent).toEqual([]);
});

test("a stored outcome is not opened with a key answered for another draft", async () => {
  await storedAndLocked();
  wrongBinding = {draft_id: "another-draft"};
  offline = false;
  await tick();
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  expect(queue.load()[0].body).toBeUndefined();
  expect(sent).toHaveLength(1);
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

// FF-09-R004: a horse held inside, with its reason, and the manager contacted directly are kept whole.
const HELD_ACTUAL = {
  horse_results: [{horse_id: "fixture-horse", moved: false, held: true, held_reason: "missing_required_gear"},
    {horse_id: "fixture-other", moved: true, gear_outcome: "as_instructed"}],
  determination: "fictional-determination", action_taken: "fictional-action", reason: "fictional-reason",
  manager_contact: {method: "phone", contacted_name: "Fictional Manager", contacted_at: "2026-10-19T17:58:00.000Z",
    outcome: "fictional-answer"},
};

test("a horse held inside and the manager contact are stored and sent whole", async () => {
  offline = false;
  let refused = null;
  try {
    await enqueueComplete(task, {client_completion_id: id, outcome: "partial", payload_actual: HELD_ACTUAL});
  } catch (error) { refused = error; }
  expect(refused).toBeNull();
  await tick();
  const delivered = sent.filter(item => item.path === ROUTE);
  expect(delivered).toHaveLength(1);
  expect(delivered[0].body.payload_actual).toEqual(HELD_ACTUAL);
  expect(delivered[0].body.outcome).toBe("partial");
});

test.each([
  ["a detail of the contact this build does not know", {phone_number: "555"}],
  ["a contact detail that is not text", {outcome: {said: "fictional"}}],
  ["a contact named by account rather than by name", {contacted_user_id: "fictional-account"}],
])("%s is refused, and nothing is stored or sent", async (_what, change) => {
  offline = false;
  const actual = {...HELD_ACTUAL, manager_contact: {...HELD_ACTUAL.manager_contact, ...change}};
  await expect(enqueueComplete(task, {client_completion_id: id, outcome: "partial", payload_actual: actual}))
    .rejects.toThrow(UNSAVED_TASK);
  await tick();
  expect(queue.load()).toEqual([]);
  expect(sent).toEqual([]);
  expect(Object.keys(localStorage)).toEqual([]);
});
