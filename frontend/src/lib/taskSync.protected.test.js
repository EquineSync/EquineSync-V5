import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "./api";
import * as queue from "./writeQueue";
import {enqueueComplete, enqueueBulkComplete} from "./taskSync";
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
const options = {client_completion_id: id, notes: "fictional-kept-note", payload_actual: {
  observed: {minutes: 12, notes: "fictional-observation", private_extra: "never-retain"},
  limits_version: {"order-id": 3}, private_extra: "never-retain"}};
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
  expect(JSON.stringify(commands()[0][1])).not.toContain("never-retain");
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
  expect(api.post.mock.calls.map(([path]) => path)).toEqual(["/recovery-drafts/open"]);
});
