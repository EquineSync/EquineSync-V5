import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SyncHeaderBadge } from "./SyncBadges";
import { subscribe, retryFailed, SYNCED_TTL_MS } from "../../lib/writeQueue";
jest.mock("../../lib/writeQueue", () => {
  const actual = jest.requireActual("../../lib/writeQueue");
  return { ...actual, subscribe: jest.fn(), retryFailed: jest.fn(), retryItem: jest.fn(), dismiss: jest.fn() };
});
const feed = (rows) => subscribe.mockImplementation(fn => { fn(rows); return () => {}; });
beforeEach(() => jest.clearAllMocks());

test("the indicator opens the item list from the keyboard-reachable toggle", () => {
  feed([{ id: "a", kind: "incident", state: "queued", body: {}, meta: { label: "Incident report" }, enqueuedAt: "2026-10-25T09:00:00Z" }]);
  render(<SyncHeaderBadge />);
  const toggle = screen.getByTestId("sync-header-toggle");
  expect(toggle.tagName).toBe("BUTTON"); expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByTestId("sync-header-items-list")).toHaveTextContent("Incident report");
});

test("a refusal by current authority never offers Retry now", () => {
  feed([{ id: "d", kind: "daily_check", state: "failed", errorStatus: 403, authorityDenied: true, body: {}, meta: {} }]);
  render(<SyncHeaderBadge />);
  expect(screen.getByTestId("sync-header-toggle")).toHaveTextContent("1 needs attention");
  expect(screen.queryByTestId("sync-retry-now")).not.toBeInTheDocument();
});

test("an ended session offers Retry now", () => {
  feed([{ id: "s", kind: "incident", state: "failed", errorStatus: 401, body: {}, meta: {} }]);
  render(<SyncHeaderBadge />);
  fireEvent.click(screen.getByTestId("sync-retry-now")); expect(retryFailed).toHaveBeenCalledTimes(1);
});

// A stored task outcome after a reload: encrypted, and waiting for its key (`keyWait`) or refused it (`keyRefused`).
const lockedTask = (extra) => ({ id: "t", kind: "task_complete", state: "queued", meta: { task_id: "task-1" },
  protectedBody: { draft_id: "draft-1", revision: 1, nonce_b64: "bm9uY2U=", ciphertext_b64: "Y2lwaGVy" }, enqueuedAt: "2026-12-01T09:30:00Z", ...extra });
test("an outcome waiting for its key offers Retry now, the only way to ask for the key before its next try", () => {
  feed([lockedTask({ keyWait: true, keyStatus: 503 })]);
  render(<SyncHeaderBadge />);
  expect(screen.getByTestId("sync-header-toggle")).toHaveTextContent("Waiting to sync 1");
  fireEvent.click(screen.getByTestId("sync-retry-now")); expect(retryFailed).toHaveBeenCalledTimes(1);
});

test.each([
  ["an outcome waiting for a connection", lockedTask({ body: { client_completion_id: "t" } })],
  ["a held outcome waiting for its key", lockedTask({ state: "held", keyWait: true, keyStatus: null })],
  ["an aged outcome waiting for its key", lockedTask({ state: "failed", tooOld: true, keyWait: true, keyStatus: null })],
])("%s does not offer Retry now", (_what, item) => {
  feed([item]);
  render(<SyncHeaderBadge />);
  expect(screen.queryByTestId("sync-retry-now")).not.toBeInTheDocument();
});

test("a saved item never holds the badge up or adds to its count", () => {
  const saved = { id: "ok", kind: "incident", state: "synced", syncedAt: new Date().toISOString(), body: {}, meta: {} };
  feed([saved]);
  const { unmount } = render(<SyncHeaderBadge />);
  expect(screen.queryByTestId("sync-header-badge")).not.toBeInTheDocument();
  unmount();
  feed([saved, { id: "w", kind: "incident", state: "queued", body: {}, meta: {} }]);
  render(<SyncHeaderBadge />);
  expect(screen.getByTestId("sync-header-toggle")).toHaveTextContent("Waiting to sync 1");
});


test.each([
  ["task_complete", "Evening feed"],
  ["task_skip", "task skip"],
])("keyboard users can reopen the last %s receipt until it expires", async (kind, label) => {
  jest.useFakeTimers();
  try {
    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
    const listeners = new Set();
    const task = { id: "task", kind, state: "queued", meta: kind === "task_skip" ? { task_id: "task-1" } : { label } };
    let rows = [task];
    subscribe.mockImplementation(fn => {
      listeners.add(fn);
      fn(rows);
      return () => listeners.delete(fn);
    });
    render(<><SyncHeaderBadge /><button type="button">Next action</button></>);
    await user.tab();
    const toggle = screen.getByRole("button", { name: "Waiting to sync 1" });
    expect(toggle).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(toggle).toHaveAttribute("aria-expanded", "true");

    act(() => {
      rows = [{ ...task, state: "synced", syncedAt: new Date().toISOString() }];
      listeners.forEach(update => update(rows));
    });
    expect(screen.getByRole("button", { name: "Saved to EquineSync" })).toBe(toggle);
    expect(toggle).toHaveFocus();
    expect(screen.getByTestId("sync-header-items-list")).toHaveTextContent(label);
    await user.keyboard("{Escape}");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(toggle).toHaveFocus();
    await user.keyboard(" ");
    const list = screen.getByTestId("sync-header-items-list");
    expect(list).toHaveTextContent("Saved to EquineSync");
    expect(within(list).queryByRole("button")).not.toBeInTheDocument();

    const remaining = Date.parse(rows[0].syncedAt) + SYNCED_TTL_MS - Date.now();
    act(() => jest.advanceTimersByTime(remaining - 1));
    expect(toggle).toHaveFocus();
    expect(list).toBeInTheDocument();
    act(() => jest.advanceTimersByTime(1));
    expect(toggle).not.toBeInTheDocument();
    expect(list).not.toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Task sync" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Next action" })).toHaveFocus();
  } finally {
    jest.useRealTimers();
  }
});

test("the panel offers per-item Retry only for a retryable failure", async () => {
  const user = userEvent.setup();
  feed([
    { id: "retry", kind: "task_complete", state: "failed", errorStatus: 401 },
    { id: "refused", kind: "task_complete", state: "failed", errorStatus: 403, authorityDenied: true },
  ]);
  render(<SyncHeaderBadge />);
  await user.tab();
  await user.keyboard("{Enter}");
  const [retry, refused] = screen.getAllByTestId("sync-header-items-list-failed");
  expect(within(retry).getByRole("button", { name: "Retry" })).toBeInTheDocument();
  expect(refused).toHaveTextContent("your current access refused it");
  expect(within(refused).queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
});

test("focus returns to the toggle when a row action disappears while the panel stays open", async () => {
  const user = userEvent.setup();
  const failed = { id: "retry", kind: "task_complete", state: "failed", errorStatus: 401 };
  const pending = { id: "pending", kind: "task_complete", state: "queued" };
  let publish;
  subscribe.mockImplementation((update) => {
    publish = update;
    update([failed, pending]);
    return () => {};
  });

  render(<SyncHeaderBadge />);
  const toggle = screen.getByTestId("sync-header-toggle");
  await user.tab();
  expect(toggle).toHaveFocus();
  await user.keyboard("{Enter}");
  const list = screen.getByTestId("sync-header-items-list");
  await user.tab();
  expect(screen.getByRole("button", { name: "Retry now" })).toHaveFocus();
  await user.tab();
  const retry = within(list).getByRole("button", { name: "Retry" });
  expect(retry).toHaveFocus();

  act(() => publish([pending]));
  expect(retry).not.toBeInTheDocument();
  expect(list).toBeInTheDocument();
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(toggle).toHaveAccessibleName("Waiting to sync 1");
  expect(toggle).toHaveFocus();
});
