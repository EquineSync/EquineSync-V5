import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { SyncHeaderBadge } from "./SyncBadges";
import { subscribe, retryFailed } from "../../lib/writeQueue";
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
