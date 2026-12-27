import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "./api";
import * as queue from "./writeQueue";
import {encryptDraft, importDraftKey} from "./protectedDraftJournal";
import {enqueueComplete, enqueueSkip, enqueueBulkComplete} from "./taskSync";
import {UNSAVED_TASK} from "./taskCompletionProtection";
jest.mock("./api", () => ({api: {post: jest.fn()}}));
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
const user = {id: "fixture-user", barn_id: "fixture-barn"};
const task = "fixture-task";
const id = "fixture-completion";
const key = Buffer.alloc(32, 47).toString("base64");
const commands = () => api.post.mock.calls.filter(([path]) => path === "/tasks/fixture-task/complete");
const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const tick = async () => { await flush(); await queue.processQueue(); await flush(); };
// Every field here is one the screens send. A field this build does not know is
// refused, not dropped: see taskSync.locked.test.js.
const options = {client_completion_id: id, notes: "fictional-kept-note", payload_actual: {
  observed: {minutes: 12, notes: "fictional-observation"}, limits_version: {"order-id": 3}}};
let issueKey;
beforeEach(() => {
  localStorage.clear();
  queue.__setStorageForTests(() => localStorage);
  issueKey = true;
  api.post.mockReset().mockImplementation(async (path, body, config) => {
    if (path !== "/recovery-drafts/open") throw new Error("offline");
    if (!issueKey) throw new Error("unavailable");
    const binding = {...body, user_id: config._expectedUser, barn_id: config._expectedBarn,
      subject_id: task, draft_id: "fixture-draft", record_id: null, schema_version: 1};
    return {data: {draft_id: binding.draft_id, binding, key_b64: key}};
  });
  queue.setWriteQueueContext(user);
});
afterEach(() => { queue.setWriteQueueContext(null); jest.restoreAllMocks(); });

test("a protected single completion retains only its supported input and original id after a scope switch", async () => {
  await enqueueComplete(task, options);
  await tick();
  const stored = JSON.stringify(localStorage);
  expect(stored).not.toContain("fictional-kept-note");
  expect(stored).not.toContain("fictional-observation");
  expect(stored).not.toContain(key);
  expect(commands()[0][1]).toMatchObject({client_completion_id: id, notes: options.notes,
    payload_actual: {observed: {minutes: 12, notes: "fictional-observation"}, limits_version: {"order-id": 3}}});
  queue.setWriteQueueContext({id: user.id, barn_id: "other"});
  expect(queue.load()).toEqual([]);
  queue.setWriteQueueContext({id: "other", barn_id: user.barn_id});
  expect(queue.load()).toEqual([]);
  queue.setWriteQueueContext(null);
  queue.setWriteQueueContext(user);
  queue.__setNextAttemptForTests(id, 0);
  await tick();
  expect(commands().length).toBeGreaterThan(1);
  expect(commands().at(-1)[1]).toEqual(commands()[0][1]);
});

test("aged single completion survives reload and bulk retry until the person confirms this command", async () => {
  await enqueueComplete(task, options);
  await tick();
  const original = commands()[0][1];
  const enqueued = Date.parse(queue.load()[0].enqueuedAt);
  queue.setWriteQueueContext(null);
  const clock = jest.spyOn(Date, "now").mockReturnValue(enqueued + 14 * 86400000);
  queue.setWriteQueueContext(user);
  expect(queue.load()[0].tooOld).toBeFalsy();
  clock.mockReturnValue(enqueued + 14 * 86400000 + 1);
  const before = commands().length;
  await tick();
  expect(queue.load()[0]).toMatchObject({id, state: "failed", tooOld: true});
  queue.retryFailed();
  await tick();
  expect(commands()).toHaveLength(before);
  expect(queue.confirmAgedCompletion(id)).toBe(true);
  await tick();
  expect(commands().at(-1)[1]).toEqual(original);
  expect(commands()).toHaveLength(before + 1);
});

test("unavailable protection or storage leaves completion unsaved with no domain send", async () => {
  issueKey = false;
  await expect(enqueueComplete(task, options)).rejects.toThrow(/keep.*open|unsaved/i);
  expect(queue.load()).toEqual([]);
  expect(commands()).toHaveLength(0);
  issueKey = true;
  queue.__setStorageForTests(() => ({length: 0, setItem: () => {throw new Error("quota");}}));
  await expect(enqueueComplete(task, options)).rejects.toThrow();
  expect(commands()).toHaveLength(0);
});

test("preparing a listed task online lets its later offline completion save without a key request", async () => {
  await queue.prepareTaskCompletions([{id: task}]);
  const opened = api.post.mock.calls.filter(([path]) => path === "/recovery-drafts/open").length;
  expect(opened).toBe(1);
  issueKey = false;
  await enqueueComplete(task, options);
  await tick();
  expect(api.post.mock.calls.filter(([path]) => path === "/recovery-drafts/open")).toHaveLength(opened);
  expect(queue.load()[0]).toMatchObject({id, state: "queued"});
});

test("a legacy scoped completion is protected in place without losing its original submission", async () => {
  const prefix = queue.__queueStorageKeyForTests();
  const item = {id, kind: "task_complete", method: "post", path: "/tasks/fixture-task/complete",
    body: {client_completion_id: id, notes: "previously retained"}, meta: {task_id: task},
    attempts: 0, state: "queued", nextAttemptAt: 0, enqueuedAt: new Date().toISOString()};
  localStorage.setItem(prefix + "legacy", JSON.stringify({id, type: "command", item, order: 1, eventId: "legacy"}));
  await queue.processQueue();
  expect(JSON.stringify(localStorage)).not.toContain("previously retained");
  expect(commands()[0][1]).toEqual(item.body);
  expect(queue.load()[0].id).toBe(id);
});

test("a lost completion response is recovered from one committed row after a same-scope module reload", async () => {
  const store = new Map();
  const received = [];
  const openDraft = api.post.getMockImplementation();
  const serve = async (path, body, config) => {
    if (path === "/recovery-drafts/open") return openDraft(path, body, config);
    if (path !== "/tasks/fixture-task/complete") throw new Error("Unexpected test route");
    expect([config._expectedUser, config._expectedBarn]).toEqual([user.id, user.barn_id]);
    received.push(JSON.parse(JSON.stringify(body)));
    const existing = store.get(body.client_completion_id);
    if (existing) return {status: 200, data: {
      task: {id: task, status: "completed"}, completion: {...existing}, deduped: true}};
    store.set(body.client_completion_id, {
      id: "fixture-committed-row", task_id: task, client_completion_id: body.client_completion_id,
      completed_by_user_id: user.id, notes: body.notes, completed_at: body.completed_at
    });
    throw new Error("Fixture response lost after commit");
  };
  api.post.mockImplementation(serve);
  await enqueueComplete(task, options);
  await tick();
  expect(received).toHaveLength(1);
  const committed = {...store.get(id)};
  expect(committed).toMatchObject({id: "fixture-committed-row", client_completion_id: id, notes: options.notes});
  expect(queue.load()[0]).toMatchObject({id, state: "queued", unconfirmedAttempt: true});
  const due = queue.load()[0].nextAttemptAt;
  queue.setWriteQueueContext(null);
  let freshQueue;
  jest.isolateModules(() => {
    require("./api").api.post.mockImplementation(serve);
    freshQueue = require("./writeQueue");
  });
  try {
    jest.spyOn(Date, "now").mockReturnValue(due + 1);
    freshQueue.setWriteQueueContext(user);
    await freshQueue.processQueue();
    await flush();
    expect(received).toEqual([received[0], received[0]]);
    expect(received[1].client_completion_id).toBe(id);
    expect([...store.values()]).toEqual([committed]);
    expect(freshQueue.load()).toEqual([expect.objectContaining({
      id, state: "synced", result: expect.objectContaining({id: committed.id, duplicate: true})
    })]);
    await freshQueue.processQueue();
    expect(received).toHaveLength(2);
  } finally {
    freshQueue.setWriteQueueContext(null);
  }
});

test("a slow key for the first selected task cannot move a later completion ahead of it", async () => {
  let releaseKey;
  const wait = new Promise(resolve => { releaseKey = resolve; });
  const sent = [];
  api.post.mockImplementation(async (path, body, config) => {
    if (path !== "/recovery-drafts/open") {
      sent.push(body.client_completion_id);
      return {status: 200, data: {completion: {id: body.client_completion_id}}};
    }
    if (body.subject_id === "first") await wait;
    const draft = "draft-" + body.subject_id;
    return {data: {draft_id: draft, key_b64: key, binding: {...body, draft_id: draft, user_id: config._expectedUser,
      barn_id: config._expectedBarn, schema_version: 1}}};
  });
  const first = enqueueComplete("first", {client_completion_id: "first-command"});
  const second = enqueueComplete("second", {client_completion_id: "second-command"});
  await flush();
  releaseKey();
  await Promise.all([first, second]);
  await tick();
  expect(sent).toEqual(["first-command", "second-command"]);
});


test("a missing turnout key prevents a mixed selection from submitting its other tasks", async () => {
  issueKey = false;
  await expect(enqueueBulkComplete(["feed", task], {turnout_task_ids: [task]})).rejects.toThrow(/keep.*open|unsaved/i);
  expect(queue.load()).toEqual([]);
  // Only key requests: the turnout's and, for the other task, the barn's (FF-39-R003).
  expect(api.post.mock.calls.map(([path]) => path)).toEqual(["/recovery-drafts/open", "/recovery-drafts/open"]);
});

test("a missing barn key prevents a mixed selection from queuing its turnouts (FF-39-R003)", async () => {
  const open = api.post.getMockImplementation();
  api.post.mockImplementation(async (path, body, config) => {
    if (path === "/recovery-drafts/open" && body.adapter === "care_editor_bulk_completion_queue") throw new Error("unavailable");
    return open(path, body, config);
  });
  await expect(enqueueBulkComplete(["feed", task], {turnout_task_ids: [task]})).rejects.toThrow(UNSAVED_TASK);
  expect(queue.load()).toEqual([]);
});

const skipOptions = {client_completion_id: "fixture-skip", completed_at: "2026-10-16T15:05:00.000Z",
  reason: "Fictional reason", notes: "Fictional worker note", refused: true};

test("one protected skip recovers its committed receipt after a lost response, with exact original time, reason and route", async () => {
  const open = api.post.getMockImplementation();
  const stored = new Map();
  const sent = [];
  const serve = async (path, body, config) => {
    if (path === "/recovery-drafts/open") return open(path, body, config);
    expect(path).toBe("/tasks/fixture-task/skip");
    expect([config._expectedUser, config._expectedBarn]).toEqual([user.id, user.barn_id]);
    sent.push(JSON.parse(JSON.stringify(body)));
    if (!stored.has(body.client_completion_id)) {
      stored.set(body.client_completion_id, {id: "skip-receipt", client_completion_id: body.client_completion_id});
      throw new Error("Fictional lost acknowledgement");
    }
    return {status: 200, data: {completion: stored.get(body.client_completion_id), deduped: true}};
  };
  api.post.mockImplementation(serve);
  await enqueueSkip(task, {...skipOptions, unused: "unregistered-field"});
  await tick();
  expect(sent).toEqual([skipOptions]);
  expect(JSON.stringify(localStorage)).not.toMatch(/Fictional reason|Fictional worker note|unregistered-field/);
  const due = queue.load()[0].nextAttemptAt;
  queue.setWriteQueueContext(null);
  let fresh;
  jest.isolateModules(() => {
    require("./api").api.post.mockImplementation(serve);
    fresh = require("./writeQueue");
  });
  try {
    for (const other of [{...user, barn_id: "elsewhere"}, {...user, id: "someone-else"}]) {
      fresh.setWriteQueueContext(other);
      await fresh.processQueue();
      expect(fresh.load()).toEqual([]);
    }
    jest.spyOn(Date, "now").mockReturnValue(due + 1);
    fresh.setWriteQueueContext(user);
    await fresh.processQueue();
    expect(sent).toEqual([skipOptions, skipOptions]);
    expect(stored.size).toBe(1);
    expect(fresh.load()[0]).toMatchObject({id: skipOptions.client_completion_id, kind: "task_skip", state: "synced",
      result: {id: "skip-receipt", duplicate: true}});
  } finally { fresh.setWriteQueueContext(null); }
});

test("only explicit confirmation sends a retained skip after 14 elapsed days", async () => {
  await enqueueSkip(task, skipOptions);
  await tick();
  const boundary = Date.parse(queue.load()[0].enqueuedAt) + 14 * 86400000;
  const clock = jest.spyOn(Date, "now").mockReturnValue(boundary);
  const submitted = () => api.post.mock.calls.filter(([path]) => path === "/tasks/fixture-task/skip");
  await queue.processQueue();
  expect(submitted()).toHaveLength(2);
  clock.mockReturnValue(boundary + 1);
  await queue.processQueue();
  expect(queue.load()[0]).toMatchObject({kind: "task_skip", tooOld: true, state: "failed"});
  queue.retryFailed();
  await tick();
  expect(submitted()).toHaveLength(2);
  expect(queue.confirmAgedCompletion(skipOptions.client_completion_id)).toBe(true);
  await tick();
  expect(submitted().map(([, body]) => body)).toEqual([skipOptions, skipOptions, skipOptions]);
});

test("a formerly plaintext scoped skip migrates without changing the accepted command", async () => {
  const body = {...skipOptions, refused: false};
  const item = {id: body.client_completion_id, kind: "task_skip", path: "/tasks/fixture-task/skip", method: "post",
    body, meta: {task_id: task}, enqueuedAt: new Date().toISOString(), state: "queued", attempts: 0};
  localStorage.setItem(queue.__queueStorageKeyForTests() + "old-skip", JSON.stringify({
    type: "command", id: item.id, item, eventId: "old-skip", order: 1}));
  await queue.processQueue();
  expect(JSON.stringify(localStorage)).not.toContain(body.reason);
  expect(api.post.mock.calls.find(([path]) => path === item.path)[1]).toEqual(body);
});

test("a completion captured first stays ahead of a skip while its key is being prepared", async () => {
  let release;
  const delay = new Promise(resolve => { release = resolve; });
  const open = api.post.getMockImplementation();
  const sent = [];
  api.post.mockImplementation(async (path, body, config) => {
    if (path === "/recovery-drafts/open") {
      await delay;
      return open(path, body, config);
    }
    sent.push([path, body.client_completion_id]);
    return {status: 200, data: {completion: {id: body.client_completion_id}}};
  });
  const first = enqueueComplete(task, options);
  const second = enqueueSkip(task, skipOptions);
  release();
  await Promise.all([first, second]);
  await tick();
  expect(sent).toEqual([["/tasks/fixture-task/complete", id], ["/tasks/fixture-task/skip", skipOptions.client_completion_id]]);
});

test("a source-bound turnout skip remains held until its own skip receipt is checked", async () => {
  await enqueueSkip(task, {...skipOptions, turnout: true, turnout_source_version: "a".repeat(64)});
  await tick();
  const item = queue.load()[0];
  expect(item).toMatchObject({id: skipOptions.client_completion_id, state: "held", kind: "task_skip"});
  expect(JSON.stringify(localStorage)).not.toContain(skipOptions.notes);
  api.get = jest.fn(async () => ({data: {state: "recorded", completion: {
    id: "turnout-skip-receipt", client_completion_id: item.id, voided: false}}}));
  expect(await queue.reconcileTurnout(item.id)).toBe(true);
  expect(queue.load()[0]).toMatchObject({state: "synced", result: {id: "turnout-skip-receipt"}});
  expect(api.get.mock.calls[0][0]).toBe("/tasks/fixture-task/completion-receipts/fixture-skip");
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/skip"))).toHaveLength(1);
});

test("a completion encrypted with the original completion envelope still reopens on its original route", async () => {
  const queued = new Date().toISOString();
  const binding = {adapter: "care_editor_task_completion_queue", subject_id: task, record_id: null,
    source_version: "everyday-editor:v1", user_id: user.id, barn_id: user.barn_id,
    draft_id: "fixture-draft", schema_version: 1};
  const body = {client_completion_id: id, outcome: "done", notes: "original completion"};
  const cipher = await encryptDraft(await importDraftKey(key), {
    ...binding, purpose: "queued_task_completion", command_id: id, queued_at: queued
  }, 1, {body, turnout: false});
  const item = {kind: "task_complete", id, enqueuedAt: queued, meta: {task_id: task},
    protectedBody: {draft_id: binding.draft_id, revision: 1, ...cipher}, state: "queued", attempts: 0, nextAttemptAt: 0};
  localStorage.setItem(queue.__queueStorageKeyForTests() + "original", JSON.stringify({
    type: "command", id, item, eventId: "original", order: 1}));
  await queue.processQueue();
  expect(commands().map(([, submitted]) => submitted)).toEqual([body]);
  expect(api.post.mock.calls.some(([path]) => path.endsWith("/skip"))).toBe(false);
});
