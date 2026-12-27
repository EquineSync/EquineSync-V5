// #1587 PR 5b (IDENTITY_FEATURES=terms_hold), the lead's addition (15 Dec): saved work waiting on a held person's device
// stays queued and sends after they agree. A task outcome is stored encrypted, and after a reload, a sign-in or a return
// to the app the device asks the server for its key again (POST /recovery-drafts/open). While the person is held that
// request is refused by the hold too: the outcome waits, is never refused, and goes as soon as they agree. The real
// queue and real crypto (the harness of taskSync.locked.test.js); only the network is mocked.
import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "./api";
import * as queue from "./writeQueue";
import {enqueueComplete} from "./taskSync";
import {__setKeyRequestLimitForTests} from "./taskCompletionProtection";
import {TERMS_HOLD_REFUSAL} from "./termsHold";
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
const held = () => Object.assign(new Error("HTTP 403"), {response: {status: 403, data: {detail: TERMS_HOLD_REFUSAL}}});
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

test("a stored outcome whose key request the hold refuses waits, is never refused, and goes as soon as the person agrees", async () => {
  const original = await storedAndLocked();
  keyFailure = held;
  const before = keyRequests();
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
  expect(queue.load()[0].keyRefused).toBeFalsy();
  expect(queue.load()[0].keyStatus ?? null).toBeNull();
  expect(queue.getQueueSummary()).toMatchObject({pending: 1, failed: 0});
  expect(keyRequests()).toBe(before + 1);
  await tick();
  expect(keyRequests()).toBe(before + 1);           // on the ladder, not asked on every pass
  expect(sent).toHaveLength(1);                      // nothing is sent while locked
  keyFailure = null;
  offline = false;
  queue.resumeAfterTermsHold();                      // agreed: asked again now, and sent now
  await eventually(() => {
    expect(sent).toEqual([original, original]);
    expect(queue.load()[0]).toMatchObject({id, state: "synced"});
  });
  expect(keyRequests()).toBe(before + 2);
});

test("agreeing asks again only for keys the hold refused", async () => {
  await storedAndLocked();
  keyFailure = () => new Error("fixture no connection");
  await tick();
  const before = keyRequests();
  queue.resumeAfterTermsHold();
  await tick();
  expect(keyRequests()).toBe(before);
  expect(queue.load()[0]).toMatchObject({id, state: "queued", keyWait: true});
});
