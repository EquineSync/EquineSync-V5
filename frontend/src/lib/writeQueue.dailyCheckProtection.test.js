// FF-39-R003: a queued daily check or amendment is kept on the device encrypted under its horse's key, cut to the
// fields its route takes, and an unsent one older than 14 days waits for the person to confirm it.
jest.mock("./api", () => ({ api: { post: jest.fn(), patch: jest.fn() } }));

import {waitFor} from "@testing-library/dom";
import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {TaskCompletionProtection, UNSAVED_DAILY_CHECK} from "./taskCompletionProtection";
import {importDraftKey} from "./protectedDraftJournal";
import {TERMS_HOLD_REFUSAL} from "./termsHold";
import { api } from "./api";
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
import * as wq from "./writeQueue";

// jsdom supplies storage but no origin lock manager. Exercise the native Node 24
// lock implementation also used by the two-worker publication regression.
beforeAll(() => Object.defineProperty(navigator, "locks", {value: require("node:worker_threads").locks, configurable: true}));
afterAll(() => { delete navigator.locks; });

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
// Background retries can outlive a row notification. Finish the current pass
// before replacing its storage, account context or mocks in the next case.
const waitForIdleQueue = () => waitFor(() => expect(wq.__isProcessingForTests()).toBe(false));
afterEach(async () => {
  try { await waitForIdleQueue(); }
  finally { jest.restoreAllMocks(); }
});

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
  // Nor its route: a tab still running an app version from before encrypted checks cannot open it, and sends it with
  // what the record names. With no path or method stored, that send reaches no daily-check route and writes nothing.
  expect(record.item).not.toHaveProperty("path");
  expect(record.item).not.toHaveProperty("method");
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
  // An older app tab's send of it cannot reach the check it amends: no body, path or method is stored.
  for (const field of ["body", "path", "method"]) expect(record.item).not.toHaveProperty(field);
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
  // A fresh context: the key fetched for the first save is not kept in memory, so none can be had.
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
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

// FF-39-R003: what a tab still running an app version from before encrypted checks records for one. It cannot open the
// check, so it sends it without its route and records the server's refusal. As that version writes a status, every field
// of the latest one is carried forward, with the refusal on top.
const olderTabRefusal = (id, order, status = 404, error = `The server returned HTTP ${status}.`) => {
  const prefix = wq.__queueStorageKeyForTests();
  const latest = Object.values(store).map((raw) => JSON.parse(raw)).filter((row) => row.type === "event" && row.id === id)
    .sort((a, b) => a.order - b.order).pop();
  store[`${prefix}older-${order}`] = JSON.stringify({ type: "event", id, eventId: `older-${order}`, order,
    change: { ...latest?.change, state: "failed", error, errorStatus: status, attempts: (latest?.change?.attempts || 0) + 1 } });
};
const lastOrder = () => Math.max(...Object.values(store).map((raw) => JSON.parse(raw).order || 0));
const legacyCheck = (id) => {
  const prefix = wq.__queueStorageKeyForTests();
  store[`${prefix}${id}`] = JSON.stringify({ type: "command", id, eventId: id, order: 1, item: { id, kind: "daily_check",
    method: "post", path: "/horse-ledger/horse-a/daily-checks", body: { client_write_id: id, ...CHECK },
    meta: { horse_id: "horse-a", label: "Feed check" }, state: "queued", attempts: 0, nextAttemptAt: 0,
    enqueuedAt: new Date().toISOString(), error: null } });
};

test("a refusal an older app version recorded for an encrypted check does not count: the check is still sent", async () => {
  offline();
  await check();
  await flush();
  olderTabRefusal("cw-1", lastOrder() + 1);
  expect(wq.load()[0]).toMatchObject({ id: "cw-1", state: "queued" });
  api.post.mockReset().mockResolvedValue({ data: { id: "dc-1" } });
  const clock = jest.spyOn(Date, "now").mockReturnValue(Date.now() + 3600000);
  await wq.processQueue();
  await flush();
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    expect.objectContaining({ notes: "Left hind warm to touch" }), expect.anything());
  // Saved: it is not left as a refusal (and, the clock being an hour on, its receipt is already cleared).
  expect(wq.load().some((entry) => entry.id === "cw-1" && entry.state === "failed")).toBe(false);
  clock.mockRestore();
});

test("two tabs sealing a readable check keep the first cutoff and send it after an older tab's 404", async () => {
  const id = "shared-check";
  const prefix = wq.__queueStorageKeyForTests();
  const command = () => JSON.parse(store[prefix + id]).item;
  legacyCheck(id);
  // Both tabs can migrate the check, but the next send is due only after reload.
  const due = Date.now() + 10000;
  store[prefix + "delay"] = JSON.stringify({ type: "event", id, eventId: "delay", order: 2,
    change: { state: "queued", nextAttemptAt: due } });

  let otherQueue, otherPost;
  jest.isolateModules(() => {
    const otherProtection = require("./taskCompletionProtection").TaskCompletionProtection;
    jest.spyOn(otherProtection.prototype, "openKey").mockImplementation(openKey.getMockImplementation());
    otherPost = require("./api").api.post;
    otherQueue = require("./writeQueue");
  });
  const user = { id: "groom", barn_id: "barn" };
  otherQueue.__setStorageForTests(storageAdapter);
  otherQueue.setWriteQueueContext(user);

  // Hold this tab at the key request until the other tab has sealed the shared command.
  const getKey = openKey.getMockImplementation();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  openKey.mockImplementationOnce(async function(...args) {
    await gate;
    return getKey.apply(this, args);
  });
  const slowPass = wq.processQueue();
  let first;
  try {
    expect(openKey).toHaveBeenCalledTimes(1);
    await otherQueue.processQueue();
    first = command();
    expect(first.sealedAfter).toBe(2);
    olderTabRefusal(id, lastOrder() + 1);
    expect(otherQueue.load()[0].state).toBe("queued");
  } finally {
    otherQueue.setWriteQueueContext(null);
    release();
    await slowPass;
  }
  expect(otherPost).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(command().sealedAfter).toBe(first.sealedAfter);
  expect(command().protectedBody).toEqual(first.protectedBody);
  expect(wq.load()[0].body).toEqual({ ...CHECK, client_write_id: id });

  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext(user);
  expect(wq.isRetryEligible(wq.load()[0])).toBe(true);
  jest.spyOn(Date, "now").mockReturnValue(due + 1);
  api.post.mockResolvedValue({ data: { id: "dc-shared" } });
  await wq.processQueue();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    { ...CHECK, client_write_id: id }, expect.objectContaining({ _expectedUser: user.id, _expectedBarn: user.barn_id }));
  expect(wq.load()[0]).toMatchObject({ id, state: "synced", result: { id: "dc-shared" } });
});

test("a check an older app version stored readable keeps the refusal it already had when it is sealed in place", async () => {
  legacyCheck("old-4");
  olderTabRefusal("old-4", 2, 422);
  api.post.mockResolvedValue({ data: { id: "dc-old" } });
  await wq.processQueue();
  await flush();
  expect(stored()).not.toContain("Left hind warm");
  expect(api.post).not.toHaveBeenCalled();
  expect(wq.load()[0]).toMatchObject({ id: "old-4", state: "failed", errorStatus: 422 });
});

test("an entry a newer app version stored encrypted, of a kind this version cannot open, is kept and never sent", async () => {
  const prefix = wq.__queueStorageKeyForTests();
  store[`${prefix}newer-1`] = JSON.stringify({ type: "command", id: "inc-1", eventId: "newer-1", order: 1, item: {
    id: "inc-1", kind: "incident", enqueuedAt: new Date().toISOString(), meta: {},
    protectedBody: { draft_id: "d-1", revision: 1, nonce_b64: "AAAA", ciphertext_b64: "AAAA" },
    state: "queued", attempts: 0, nextAttemptAt: 0 } });
  api.post.mockResolvedValue({ data: { id: "dc-1" } });
  await check();
  await flush(); await flush();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks", expect.anything(), expect.anything());
  const entry = wq.load().find((row) => row.id === "inc-1");
  expect(entry).toMatchObject({ kind: "incident", state: "queued" });
  // Nor is it offered for a retry here, so no status is recorded for it.
  expect(wq.isRetryEligible(entry)).toBe(false);
  wq.retryFailed();
  await flush();
  const events = Object.values(store).map((raw) => JSON.parse(raw)).filter((row) => row.type === "event" && row.id === "inc-1");
  expect(events).toHaveLength(0);
});

test("an amendment whose stored check id was changed cannot be opened, so it is never sent to another check", async () => {
  api.patch.mockRejectedValue(new Error("network"));
  await amend();
  await waitForIdleQueue();
  const [key, raw] = Object.entries(store).find(([, value]) => JSON.parse(value).type === "command");
  const record = JSON.parse(raw);
  record.item.meta.check_id = "check-2";
  store[key] = JSON.stringify(record);
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({ id: "groom", barn_id: "barn" });
  api.patch.mockReset().mockResolvedValue({ data: { id: "check-2" } });
  // Hold the real decryption path at its key request. An accepted but dropped
  // retry fails the immediate request-count check; a slow retry can finish.
  const getKey = openKey.getMockImplementation();
  let releaseKey;
  const held = new Promise(resolve => { releaseKey = resolve; });
  openKey.mockClear().mockImplementationOnce(async function(...args) {
    await held;
    return getKey.apply(this, args);
  });
  try {
    expect(wq.retryItem("cw-2")).toBe(true);
    expect(openKey).toHaveBeenCalledTimes(1);
    expect(wq.__isProcessingForTests()).toBe(true);
    expect(wq.load()[0].keyRefused).toBeFalsy();
    expect(api.patch).not.toHaveBeenCalled();
  } finally {
    releaseKey();
  }
  await waitForIdleQueue();
  expect(api.patch).not.toHaveBeenCalled();
  expect(wq.load()[0]).toMatchObject({ id: "cw-2", keyRefused: true });
});

test("a check an older app version stored readable, refused by the Terms hold there, is sent once the person agrees", async () => {
  legacyCheck("old-5");
  olderTabRefusal("old-5", 2, 403, TERMS_HOLD_REFUSAL);
  await wq.processQueue();
  await waitForIdleQueue();
  expect(stored()).not.toContain("Left hind warm");
  expect(api.post).not.toHaveBeenCalled();
  expect(wq.isRetryEligible(wq.load()[0])).toBe(true);
  api.post.mockResolvedValue({ data: { id: "dc-5" } });
  wq.resumeAfterTermsHold();
  await waitForIdleQueue();
  expect(api.post).toHaveBeenCalledWith("/horse-ledger/horse-a/daily-checks",
    expect.objectContaining({ notes: "Left hind warm to touch" }), expect.anything());
});

test("a legacy refusal that identifies the amended check survives publication and reconnect", async () => {
  const id = "migration-refusal";
  const prefix = wq.__queueStorageKeyForTests();
  const commandKey = prefix + id;
  const path = "/horse-ledger/horse-a/daily-checks/check-a";
  legacyCheck(id);
  const command = JSON.parse(store[commandKey]);
  Object.assign(command.item, {kind: "daily_check_amend", method: "patch", path,
    body: {client_write_id: id, status: "ok"},
    meta: {horse_id: "horse-a", check_id: "check-a"}});
  store[commandKey] = JSON.stringify(command);
  let appended = false;
  wq.__setStorageForTests(() => ({
    ...storageAdapter(),
    get length() { return Object.keys(store).length; },
    setItem(key, value) {
      if (key === commandKey && JSON.parse(value).item.protectedBody && !appended) {
        appended = true;
        store[prefix + "legacy-refusal"] = JSON.stringify({
          type: "event", id, eventId: "legacy-refusal", order: lastOrder() + 1,
          change: {state: "failed", method: "patch", path, errorStatus: 404, error: "Daily check not found."}
        });
      }
      store[key] = value;
    }
  }));
  await wq.processQueue();
  expect(appended).toBe(true);
  wq.setWriteQueueContext(null);
  wq.setWriteQueueContext({id: "groom", barn_id: "barn"});
  await wq.processQueue();
  expect(wq.load()[0]).toMatchObject({id, state: "failed", errorStatus: 404});
  expect(wq.isRetryEligible(wq.load()[0])).toBe(false);
  expect(api.patch).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});
