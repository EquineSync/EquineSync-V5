// FF-39-R001 (a): the bell's service-request decision editor runs for every decider, so its private-recovery line
// ("Preparing private recovery…", then "Private recovery ready") sat above every manager's, admin's and trainer's notices with nothing typed or held. It
// shows only when it says something about the person's own decision: a draft saved or restored, an action held, a lock,
// an error, or the decline form open.
import React from "react";
import { screen, render, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
let mockRecovery;
jest.mock("../hooks/useProtectedDraft", () => () => ({ ready: true, ...mockRecovery,
  preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (action) => action() }));
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";

let pending;
beforeEach(() => {
  jest.clearAllMocks();
  activeBarn.clear();
  pending = [];
  useAuth.mockReturnValue({ user: { id: "m", role: "barn_manager", barn_id: "barn" } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/service-requests")) return Promise.resolve({ data: pending });
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "v1" } });
    return Promise.resolve({ data: { unread: 0, items: [{ id: "n1", read_at: null, event_type: "owner_request.updated",
      summary: "Notice n1", occurred_at: "2026-12-19T08:00:00Z" }] } });
  });
});

const openBell = async () => {
  const view = render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  expect(await screen.findByText("Notice n1")).toBeInTheDocument();
  return view;
};

test.each(["preparing", "ready"])("a decider with nothing typed or held sees no recovery line (%s), and a saved draft still shows", async (idle) => {
  mockRecovery = { status: idle, restored: false };
  const first = await openBell();
  expect(screen.queryByTestId("operational-recovery-status")).not.toBeInTheDocument();
  expect(screen.queryByText("Private recovery ready")).not.toBeInTheDocument();
  first.unmount();

  mockRecovery = { status: "account", restored: true };
  await openBell();
  expect(screen.getByTestId("private-recovery-status")).toHaveTextContent("Private draft saved to your account · Saved input restored");
});

test("opening the decline form shows the line, as every other form does", async () => {
  mockRecovery = { status: "ready", restored: false };
  pending = [{ id: "sr1", status: "pending", type: "extra_ride" }];
  await openBell();
  expect(screen.queryByTestId("operational-recovery-status")).not.toBeInTheDocument();
  const decline = await screen.findByRole("button", { name: "Decline" });
  await waitFor(() => expect(decline).toBeEnabled());
  await userEvent.click(decline);
  expect(await screen.findByTestId("private-recovery-status")).toHaveTextContent("Private recovery ready");
});

// Each recovery clause on its own: a removed clause hides the line while the person has something of their own at stake.
test.each([
  ["a draft saved to the account", { status: "account" }],
  ["a copy kept on this device", { status: "device" }],
  ["a restored draft", { status: "ready", restored: true }],
  ["retained copies to review", { status: "ready", retainedCopies: true }],
  ["copies opened for review", { status: "ready", conflicts: [{ id: "c1", label: "Saved copy", value: { reason: "Not today" } }] }],
  ["a recovery error", { status: "ready", error: "The draft could not be saved." }],
])("%s shows the line with the decline form closed", async (_, recovery) => {
  mockRecovery = recovery;
  await openBell();
  expect(screen.getByTestId("operational-recovery-status")).toBeInTheDocument();
});
