import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import PendingWrites from "./PendingWrites";
import { subscribe, retryItem, dismiss, reconcileTurnout, confirmAgedCompletion, SYNCED_TTL_MS } from "../lib/writeQueue";
jest.mock("../lib/writeQueue", () => {
  const actual = jest.requireActual("../lib/writeQueue");
  return { subscribe: jest.fn(), retryItem: jest.fn(), dismiss: jest.fn(), reconcileTurnout: jest.fn(), confirmAgedCompletion: jest.fn(), isTurnoutCommand: row => Boolean(row.body?.turnout_source_version || row.meta?.turnout), isRetryEligible: actual.isRetryEligible, stateLabel: actual.stateLabel, SYNCED_TTL_MS: actual.SYNCED_TTL_MS };
});
beforeEach(() => jest.clearAllMocks());
afterEach(() => jest.useRealTimers());
const row = (extra = {}) => ({ id: "saved-command", kind: "task_complete", state: "held", body: { turnout_source_version: "source" }, meta: { label: "Turnout" }, ...extra });
test("uncertain turnout offers exact discovery and retains its original instead of dismissing it", () => {
  subscribe.mockImplementation(fn => { fn([row()]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/original outcome needs confirmation/)).toBeInTheDocument();
  expect(screen.queryByText(/a matching record exists/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check saved outcome" })); expect(reconcileTurnout).toHaveBeenCalledWith("saved-command");
  expect(dismiss).not.toHaveBeenCalled(); expect(retryItem).not.toHaveBeenCalled();
});
test("a definitively missing turnout receipt exposes the existing explicit retry action", () => {
  subscribe.mockImplementation(fn => { fn([row({ state: "failed", turnoutReceiptMissing: true, errorStatus: 404, error: "No receipt found" })]); return () => {}; }); render(<PendingWrites />);
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); expect(retryItem).toHaveBeenCalledWith("saved-command");
});
test("unrelated held conflicts retain their existing review acknowledgement", () => {
  subscribe.mockImplementation(fn => { fn([row({ body: {} })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.queryByRole("button", { name: "Check saved outcome" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "OK" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test("a refusal by current access offers dismissal only and never a retry", () => {
  subscribe.mockImplementation(fn => { fn([row({ kind: "daily_check", state: "failed", body: {}, errorStatus: 403, authorityDenied: true, error: "Insufficient role" })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs attention")).toBeInTheDocument();
  expect(screen.getByText(/your current access refused it, so it was not saved/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test("a refusal after a lost reply never claims the earlier attempt was not saved", () => {
  subscribe.mockImplementation(fn => { fn([row({ kind: "incident", state: "failed", body: {}, errorStatus: 403, authorityDenied: true, outcomeUnknown: true })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/an earlier attempt may already have been saved/)).toBeInTheDocument();
  expect(screen.queryByText(/so it was not saved/)).not.toBeInTheDocument();
});
test("rejected input stays for review while a session that ended can be retried after sign-in", () => {
  subscribe.mockImplementation(fn => { fn([
    row({ id: "rejected", kind: "incident", state: "failed", body: {}, errorStatus: 422, error: "Title is required" }),
    row({ id: "signed-out", kind: "incident", state: "failed", body: {}, errorStatus: 401, error: "Not authenticated" }),
  ]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/Title is required/)).toBeInTheDocument();
  expect(screen.getByText(/your session ended/)).toBeInTheDocument();
  const retries = screen.getAllByRole("button", { name: "Retry" });
  expect(retries).toHaveLength(1); fireEvent.click(retries[0]); expect(retryItem).toHaveBeenCalledWith("signed-out");
});
test("each item shows when it was recorded and the governed state wording", () => {
  subscribe.mockImplementation(fn => { fn([row({ kind: "daily_check", state: "queued", body: { queued_at: "2026-10-25T09:30:00Z" }, meta: { label: "Water check" } })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Waiting to sync")).toBeInTheDocument();
  expect(screen.getByText(/recorded/)).toBeInTheDocument();
});
test("a sent item reads Saved to EquineSync for the minute the queue keeps it, then leaves the list", () => {
  jest.useFakeTimers(); jest.setSystemTime(new Date("2026-11-01T05:08:01Z"));
  subscribe.mockImplementation(fn => { fn([row({ id: "sent", kind: "incident", state: "synced", body: { queued_at: "2026-11-01T05:06:00Z" }, meta: { label: "Incident report" }, syncedAt: new Date().toISOString() })]); return () => {}; });
  render(<PendingWrites kinds={["incident"]} testid="incidents-pending-writes" />);
  expect(SYNCED_TTL_MS).toBe(60_000);
  expect(screen.getByTestId("incidents-pending-writes-synced")).toHaveTextContent("Saved to EquineSync");
  expect(screen.getByText(/recorded/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(SYNCED_TTL_MS - 1); });
  expect(screen.getByText("Saved to EquineSync")).toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(1); });
  expect(screen.queryByText("Saved to EquineSync")).not.toBeInTheDocument();
  expect(screen.queryByTestId("incidents-pending-writes")).not.toBeInTheDocument();
});
test("a saved item past the minute is never shown, and saved items of other kinds stay out", () => {
  jest.useFakeTimers(); jest.setSystemTime(new Date("2026-11-01T05:10:00Z"));
  subscribe.mockImplementation(fn => { fn([
    row({ id: "old", kind: "incident", state: "synced", body: {}, syncedAt: "2026-11-01T05:08:59Z" }),
    row({ id: "other", kind: "daily_check", state: "synced", body: {}, syncedAt: "2026-11-01T05:09:50Z" }),
  ]); return () => {}; });
  render(<PendingWrites kinds={["incident"]} />);
  expect(screen.queryByText("Saved to EquineSync")).not.toBeInTheDocument();
});
test("a timer that fires before the clock reaches the expiry schedules again instead of leaving Saved on screen", () => {
  jest.useFakeTimers(); jest.setSystemTime(new Date("2026-11-01T05:08:01Z"));
  subscribe.mockImplementation(fn => { fn([row({ id: "sent", kind: "incident", state: "synced", body: {}, syncedAt: new Date().toISOString() })]); return () => {}; });
  render(<PendingWrites />);
  jest.setSystemTime(Date.now() - 1000);   // the device clock moves back one second
  act(() => { jest.advanceTimersByTime(SYNCED_TTL_MS); });
  expect(screen.getByText("Saved to EquineSync")).toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(1000); });
  expect(screen.queryByText("Saved to EquineSync")).not.toBeInTheDocument();
});
test("saved items leave one by one at their own expiry, and one with no sync time is never shown", () => {
  jest.useFakeTimers(); jest.setSystemTime(new Date("2026-11-01T05:08:30Z"));
  subscribe.mockImplementation(fn => { fn([
    row({ id: "first", kind: "incident", state: "synced", body: {}, meta: { label: "First report" }, syncedAt: "2026-11-01T05:08:00Z" }),
    row({ id: "second", kind: "incident", state: "synced", body: {}, meta: { label: "Second report" }, syncedAt: "2026-11-01T05:08:20Z" }),
    row({ id: "untimed", kind: "incident", state: "synced", body: {}, meta: { label: "Untimed report" } }),
  ]); return () => {}; });
  render(<PendingWrites />);
  expect(screen.getAllByText("Saved to EquineSync")).toHaveLength(2);
  expect(screen.queryByText("Untimed report")).not.toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(30_000); });   // 05:09:00, the first one's minute is up
  expect(screen.queryByText("First report")).not.toBeInTheDocument();
  expect(screen.getByText("Second report")).toBeInTheDocument();
  act(() => { jest.advanceTimersByTime(20_000); });   // 05:09:20, the second one's too
  expect(screen.queryByText("Saved to EquineSync")).not.toBeInTheDocument();
});

// Rows as the queue lists a stored task outcome after a reload or a sign-in: encrypted, with no readable body
// until this device has its key again. `keyRefused` / `keyWait` say what the key request answered.
const lockedRow = (extra = {}) => row({ kind: "task_complete", state: "queued", body: undefined, meta: { task_id: "task-1" },
  protectedBody: { draft_id: "draft-1", revision: 1, nonce_b64: "bm9uY2U=", ciphertext_b64: "Y2lwaGVy" }, enqueuedAt: "2026-12-01T09:30:00Z", ...extra });
test("an outcome whose key the server refused says so and offers Retry and Dismiss", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "failed", keyRefused: true, keyStatus: 404 })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs attention")).toBeInTheDocument();
  expect(screen.getByText(/the task or its saved key no longer exists, so this device cannot open it\. It was not sent/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); expect(retryItem).toHaveBeenCalledWith("saved-command");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test("a refused key after a lost reply never claims the outcome was not sent", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "failed", keyRefused: true, keyStatus: 403, unconfirmedAttempt: true })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/your current access no longer lets this device open it\. An earlier attempt may already have been saved/)).toBeInTheDocument();
  expect(screen.queryByText(/It was not sent/)).not.toBeInTheDocument();
});
test.each([[false], [true]])("an outcome waiting for its key says why it cannot go yet, with no action to press (earlier attempt unanswered: %s)", (unanswered) => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ keyWait: true, keyStatus: 503, ...(unanswered ? { unconfirmedAttempt: true } : {}) })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Waiting to sync")).toBeInTheDocument();
  expect(screen.getByText(/its key could not be fetched yet, so it cannot be sent for now\. It will be tried again/)).toBeInTheDocument();
  // An earlier attempt whose reply was lost may have been saved, so the row never says the outcome was not sent.
  expect(screen.queryByText(/not been sent|was not sent/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
test("an aged outcome that cannot be opened keeps Confirm and Dismiss, with the reason", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "failed", tooOld: true, keyWait: true, keyStatus: null })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs attention: too old to send")).toBeInTheDocument();
  expect(screen.getByText(/its key could not be fetched yet/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Confirm and send" })); expect(confirmAgedCompletion).toHaveBeenCalledWith("saved-command");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test("an aged outcome whose key the server refused offers Dismiss only", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "failed", tooOld: true, keyRefused: true, keyStatus: 403 })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs attention: too old to send")).toBeInTheDocument();
  expect(screen.getByText(/your current access no longer lets this device open it/)).toBeInTheDocument();
  expect(screen.getAllByRole("button").map(button => button.textContent)).toEqual(["Dismiss"]);
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test.each([["queued", "Waiting to sync"], ["held", "Needs review"]])("a %s outcome that has waited a full retry cycle for its key can be dismissed, with a plain warning", (state, label) => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state, keyWait: true, keyStatus: 503, keyOverdue: true })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(label)).toBeInTheDocument();
  expect(screen.getByText(/its key could not be fetched yet, so it cannot be sent for now\. It will be tried again\. If you dismiss it, it will not be sent/)).toBeInTheDocument();
  expect(screen.getAllByRole("button").map(button => button.textContent)).toEqual(["Dismiss"]);
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
test("a held outcome that cannot be opened is not described as a matching record and cannot be acknowledged away", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "held", keyWait: true, keyStatus: null })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs review")).toBeInTheDocument();
  expect(screen.getByText(/its key could not be fetched yet/)).toBeInTheDocument();
  expect(screen.queryByText(/a matching record exists/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
test("a held outcome is not acknowledged away in the moment before its key is fetched", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "held" })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/its details cannot be opened until this device has its key again/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
test("a held outcome whose key the server refused can be retried or dismissed", () => {
  subscribe.mockImplementation(fn => { fn([lockedRow({ state: "held", keyRefused: true, keyStatus: 409 })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/the server would not release its key \(HTTP 409\), so this device cannot open it/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Check saved outcome" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); expect(retryItem).toHaveBeenCalledWith("saved-command");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});

// FF-39-R003: a daily check stored encrypted, after a reload and before its key is back: the row names its kind, and an
// aged one still offers Confirm and send.
test.each([["daily_check", "Daily check"], ["daily_check_amend", "Daily check amendment"]])(
  "a locked %s names its kind and, when too old, waits for the person to confirm it", (kind, label) => {
  const locked = { id: "cw-9", kind, state: "failed", tooOld: true, protectedBody: { ciphertext_b64: "x" },
    meta: { horse_id: "h1" }, enqueuedAt: "2026-12-01T07:00:00.000Z" };
  subscribe.mockImplementation(fn => { fn([locked]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText("Needs attention: too old to send")).toBeInTheDocument();
  expect(screen.getByText(new RegExp(`^${label}`))).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Confirm and send" }));
  expect(confirmAgedCompletion).toHaveBeenCalledWith("cw-9");
});

test("a daily check whose horse key is gone says the horse, not a task", () => {
  const refused = { id: "cw-8", kind: "daily_check", state: "failed", keyRefused: true, keyStatus: 404,
    protectedBody: { ciphertext_b64: "x" }, meta: { horse_id: "h1" } };
  subscribe.mockImplementation(fn => { fn([refused]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/the horse or its saved key no longer exists/)).toBeInTheDocument();
});

// FF-39-R003: an incident report is stored encrypted under its barn's key, with its label inside: until the key is back
// its row names it as its form does.
test("a locked incident report names its kind as its form does", () => {
  const locked = { id: "cw-7", kind: "incident", state: "queued", keyWait: true, protectedBody: { ciphertext_b64: "x" },
    meta: { barn_id: "b1" } };
  subscribe.mockImplementation(fn => { fn([locked]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/^Incident report/)).toBeInTheDocument();
});

test.each([["incident"], ["task_bulk_complete"]])("%s: an entry whose barn key is gone says the barn, not a task", (kind) => {
  const refused = { id: "cw-6", kind, state: "failed", keyRefused: true, keyStatus: 404,
    protectedBody: { ciphertext_b64: "x" }, meta: { barn_id: "b1" } };
  subscribe.mockImplementation(fn => { fn([refused]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/the barn or its saved key no longer exists/)).toBeInTheDocument();
});
