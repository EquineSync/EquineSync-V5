// FF-29-R001: All / Unread / Action needed. Unread is the read marker; Action
// needed is each record's state in its own domain, read or not.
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
jest.mock("../hooks/useProtectedDraft",()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
import { api, activeBarn } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";

const item = (id, extra = {}) => ({ id, read_at: null, event_type: "document.requested", summary: `Notice ${id}`,
  occurred_at: "2026-11-01T08:00:00Z", ...extra });
const byView = {
  all: [item("asked", { action_needed: true }), item("done", { action_needed: false }), item("plain", { event_type: "owner_request.updated" })],
  unread: [item("done", { action_needed: false })],
  action: [item("asked", { action_needed: true, read_at: "2026-11-01T09:00:00Z" })],
};

beforeEach(() => {
  jest.clearAllMocks();
  activeBarn.clear();
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", barn_id: "barn" } });
  api.get.mockImplementation((url) => {
    const view = new URL(url, "http://x").searchParams.get("view");
    return Promise.resolve({ data: { unread: 1, items: byView[view] || [] } });
  });
  api.post.mockResolvedValue({ data: { ok: true, marked: 1 } });
});

const open = async () => {
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
};

test("each view asks for its own list, and All is the default", async () => {
  await open();
  expect(screen.getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/notifications?limit=25&view=action", expect.anything()));
  await userEvent.click(screen.getByRole("button", { name: "Unread" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/notifications?limit=25&view=unread", expect.anything()));
  expect(screen.getByRole("button", { name: "Unread" })).toHaveAttribute("aria-pressed", "true");
});

test("Needs action shows only where the record still waits, never on an untracked type", async () => {
  await open();
  expect(await screen.findByTestId("notification-action-asked")).toHaveTextContent("Needs action");
  expect(screen.queryByTestId("notification-action-done")).not.toBeInTheDocument();
  expect(screen.queryByTestId("notification-action-plain")).not.toBeInTheDocument();
});

test("a read notification whose record still waits is listed under Action needed", async () => {
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  expect(await screen.findByTestId("notification-asked")).toBeInTheDocument();
  expect(screen.queryByTestId("notification-done")).not.toBeInTheDocument();
  expect(screen.queryByTestId("notifications-mark-shown")).not.toBeInTheDocument();   // nothing shown is unread
});

test("marking read in a view sends only that view's shown unread ids", async () => {
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Unread" }));
  await userEvent.click(await screen.findByTestId("notifications-mark-shown"));
  expect(api.post).toHaveBeenCalledWith("/notifications/read-displayed", { ids: ["done"] }, expect.anything());
});

test("an empty view says what it means", async () => {
  api.get.mockImplementation(() => Promise.resolve({ data: { unread: 0, items: [] } }));
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  expect(await screen.findByTestId("notifications-empty")).toHaveTextContent("Nothing is waiting on you.");
});

test("a slow reply for an earlier view never lands under the view now shown", async () => {
  let releaseAction;
  api.get.mockImplementation((url) => {
    const view = new URL(url, "http://x").searchParams.get("view");
    if (view === "action") return new Promise((resolve) => { releaseAction = () => resolve({ data: { unread: 1, items: byView.action, view } }); });
    return Promise.resolve({ data: { unread: 1, items: byView[view] || [], view } });
  });
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  expect(screen.getByTestId("notifications-loading")).toBeInTheDocument();      // never a false "nothing waiting"
  await userEvent.click(screen.getByRole("button", { name: "Unread" }));
  expect(await screen.findByTestId("notification-done")).toBeInTheDocument();
  releaseAction();
  await new Promise((r) => setTimeout(r, 0));
  expect(screen.queryByTestId("notification-asked")).not.toBeInTheDocument();   // the Action list did not replace Unread
  await userEvent.click(await screen.findByTestId("notifications-mark-shown"));
  expect(api.post).toHaveBeenCalledWith("/notifications/read-displayed", { ids: ["done"] }, expect.anything());
});

test("closed, the bell asks only for the cheap All view, whatever view was last chosen", async () => {
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  const before = api.get.mock.calls.length;
  await userEvent.click(screen.getByLabelText("Notifications"));                   // close it
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
  const after = api.get.mock.calls.slice(before).map(([u]) => String(u)).filter((u) => u.startsWith("/notifications"));
  expect(after).toEqual(["/notifications?limit=25&view=all"]);
});

test("pending service requests show under All and Action needed, never under Unread", async () => {
  useAuth.mockReturnValue({ user: { id: "m", role: "barn_manager", barn_id: "barn" } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/service-requests")) return Promise.resolve({ data: [{ id: "sr1", status: "pending", type: "extra_ride" }] });
    const view = new URL(url, "http://x").searchParams.get("view");
    return Promise.resolve({ data: { unread: 0, items: byView[view] || [], view } });
  });
  await open();
  expect(await screen.findByTestId("pending-requests-section")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Unread" }));
  await waitFor(() => expect(screen.queryByTestId("pending-requests-section")).not.toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: "Action needed" }));
  expect(await screen.findByTestId("pending-requests-section")).toBeInTheDocument();
});
