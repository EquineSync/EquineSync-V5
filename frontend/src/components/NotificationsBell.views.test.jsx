// FF-29-R001: All / Unread / Action Needed. Unread is the read marker; Action
// Needed is each record's state in its own domain, read or not.
import React from "react";
import { act, screen, render, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { installArenaNoticeRetry } from "../testSupport/arenaNoticeRetry";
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
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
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

test("a read notification whose record still waits is listed under Action Needed", async () => {
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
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
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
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
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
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
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
  const before = api.get.mock.calls.length;
  await userEvent.click(screen.getByLabelText("Notifications"));                   // close it
  await waitFor(() => expect(api.get.mock.calls.length).toBeGreaterThan(before));
  const after = api.get.mock.calls.slice(before).map(([u]) => String(u)).filter((u) => u.startsWith("/notifications"));
  expect(after).toEqual(["/notifications?limit=25&view=all"]);
});

test("pending service requests show under All and Action Needed, never under Unread", async () => {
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
  await userEvent.click(screen.getByRole("button", { name: "Action Needed" }));
  expect(await screen.findByTestId("pending-requests-section")).toBeInTheDocument();
});

test("an approved arena decision exposes one notice retry through service_decision_notice", async () => {
  useAuth.mockReturnValue({ user: { id: "manager", barn_id: "barn", role: "barn_manager" } });
  const fixture = installArenaNoticeRetry(api, "service_decision_notice", { id: "sr1", type: "arena_use", status: "pending", arena_name: "Indoor" });
  await open();
  const approve = await screen.findByRole("button", { name: "Approve" });
  await waitFor(() => expect(approve).toBeEnabled());
  await userEvent.click(approve);
  expect(await screen.findByText("Request approved. In-app notice: Delivery failed.")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Check notice status" }));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === fixture.receiptPath())).toHaveLength(2));
  const retry = await screen.findByRole("button", { name: "Retry failed notice" });
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]);
  await userEvent.click(retry);
  expect(await screen.findByText("Request approved. In-app notice: Delivered to the requester.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry failed notice" })).not.toBeInTheDocument();

  const [[, decisionBody]] = api.post.mock.calls;
  expect(fixture.receiptPath().endsWith("/approve/" + decisionBody.request_id)).toBe(true);
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command, fixture.receiptPath() + "/retry"]);
  expect(api.get.mock.calls.filter(([url]) => url === fixture.receiptPath())).toHaveLength(3);
});

// With arena notices off, the decision screen looks as it did before the notice panel. The server names no notice
// operation, so no receipt is read; a decision replayed with one from before the switch went off has its read refused.
test.each([["off", 0], ["unreadable", 1]])("with arena notices off, an approved arena decision shows nothing about notices (%s, %i reads)", async (notice, reads) => {
  useAuth.mockReturnValue({ user: { id: "manager", barn_id: "barn", role: "barn_manager" } });
  const fixture = installArenaNoticeRetry(api, "service_decision_notice", { id: "sr1", type: "arena_use", status: "pending", arena_name: "Indoor" }, { notice });
  await open();
  const approve = await screen.findByRole("button", { name: "Approve" });
  await waitFor(() => expect(approve).toBeEnabled());
  await userEvent.click(approve);
  await waitFor(() => expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === "/service-requests").length).toBeGreaterThan(1));
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  expect(api.get.mock.calls.filter(([url]) => url.startsWith("/arena-decision-notices/"))).toHaveLength(reads);
  expect(screen.queryByText(/In-app notice/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Check notice status" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Retry failed notice" })).not.toBeInTheDocument();
  expect(api.post.mock.calls.map(([url]) => url)).toEqual([fixture.command]);
});
