import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import PendingWrites from "./PendingWrites";
import { subscribe, retryItem, dismiss, reconcileTurnout, SYNCED_TTL_MS } from "../lib/writeQueue";
jest.mock("../lib/writeQueue", () => {
  const actual = jest.requireActual("../lib/writeQueue");
  return { subscribe: jest.fn(), retryItem: jest.fn(), dismiss: jest.fn(), reconcileTurnout: jest.fn(), isTurnoutCommand: row => Boolean(row.body?.turnout_source_version || row.meta?.turnout), isRetryEligible: actual.isRetryEligible, stateLabel: actual.stateLabel, SYNCED_TTL_MS: actual.SYNCED_TTL_MS };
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
