// FF-39-R003: a queued daily check or amendment is kept on the device encrypted under its horse's key, cut to the
// fields its route takes, and an unsent one older than 14 days waits for the person to confirm it.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {TaskCompletionProtection, UNSAVED_DAILY_CHECK} from "./taskCompletionProtection";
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
  wq.setWriteQueueContext(null);   // a fresh context: no key kept in memory from an earlier test
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
  wq.clearAll();
  api.post.mockReset(); api.patch.mockReset(); api.get = jest.fn();
});
afterEach(() => jest.restoreAllMocks());

const flush = () => new Promise((r) => setTimeout(r, 0));
const offline = () => api.post.mockRejectedValue(new Error("network"));
const CHECK = { status: "concern", notes: "Left hind warm to touch", check_type: "feed", checked_at: "2026-12-27T07:00:00.000Z",
  payload: { feed: { given: false, missed_reason: "Off feed" } } };
const check = (body = CHECK, meta = {}) => wq.enqueue("daily_check", { path: "/horse-ledger/horse-a/daily-checks",
  body: { client_write_id: "cw-1", ...body }, meta: { horse_id: "horse-a", label: "Feed check", ...meta } });
const amend = (meta = { check_id: "check-1" }, path = "/horse-ledger/horse-a/daily-checks/check-1") => wq.enqueue(
  "daily_check_amend", { method: "patch", path, body: { client_write_id: "cw-2", status: "ok", notes: "Cool again",
    base_amended_at: null }, meta: { horse_id: "horse-a", label: "Feed check amendment", ...meta } });
const stored = () => JSON.stringify(store);

test("a queued daily check is stored encrypted: nothing it says, nor its label, is readable on the device", async () => {
  offline();
  expect(await check()).toBe("cw-1");
  await flush();
  for (const text of ["Left hind warm", "Off feed", "missed_reason", "concern", "Feed check", "checked_at"]) {
    expect(stored()).not.toContain(text);
  }
  const record = Object.values(store).map((raw) => JSON.parse(raw)).find((row) => row.type === "command");
  expect(record.item).toMatchObject({ kind: "daily_check", id: "cw-1", meta: { horse_id: "horse-a" } });
  expect(Object.keys(record.item.meta)).toEqual(["horse_id"]);
  expect(record.item.body).toBeUndefined();
  expect(record.item.protectedBody.ciphertext_b64).toEqual(expect.any(String));
  // This tab still reads it, with its label, from memory.
  expect(wq.load()[0]).toMatchObject({ kind: "daily_check", meta: { horse_id: "horse-a", label: "Feed check" },
    body: { ...CHECK, client_write_id: "cw-1" } });
});

test("the key is the horse's own, asked for by the daily-check queue's adapter", async () => {
  offline();
  await check();
  expect(openKey).toHaveBeenCalledWith("horse-a", undefined, "care_editor_daily_check_queue");
  await wq.prepareDailyCheckKey("horse-b");
  expect(openKey).toHaveBeenLastCalledWith("horse-b", undefined, "care_editor_daily_check_queue");
});

test("with no key the check is not saved, says so in its own words, and nothing is stored", async () => {
  openKey.mockRejectedValue(new Error("offline"));
  await expect(check()).rejects.toThrow(UNSAVED_DAILY_CHECK);
  expect(UNSAVED_DAILY_CHECK).toBe("This daily check was not saved. Keep the form open and try again.");
  expect(Object.keys(store)).toHaveLength(0);
});

test.each([
  ["a field the route does not take", { ...CHECK, horse_name: "Juniper" }],
  ["a payload section the route does not take", { ...CHECK, payload: { tack: { fit: "ok" } } }],
  ["a payload field the route does not take", { ...CHECK, payload: { feed: { given: true, brand: "Oats" } } }],
  ["a payload value that is not a plain value", { ...CHECK, payload: { feed: { given: { yes: true } } } }],
  ["a payload that is not an object", { ...CHECK, payload: ["feed"] }],
])("%s refuses the save rather than leaving it out", async (_why, body) => {
  offline();
  await expect(check(body)).rejects.toThrow(UNSAVED_DAILY_CHECK);
  expect(Object.keys(store)).toHaveLength(0);
});

test("the check is sent to its route with exactly its fields", async () => {
  api.post.mockResolvedValue({ data: { id: "dc-1" } });
  await check();
  await flush(); await flush();
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    { ...CHECK, client_write_id: "cw-1", queued_at: expect.any(String) }, expect.anything());
  expect(wq.load()[0]).toMatchObject({ state: "synced", result: { id: "dc-1" } });
});

test("an amendment is stored encrypted and sent as a PATCH to its own check", async () => {
  api.patch.mockResolvedValue({ data: { id: "check-1" } });
  await amend();
  const record = Object.values(store).map((raw) => JSON.parse(raw)).find((row) => row.type === "command");
  expect(record.item.meta).toEqual({ horse_id: "horse-a", check_id: "check-1" });
  expect(stored()).not.toContain("Cool again");
  await flush(); await flush();
  expect(api.patch).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks/check-1",
    { client_write_id: "cw-2", status: "ok", notes: "Cool again", base_amended_at: null, queued_at: expect.any(String) },
    expect.anything());
});

test("an amendment that does not name the check its path amends is not saved", async () => {
  offline();
  await expect(amend({ check_id: "check-2" })).rejects.toThrow(UNSAVED_DAILY_CHECK);
  await expect(amend({})).rejects.toThrow(UNSAVED_DAILY_CHECK);
  expect(Object.keys(store)).toHaveLength(0);
});

test("after a reload the check stays locked until its key is fetched again, then it is sent", async () => {
  offline();
  await check();
  await flush();
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
  expect(wq.load()[0].body).toBeUndefined();
  api.post.mockReset().mockResolvedValue({ data: { id: "dc-1" } });
  expect(wq.retryItem("cw-1")).toBe(true);
  await flush(); await flush(); await flush();
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    expect.objectContaining({ notes: "Left hind warm to touch" }), expect.anything());
});

test("an unsent check older than 14 days waits for the person to confirm it", async () => {
  offline();
  await check();
  await flush();
  const enqueued = Date.parse(wq.load()[0].enqueuedAt);
  const clock = jest.spyOn(Date, "now").mockReturnValue(enqueued + 14 * 86400000 + 1);
  expect(wq.load()[0]).toMatchObject({ id: "cw-1", state: "failed", tooOld: true });
  const before = api.post.mock.calls.length;
  wq.retryFailed();
  await flush(); await flush();
  expect(api.post.mock.calls.length).toBe(before);
  api.post.mockReset().mockResolvedValue({ data: { id: "dc-1" } });
  expect(wq.confirmAgedCompletion("cw-1")).toBe(true);
  await flush(); await flush(); await flush();
  expect(api.post).toHaveBeenCalledTimes(1);
  clock.mockRestore();
});

test("a check an older app stored readable is sealed in place once its key is fetched, then sent", async () => {
  const prefix = wq.__queueStorageKeyForTests();
  const legacy = (id, kind, method, path, body, meta) => {
    store[`${prefix}${id}`] = JSON.stringify({ type: "command", id, eventId: id, order: 1, item: { id, kind, method, path,
      body: { client_write_id: id, ...body }, meta, state: "queued", attempts: 0, nextAttemptAt: 0,
      enqueuedAt: new Date().toISOString(), error: null } });
  };
  legacy("old-1", "daily_check", "post", "/horse-ledger/horse-a/daily-checks", CHECK, { horse_id: "horse-a", label: "Feed check" });
  legacy("old-2", "daily_check_amend", "patch", "/horse-ledger/horse-a/daily-checks/check-9", { status: "ok" },
    { horse_id: "horse-a", label: "Feed check amendment" });
  api.post.mockResolvedValue({ data: { id: "dc-old" } });
  api.patch.mockResolvedValue({ data: { id: "check-9" } });
  await wq.processQueue();
  await flush(); await flush();
  expect(stored()).not.toContain("Left hind warm");
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    expect.objectContaining({ notes: "Left hind warm to touch" }), expect.anything());
  expect(api.patch).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks/check-9",
    expect.objectContaining({ status: "ok" }), expect.anything());
});

test("a check an older app stored for another horse than its path names is never sent", async () => {
  const prefix = wq.__queueStorageKeyForTests();
  store[`${prefix}old-3`] = JSON.stringify({ type: "command", id: "old-3", eventId: "old-3", order: 1, item: { id: "old-3",
    kind: "daily_check", method: "post", path: "/horse-ledger/horse-b/daily-checks", body: { client_write_id: "old-3", ...CHECK },
    meta: { horse_id: "horse-a" }, state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(), error: null } });
  await wq.processQueue();
  await flush();
  expect(api.post).not.toHaveBeenCalled();
  expect(wq.load()[0]).toMatchObject({ id: "old-3", state: "failed", keyRefused: true });
});

test("a check the queue already finished with is named so, with its code, even with no key to be had", async () => {
  api.post.mockResolvedValue({ data: { id: "dc-1" } });
  await check();
  await flush(); await flush();
  wq.dismiss("cw-1");
  openKey.mockClear().mockRejectedValue(new Error("offline"));
  let refused;
  try { await check(); } catch (error) { refused = error; }
  expect(refused?.code).toBe(wq.SUBMISSION_RETIRED);
  expect(refused?.message).toMatch(/already completed or dismissed/);
  expect(openKey).not.toHaveBeenCalled();
});

test("a medication note an older app stored is still sent", async () => {
  const prefix = wq.__queueStorageKeyForTests();
  store[`${prefix}old-ml`] = JSON.stringify({ type: "command", id: "old-ml", eventId: "old-ml", order: 1, item: { id: "old-ml",
    kind: "medication_log", method: "post", path: "/medication-logs", body: { client_write_id: "old-ml", medication_id: "m1" },
    meta: { horse_id: "horse-a" }, state: "queued", attempts: 0, nextAttemptAt: 0, enqueuedAt: new Date().toISOString(), error: null } });
  api.post.mockResolvedValue({ data: { id: "ml-1" } });
  await wq.processQueue();
  expect(api.post).toHaveBeenCalledWith("/medication-logs", expect.objectContaining({ medication_id: "m1" }), expect.anything());
  expect(wq.load()[0]).toMatchObject({ id: "old-ml", state: "synced" });
});

test("medication_log is not taken as a new entry", () => {
  expect(wq.WRITE_KINDS).not.toContain("medication_log");
  expect(() => wq.enqueue("medication_log", { path: "/medication-logs", body: { medication_id: "m1" } }))
    .toThrow("writeQueue: unknown kind medication_log");
});
