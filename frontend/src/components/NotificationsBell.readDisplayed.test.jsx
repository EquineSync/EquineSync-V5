// FF-29-R001: "Mark these read" sends only the unread notifications on screen.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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

const item = (id, read_at = null) => ({ id, read_at, event_type: "owner_request.updated", summary: `Notice ${id}`, occurred_at: "2026-10-27T10:00:00Z" });

beforeEach(() => { jest.clearAllMocks(); activeBarn.clear(); useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner", barn_id: "barn" } }); });

test("marking read sends exactly the shown unread ids, never read-all, and announces the result", async () => {
  // 40 unread in total, but only these three rows were fetched and shown.
  api.get.mockResolvedValue({ data: { unread: 40, items: [item("a"), item("b", "2026-10-26T00:00:00Z"), item("c")] } });
  api.post.mockResolvedValue({ data: { ok: true, marked: 2 } });
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notifications-mark-shown"));
  expect(api.post).toHaveBeenCalledTimes(1);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/notifications/read-displayed");
  expect(body).toEqual({ ids: ["a", "c"] });
  expect(api.post.mock.calls.some(([u]) => u === "/notifications/read-all")).toBe(false);
  await waitFor(() => expect(screen.getByTestId("notifications-read-status")).toHaveTextContent("The notifications shown are marked read."));
});

test("a double activation sends one request, and focus stays inside the panel", async () => {
  api.get.mockResolvedValue({ data: { unread: 2, items: [item("a"), item("b")] } });
  let finish; api.post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  const button = await screen.findByTestId("notifications-mark-shown");
  await userEvent.click(button);
  expect(screen.getByTestId("notifications-read-status")).toHaveFocus();
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: { ok: true, marked: 2 } });
  await waitFor(() => expect(screen.getByTestId("notifications-read-status")).toHaveTextContent("The notifications shown are marked read."));
});

test("an earlier announcement is cleared when the panel is opened again", async () => {
  api.get.mockResolvedValue({ data: { unread: 1, items: [item("a")] } });
  api.post.mockResolvedValue({ data: { ok: true, marked: 1 } });
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  const bell = screen.getByLabelText("Notifications");
  await userEvent.click(bell);
  await userEvent.click(await screen.findByTestId("notifications-mark-shown"));
  await waitFor(() => expect(screen.getByTestId("notifications-read-status")).toHaveTextContent("The notification shown is marked read."));
  await userEvent.click(bell); await userEvent.click(bell);
  expect(screen.getByTestId("notifications-read-status")).toHaveTextContent("");
});

test("unread notices on other pages do not offer a bulk action for an all-read page", async () => {
  api.get.mockResolvedValue({ data: { unread: 12, items: [item("seen", "2026-10-26T00:00:00Z")] } });
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await screen.findByTestId("notification-seen");
  expect(screen.queryByTestId("notifications-mark-shown")).toBeNull();
});

test("unread is stated in text, not by the dot's colour alone", async () => {
  api.get.mockResolvedValue({ data: { unread: 1, items: [item("u"), item("r", "2026-10-26T00:00:00Z")] } });
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  expect(await screen.findByTestId("notification-u")).toHaveTextContent("Unread:");
  expect(screen.getByTestId("notification-r")).not.toHaveTextContent("Unread:");
});

test("a failed mark is announced and nothing claims success", async () => {
  api.get.mockResolvedValue({ data: { unread: 1, items: [item("a")] } });
  api.post.mockRejectedValue(new Error("offline"));
  jest.spyOn(console, "warn").mockImplementation(() => {});
  render(<MemoryRouter><NotificationsBell /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notifications-mark-shown"));
  await waitFor(() => expect(screen.getByTestId("notifications-read-status")).toHaveTextContent("Could not mark these notifications as read."));
  await waitFor(() => expect(screen.getByTestId("notifications-mark-shown")).toHaveFocus());
});
