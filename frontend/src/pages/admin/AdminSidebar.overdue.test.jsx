import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import AdminSidebar, { GRANTS_EVENT, overdueReviews } from "./AdminSidebar";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null, set: jest.fn() }, api: { get: jest.fn() } }));

const late = { review_status: "pending", review_due_at: "2026-01-01T00:00:00+00:00" };
const show = (role) => render(<MemoryRouter><AdminSidebar user={{ id: "u", platform_role: role }} /></MemoryRouter>);

beforeEach(() => jest.clearAllMocks());

test("an overdue review shows beside Emergency access, wherever the super admin is", async () => {
  api.get.mockResolvedValue({ data: { items: [late, late, { ...late, review_status: "reviewed" }] } });
  show("super_admin");
  const badge = await screen.findByTestId("admin-nav-emergency-overdue");
  expect(badge).toHaveTextContent("2");
  expect(badge).toHaveAttribute("aria-label", "2 overdue reviews");
});

test("another page in the portal reads it again, and the phone menu carries it too", async () => {
  api.get.mockResolvedValue({ data: { items: [] } });
  let go;
  const Nav = () => { go = useNavigate(); return null; };
  render(<MemoryRouter><Nav /><AdminSidebar user={{ id: "u", platform_role: "super_admin" }} /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  expect(screen.queryByTestId("admin-sidebar-toggle-overdue")).toBeNull();
  api.get.mockResolvedValue({ data: { items: [late] } });
  act(() => go("/admin/portal/users"));
  expect(await screen.findByTestId("admin-sidebar-toggle-overdue")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("admin-sidebar-toggle")).toHaveAttribute("aria-label", "Toggle admin navigation, 1 overdue review");
});

test("the screen's own read clears it, with no route change", async () => {
  api.get.mockResolvedValue({ data: { items: [late] } });
  show("super_admin");
  await screen.findByTestId("admin-nav-emergency-overdue");
  act(() => { window.dispatchEvent(new CustomEvent(GRANTS_EVENT, { detail: [{ ...late, review_status: "reviewed" }] })); });
  expect(screen.queryByTestId("admin-nav-emergency-overdue")).toBeNull();
  expect(api.get).toHaveBeenCalledTimes(1);
});

test("nothing shows when no review is overdue, or the switch is off", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...late, review_due_at: "2099-01-01T00:00:00+00:00" }] } });
  const view = show("super_admin");
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.queryByTestId("admin-nav-emergency-overdue")).toBeNull();
  view.unmount();
  api.get.mockRejectedValue({ response: { status: 404 } });
  show("super_admin");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(screen.queryByTestId("admin-nav-emergency-overdue")).toBeNull();
});

test("another admin never asks for the grants", () => {
  show("platform_admin");
  expect(api.get).not.toHaveBeenCalled();
});

test("a grant counts only while its review is pending and past due", () => {
  const now = new Date("2026-06-01T00:00:00Z");
  expect(overdueReviews([late, { ...late, review_due_at: "2026-07-01T00:00:00Z" }, { ...late, review_status: "not_required" }], now)).toBe(1);
  expect(overdueReviews(undefined)).toBe(0);
});
