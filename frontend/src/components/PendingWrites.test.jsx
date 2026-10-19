import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import PendingWrites from "./PendingWrites";
import { subscribe, retryFailed, dismiss, reconcileTurnout } from "../lib/writeQueue";
jest.mock("../lib/writeQueue", () => ({ subscribe: jest.fn(), retryFailed: jest.fn(), dismiss: jest.fn(), reconcileTurnout: jest.fn(), isTurnoutCommand: row => Boolean(row.body?.turnout_source_version || row.meta?.turnout), stateLabel: value => value }));
beforeEach(() => jest.clearAllMocks());
const row = (extra = {}) => ({ id: "saved-command", kind: "task_complete", state: "held", body: { turnout_source_version: "source" }, meta: { label: "Turnout" }, ...extra });
test("uncertain turnout offers exact discovery and retains its original instead of dismissing it", () => {
  subscribe.mockImplementation(fn => { fn([row()]); return () => {}; }); render(<PendingWrites />);
  expect(screen.getByText(/original outcome needs confirmation/)).toBeInTheDocument();
  expect(screen.queryByText(/a matching record exists/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "OK" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check saved outcome" })); expect(reconcileTurnout).toHaveBeenCalledWith("saved-command");
  expect(dismiss).not.toHaveBeenCalled(); expect(retryFailed).not.toHaveBeenCalled();
});
test("a definitively missing turnout receipt exposes the existing explicit retry action", () => {
  subscribe.mockImplementation(fn => { fn([row({ state: "failed", turnoutReceiptMissing: true, error: "No receipt found" })]); return () => {}; }); render(<PendingWrites />);
  fireEvent.click(screen.getByRole("button", { name: "Retry" })); expect(retryFailed).toHaveBeenCalledTimes(1);
});
test("unrelated held conflicts retain their existing review acknowledgement", () => {
  subscribe.mockImplementation(fn => { fn([row({ body: {} })]); return () => {}; }); render(<PendingWrites />);
  expect(screen.queryByRole("button", { name: "Check saved outcome" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "OK" })); expect(dismiss).toHaveBeenCalledWith("saved-command");
});
