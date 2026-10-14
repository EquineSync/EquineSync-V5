// A notification is a door: clicking the row opens its related page.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Routes, Route, useLocation } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
jest.mock("../hooks/useProtectedDraft",()=>()=>({ready:true,preserve:jest.fn(async()=>true),complete:jest.fn(async()=>true),guardLeave:action=>action()}));
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import NotificationsBell from "./NotificationsBell";

function LocationProof() { const location = useLocation(); return <div data-testid="target-location">{location.pathname}{location.search}</div>; }

test("a previously stored general billing notice still opens its exact invoice without resending it", async () => {
  jest.clearAllMocks();
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner" } });
  api.get.mockResolvedValue({ data: { unread: 1, items: [{ id: "old-invoice-notice", event_type: "barn_invoice.sent", event_id: "inv_opaque",
    summary: "Invoice is ready", link: "/my-bills", occurred_at: "2026-10-14T10:00:00Z" }] } });
  api.post.mockResolvedValue({ data: { ok: true } });
  render(<MemoryRouter initialEntries={["/dashboard"]}><NotificationsBell /><LocationProof /></MemoryRouter>);
  await userEvent.click(screen.getByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notification-old-invoice-notice"));
  expect(screen.getByTestId("target-location")).toHaveTextContent("/my-bills?invoice_id=inv_opaque");
  expect(api.post.mock.calls.every(([url]) => url === "/notifications/old-invoice-notice/read")).toBe(true);
});

test("clicking a notification marks it read and opens its page", async () => {
  useAuth.mockReturnValue({ user: { id: "o", role: "horse_owner" } });
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url.startsWith("/notifications") ? { unread: 1, items: [{
      id: "n1", summary: "Approved: Morning feed · Valencia", occurred_at: "2026-10-09T12:00:00Z", read_at: null,
      event_type: "community_help.report_approved", link: "/community-help", link_label: "Open community help" }] }
    : [] }));
  api.post.mockResolvedValue({ data: { ok: true } });

  render(
    <MemoryRouter initialEntries={["/dashboard"]}>
      <Routes>
        <Route path="*" element={<><NotificationsBell /><div data-testid="where">home</div></>} />
        <Route path="/community-help" element={<div data-testid="where">community help page</div>} />
      </Routes>
    </MemoryRouter>,
  );

  await userEvent.click(await screen.findByLabelText("Notifications"));
  await userEvent.click(await screen.findByTestId("notification-n1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/notifications/n1/read",{},expect.objectContaining({_expectedUser:"o"})));
  expect(await screen.findByTestId("where")).toHaveTextContent("community help page");
});
