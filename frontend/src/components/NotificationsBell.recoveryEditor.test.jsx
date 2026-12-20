// FF-39-R001 (a): the editor's own states show the bell's recovery line with nothing typed and the decline form
// closed: a lock (which turns the draft off, so its status is inactive), an action held for confirmation, and an
// editor error. Each is the only reason the line shows here.
import React from "react";
import { screen, render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
let mockEditor;
jest.mock("../hooks/useWorkspaceEditor", () => () => mockEditor);
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";

const idle = { recovery: { status: "inactive" }, locked: false, pending: null, error: "", disabled: false, busy: false,
  sourceError: "", execute: jest.fn(), check: jest.fn(), withdraw: jest.fn(), canWithdraw: false, guardLeave: (action) => action() };

beforeEach(() => {
  jest.clearAllMocks();
  activeBarn.clear();
  useAuth.mockReturnValue({ user: { id: "m", role: "barn_manager", barn_id: "barn" } });
  api.get.mockImplementation((url) => Promise.resolve({ data: url.startsWith("/service-requests") ? []
    : { unread: 0, items: [{ id: "n1", read_at: null, event_type: "owner_request.updated", summary: "Notice n1", occurred_at: "2026-12-19T08:00:00Z" }] } }));
});

const openBell = async () => {
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  expect(await screen.findByText("Notice n1")).toBeInTheDocument();
};

test("an idle editor with its draft off shows no line", async () => {
  mockEditor = idle;
  await openBell();
  expect(screen.queryByTestId("operational-recovery-status")).not.toBeInTheDocument();
});

test.each([
  ["a lock", { locked: true }, "Sign in again and reopen this form to continue."],
  ["an action held for confirmation", { pending: { action: "decline" } }, "The outcome of this action needs confirmation."],
  ["an editor error", { error: "That decision could not be sent." }, "That decision could not be sent."],
])("%s shows the line on its own", async (_, state, text) => {
  mockEditor = { ...idle, ...state };
  await openBell();
  expect(screen.getByTestId("operational-recovery-status")).toHaveTextContent(text);
});
