// FF-39-R003: a queued incident report or bulk task completion is kept on the device encrypted under a key of the
// person's barn, one per queue, cut to the fields its route takes.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {TaskCompletionProtection, UNSAVED_INCIDENT, UNSAVED_TASKS, protectedKind} from "./taskCompletionProtection";
import {importDraftKey} from "./protectedDraftJournal";
import { api } from "./api";
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
import * as wq from "./writeQueue";

let store;
let openKey;
const storageAdapter = () => ({
  get length() { return Object.keys(store).length; },
  key: (index) => Object.keys(store)[index] ?? null,
  getItem: (key) => store[key] ?? null,
  setItem: (key, value) => { store[key] = value; },
  removeItem: (key) => { delete store[key]; },
});
beforeEach(() => {
  store = {};
  openKey = jest.spyOn(TaskCompletionProtection.prototype, "openKey").mockImplementation(async function(subject) {
    return {key: await importDraftKey(Buffer.alloc(32, 7).toString("base64")),
      binding: {draft_id: "fixture-" + subject, user_id: this.userId, barn_id: this.barnId, subject_id: subject}};
  });
  wq.__setStorageForTests(storageAdapter);
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
  wq.clearAll();
  api.post.mockReset(); api.patch.mockReset(); api.get = jest.fn();
});
afterEach(() => jest.restoreAllMocks());

const flush = () => new Promise((r) => setTimeout(r, 0));
const offline = () => api.post.mockRejectedValue(new Error("network"));
const stored = () => JSON.stringify(store);
const command = () => Object.values(store).map((raw) => JSON.parse(raw)).find((row) => row.type === "command");

// What the Incidents screen's quick add sends (pages/Incidents.jsx transform, components/QuickAddSheet.jsx).
const REPORT = { horse_id: "horse-a", type: "medication_error", title: "Wrong wormer", description: "Gave the paste meant for Bo",
  severity: "high", occurred_at: "2026-12-27T07:00:00.000Z", follow_up: "Vet called",
  medication_error: { medication_name: "Ivermectin", dose_given: "1 tube", dose_expected: undefined, route: undefined },
  loose_horse: null };
const report = (body = REPORT, meta = {}) => wq.enqueue("incident", { path: "/incidents",
  body: { client_write_id: "cw-inc-1", ...body }, meta: { horse_id: body.horse_id || null, ...meta } });
// What the Today board's bulk action sends (lib/taskSync.js).
const ITEMS = [
  { task_id: "t1", client_completion_id: "cc-1", outcome: "done", completed_at: "2026-12-27T07:00:00.000Z" },
  { task_id: "t2", client_completion_id: "cc-2", outcome: "done", completed_at: "2026-12-27T07:00:00.000Z" },
];
const bulk = (items = ITEMS, meta = { task_ids: ["t1", "t2"] }) => wq.enqueue("task_bulk_complete", {
  path: "/tasks/bulk-complete", body: { client_completion_id: "cc-bulk-1", items, shared_note: "Stall 4 water low" }, meta });

test("a queued incident report is stored encrypted: nothing it says, nor its horse, is readable on the device", async () => {
  offline();
  expect(await report()).toBe("cw-inc-1");
  await flush();
  for (const text of ["Wrong wormer", "paste meant for Bo", "Ivermectin", "1 tube", "Vet called", "medication_error", "horse-a"]) {
    expect(stored()).not.toContain(text);
  }
  const record = command();
  expect(record.item).toMatchObject({ kind: "incident", id: "cw-inc-1", meta: { barn_id: "barn" } });
  expect(Object.keys(record.item.meta)).toEqual(["barn_id"]);
  expect(record.item.body).toBeUndefined();
  expect(openKey).toHaveBeenCalledWith("barn", undefined, "care_editor_incident_queue");
  // This tab still reads it from memory, cut to the route's fields: what was left empty is left out.
  const { medication_error, ...rest } = REPORT;
  expect(wq.load()[0].body).toEqual({ ...rest, client_write_id: "cw-inc-1", queued_at: expect.any(String),
    medication_error: { medication_name: "Ivermectin", dose_given: "1 tube" } });
});

test("a queued bulk completion is stored encrypted: its outcomes and note are not readable, its task ids are", async () => {
  offline();
  expect(await bulk()).toBe("cc-bulk-1");
  await flush();
  for (const text of ["Stall 4 water low", "shared_note", "outcome", "completed_at", "cc-1"]) expect(stored()).not.toContain(text);
  const record = command();
  expect(record.item.meta).toEqual({ barn_id: "barn", task_ids: ["t1", "t2"] });
  expect(openKey).toHaveBeenCalledWith("barn", undefined, "care_editor_bulk_completion_queue");
  expect(wq.load()[0].body).toEqual({ client_completion_id: "cc-bulk-1", items: ITEMS, shared_note: "Stall 4 water low" });
});

test("with no key an incident report is not saved, says the report is not kept, and nothing is stored", async () => {
  openKey.mockRejectedValue(Object.assign(new Error("offline"), { response: undefined }));
  await expect(report()).rejects.toThrow(UNSAVED_INCIDENT);
  expect(UNSAVED_INCIDENT).toMatch(/not kept on this device/);
  expect(Object.keys(store)).toHaveLength(0);
});

test("with no key a bulk completion is not saved, in its own words, and nothing is stored", async () => {
  openKey.mockRejectedValue(new Error("offline"));
  await expect(bulk()).rejects.toThrow(UNSAVED_TASKS);
  expect(Object.keys(store)).toHaveLength(0);
});

test("a field the incident route does not take refuses the save instead of being dropped", async () => {
  offline();
  await expect(report({ ...REPORT, internal_note: "x" })).rejects.toThrow(UNSAVED_INCIDENT);
  await expect(report({ ...REPORT, medication_error: { ...REPORT.medication_error, batch: "B12" } })).rejects.toThrow(UNSAVED_INCIDENT);
  await expect(report({ ...REPORT, loose_horse: "the paddock" })).rejects.toThrow(UNSAVED_INCIDENT);
  expect(Object.keys(store)).toHaveLength(0);
});

test("a bulk completion whose items do not match its tasks, or carry a field the route does not take, is refused", async () => {
  offline();
  await expect(bulk(ITEMS, { task_ids: ["t1", "t3"] })).rejects.toThrow(UNSAVED_TASKS);
  await expect(bulk([ITEMS[0], { ...ITEMS[1], media_ids: ["m1"] }])).rejects.toThrow(UNSAVED_TASKS);
  expect(Object.keys(store)).toHaveLength(0);
});

test("once the connection is back, each is sent to its own route with what was entered", async () => {
  api.post.mockResolvedValueOnce({ data: { id: "inc-1" } }).mockResolvedValueOnce({ data: { results: [] } });
  await report();
  await bulk();
  for (let i = 0; i < 4; i += 1) await flush();
  expect(api.post).toHaveBeenCalledWith("/incidents", expect.objectContaining({ title: "Wrong wormer",
    medication_error: { medication_name: "Ivermectin", dose_given: "1 tube" } }), expect.anything());
  expect(api.post).toHaveBeenCalledWith("/tasks/bulk-complete", { client_completion_id: "cc-bulk-1", items: ITEMS,
    shared_note: "Stall 4 water low" }, expect.anything());
});

test("a bulk completion whose stored task ids were changed is never sent", async () => {
  offline();
  await bulk();
  await flush();
  const [key, raw] = Object.entries(store).find(([, value]) => JSON.parse(value).type === "command");
  const row = JSON.parse(raw);
  row.item.meta.task_ids = ["t1", "t9"];
  store[key] = JSON.stringify(row);
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
  api.post.mockReset().mockResolvedValue({ data: { results: [] } });
  wq.retryFailed();   // due at once, as when the person asks
  await wq.processQueue();
  await flush();
  expect(api.post).not.toHaveBeenCalled();
});

test("a refusal an older app version recorded for an encrypted bulk completion does not count: it is still sent", async () => {
  offline();
  await bulk();
  await flush();
  const prefix = wq.__queueStorageKeyForTests();
  const latest = Object.values(store).map((raw) => JSON.parse(raw)).filter((row) => row.type === "event")
    .sort((a, b) => a.order - b.order).pop();
  store[`${prefix}older-1`] = JSON.stringify({ type: "event", id: "cc-bulk-1", eventId: "older-1", order: latest.order + 1,
    change: { ...latest.change, state: "failed", error: "The server returned HTTP 404.", errorStatus: 404, attempts: 1 } });
  expect(wq.load()[0]).toMatchObject({ state: "queued" });
  api.post.mockReset().mockResolvedValue({ data: { results: [] } });
  await wq.retryFailed();
  await wq.processQueue();
  await flush();
  expect(api.post).toHaveBeenCalledWith("/tasks/bulk-complete", expect.anything(), expect.anything());
});

test("a bulk completion with refused tasks keeps their count on the device, never the server's words", async () => {
  api.post.mockResolvedValueOnce({ status: 200, data: { results: [{ task_id: "t1", ok: true, deduped: false },
    { task_id: "t2", ok: false, error: "Stall 4 water low is not a known outcome" }], succeeded: 1, total: 2 } });
  await bulk();
  await flush(); await flush();
  expect(wq.load()[0]).toMatchObject({ state: "failed", partial: true, failedTaskIds: ["t2"],
    error: "1 of 2 tasks were not saved." });
  expect(stored()).not.toContain("not a known outcome");
});

test("every kind the queue takes has its encrypted form: none is left to be stored readable", () => {
  for (const kind of wq.WRITE_KINDS) expect(protectedKind(kind)).toEqual(expect.objectContaining({ adapter: expect.any(String) }));
});

// What an app older than this change stored: readable, and naming no barn.
const legacy = (id, kind, path, body, meta) => {
  store[`${wq.__queueStorageKeyForTests()}${id}`] = JSON.stringify({ type: "command", id, eventId: id, order: 1, item: {
    id, kind, method: "post", path, body, meta, state: "queued", attempts: 0, nextAttemptAt: 0,
    enqueuedAt: new Date().toISOString(), error: null } });
};

test("an incident report or bulk completion an older app stored readable is sealed in place under the barn's key, then sent",
  async () => {
  legacy("old-inc", "incident", "/incidents", { ...REPORT, client_write_id: "old-inc" }, { horse_id: "horse-a" });
  legacy("old-bulk", "task_bulk_complete", "/tasks/bulk-complete",
    { client_completion_id: "old-bulk", items: ITEMS, shared_note: "Stall 4 water low" }, { task_ids: ["t1", "t2"] });
  api.post.mockResolvedValue({ data: { id: "inc-old", results: [{ task_id: "t1", ok: true }, { task_id: "t2", ok: true }] } });
  await wq.processQueue();
  for (let i = 0; i < 4; i += 1) await flush();
  for (const text of ["Wrong wormer", "Ivermectin", "Stall 4 water low"]) expect(stored()).not.toContain(text);
  expect(openKey).toHaveBeenCalledWith("barn", undefined, "care_editor_incident_queue");
  expect(openKey).toHaveBeenCalledWith("barn", undefined, "care_editor_bulk_completion_queue");
  expect(api.post).toHaveBeenCalledWith("/incidents", expect.objectContaining({ title: "Wrong wormer" }), expect.anything());
  expect(api.post).toHaveBeenCalledWith("/tasks/bulk-complete", expect.objectContaining({ items: ITEMS }), expect.anything());
  expect(wq.load().map((row) => [row.id, row.state])).toEqual([["old-inc", "synced"], ["old-bulk", "synced"]]);
});

test("what an older app recorded about an entry it stored readable keeps only this version's words once it is sealed",
  async () => {
  legacy("old-bulk", "task_bulk_complete", "/tasks/bulk-complete",
    { client_completion_id: "old-bulk", items: ITEMS, shared_note: null }, { task_ids: ["t1", "t2"] });
  store[`${wq.__queueStorageKeyForTests()}old-bulk-status`] = JSON.stringify({ type: "event", id: "old-bulk",
    eventId: "old-bulk-status", order: 2, change: { state: "failed", partial: true, failedTaskIds: ["t2"], errorStatus: 200,
      error: "1 of 2 tasks were not saved: Stall 4 water low" } });
  await wq.processQueue();
  for (let i = 0; i < 4; i += 1) await flush();
  expect(stored()).not.toContain("Stall 4 water low");
  expect(wq.load()[0]).toMatchObject({ id: "old-bulk", state: "failed", error: "1 of 2 tasks were not saved." });
});

test.each([
  ["incident", () => report(), "/incidents", "cw-inc-1", { id: "inc-1" }],
  ["task_bulk_complete", () => bulk(), "/tasks/bulk-complete", "cc-bulk-1",
    { results: [{ task_id: "t1", ok: true }, { task_id: "t2", ok: true }] }],
])("%s: an unsent entry older than 14 days waits for the person to confirm it, then is sent", async (kind, save, path, id,
  reply) => {
  offline();
  await save();
  await flush();
  const enqueued = Date.parse(wq.load()[0].enqueuedAt);
  jest.spyOn(Date, "now").mockReturnValue(enqueued + 14 * 86400000 + 1);
  expect(wq.load()[0]).toMatchObject({ id, kind, state: "failed", tooOld: true });
  const before = api.post.mock.calls.length;
  wq.retryFailed();
  await flush(); await flush();
  expect(api.post.mock.calls.length).toBe(before);
  api.post.mockReset().mockResolvedValue({ data: reply });
  expect(wq.confirmAgedCompletion(id)).toBe(true);
  for (let i = 0; i < 4; i += 1) await flush();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(path, expect.anything(), expect.anything());
});

test("the screens ask for their barn's queue key ahead of time, and only for a queue keyed by the barn", async () => {
  await wq.prepareQueueKey("incident");
  expect(openKey).toHaveBeenLastCalledWith("barn", undefined, "care_editor_incident_queue");
  await wq.prepareQueueKey("task_bulk_complete");
  expect(openKey).toHaveBeenLastCalledWith("barn", undefined, "care_editor_bulk_completion_queue");
  openKey.mockClear();
  await wq.prepareQueueKey("daily_check");
  expect(openKey).not.toHaveBeenCalled();
});
