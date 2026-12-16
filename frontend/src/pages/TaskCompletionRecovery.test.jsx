import React from "react";
import {act, fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {MemoryRouter} from "react-router-dom";
import {webcrypto} from "crypto";
import {TextEncoder, TextDecoder} from "util";
import {api} from "../lib/api";
import {FALLBACK_RULES, resetDoseOutcomeRules} from "../lib/doseOutcomes";
import {enqueueComplete} from "../lib/taskSync";
import * as queue from "../lib/writeQueue";
import {SyncHeaderBadge} from "../components/today/SyncBadges";
import Medications from "./Medications";

jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({user: {id: "groom", role: "groom", barn_id: "barn"}})
}));
jest.mock("../lib/api", () => ({...jest.requireActual("../lib/api"),
  api: {get: jest.fn(), post: jest.fn()}, activeBarn: {get: () => "barn"}}));
Object.defineProperty(globalThis, "crypto", {value: webcrypto, configurable: true});
globalThis.TextEncoder = TextEncoder;
globalThis.TextDecoder = TextDecoder;
const user = {id: "groom", barn_id: "barn", role: "groom"};
const id = "fixture-ui-command";
const task = {id: "dose", category: "medication", title: "Fictional task", status: "due",
  scheduled_at: "2026-10-16T09:00:00Z", linked_horse_ids: [], payload: {dose: 2, unit: "g"}};
const sends = () => api.post.mock.calls.filter(([path]) => path === "/tasks/dose/complete");
let keyAvailable;

beforeEach(() => {
  localStorage.clear();
  queue.__setStorageForTests(() => localStorage);
  queue.setWriteQueueContext(user);
  resetDoseOutcomeRules();
  keyAvailable = true;
  api.post.mockImplementation(async (path, descriptor, config) => {
    if (path !== "/recovery-drafts/open") throw new Error("offline");
    if (!keyAvailable) throw new Error("key unavailable");
    const draft = "ui-test-draft";
    return {data: {draft_id: draft, key_b64: Buffer.alloc(32, 32).toString("base64"),
      binding: {...descriptor, draft_id: draft, schema_version: 1, record_id: null,
        user_id: config._expectedUser, barn_id: config._expectedBarn}}};
  });
  api.get.mockImplementation(async path => {
    if (path === "/care/dose-outcomes") return {data: FALLBACK_RULES};
    if (path.startsWith("/tasks?category=medication")) return {data: {items: [task]}};
    if (path === "/tasks/today") return {data: {groups: {}}};
    if (path === "/horses") return {data: []};
    return {data: {items: []}};
  });
});
afterEach(() => { queue.setWriteQueueContext(null); jest.restoreAllMocks(); });

test.each(["key", "storage"])("the mounted dose form retains its entered outcome when %s is unavailable", async failure => {
  keyAvailable = failure !== "key";
  if (failure === "storage") {
    const original = Storage.prototype.setItem;
    jest.spyOn(Storage.prototype, "setItem").mockImplementation(function(key, value) {
      if (key.startsWith(queue.QUEUE_KEY)) throw new Error("fixture quota");
      original.call(this, key, value);
    });
  }
  render(<MemoryRouter><Medications /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("med-record-dose"));
  const form = within(screen.getByTestId("med-record-form-dose"));
  fireEvent.click(form.getByRole("radio", {name: "Partial"}));
  fireEvent.change(form.getByLabelText("Amount actually given"), {target: {value: "1 g"}});
  fireEvent.change(form.getByLabelText("Why"), {target: {value: "Fictional observation"}});
  fireEvent.click(form.getByRole("button", {name: "Save dose"}));
  expect(await form.findByRole("alert")).toHaveTextContent(/not saved|unsaved/i);
  expect(form.getByRole("radio", {name: "Partial"})).toBeChecked();
  expect(form.getByLabelText("Amount actually given")).toHaveValue("1 g");
  expect(form.getByLabelText("Why")).toHaveValue("Fictional observation");
  expect(queue.load()).toEqual([]);
  expect(sends()).toHaveLength(0);
});

test.each(["key", "storage"])("the mounted refused-dose form keeps its reason when skip %s is unavailable", async failure => {
  keyAvailable = failure !== "key";
  if (failure === "storage") {
    const original = Storage.prototype.setItem;
    jest.spyOn(Storage.prototype, "setItem").mockImplementation(function(key, value) {
      if (key.startsWith(queue.QUEUE_KEY)) throw new Error("fixture quota");
      original.call(this, key, value);
    });
  }
  render(<MemoryRouter><Medications /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("med-record-dose"));
  const form = within(screen.getByTestId("med-record-form-dose"));
  fireEvent.click(form.getByRole("radio", {name: "Refused"}));
  fireEvent.change(form.getByLabelText("Why"), {target: {value: "Fictional refusal reason"}});
  fireEvent.click(form.getByRole("button", {name: "Save dose"}));
  expect(await form.findByRole("alert")).toHaveTextContent(/not saved|unsaved/i);
  expect(form.getByRole("radio", {name: "Refused"})).toBeChecked();
  expect(form.getByLabelText("Why")).toHaveValue("Fictional refusal reason");
  expect(queue.load()).toEqual([]);
  expect(api.post.mock.calls.filter(([path]) => path.endsWith("/skip"))).toHaveLength(0);
});

test("the sync header allows a due retry at day 14 and requires an individual confirmation one millisecond later", async () => {
  await enqueueComplete(task.id, {client_completion_id: id, notes: "retained UI command"});
  await waitFor(() => expect(queue.load()[0]?.state).toBe("queued"));
  await waitFor(() => expect(queue.load()[0]?.unconfirmedAttempt).toBe(true));
  const original = sends()[0][1];
  const threshold = Date.parse(queue.load()[0].enqueuedAt) + 14 * 86400000;
  const clock = jest.spyOn(Date, "now").mockReturnValue(threshold);
  await queue.processQueue();
  expect(sends()).toHaveLength(2);
  expect(sends()[1][1]).toEqual(original);
  clock.mockReturnValue(threshold + 1);
  await queue.processQueue();
  render(<SyncHeaderBadge />);
  fireEvent.click(await screen.findByTestId("sync-header-toggle"));
  const row = within(screen.getByTestId("sync-header-items-list-failed"));
  expect(row.getByText(/needs attention.*too old to send/i)).toBeVisible();
  expect(screen.queryByRole("button", {name: "Retry now"})).toBeNull();
  expect(row.queryByRole("button", {name: "Retry"})).toBeNull();
  await act(async () => { await queue.processQueue(); });
  expect(sends()).toHaveLength(2);
  fireEvent.click(row.getByRole("button", {name: /confirm.*send|send.*confirm/i}));
  await waitFor(() => expect(sends()).toHaveLength(3));
  expect(sends()[2][1]).toEqual(original);
});
