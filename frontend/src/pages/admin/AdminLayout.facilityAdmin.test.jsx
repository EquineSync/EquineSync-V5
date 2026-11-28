// FF-01-R008 / FF-01-AC008, on the screen: "Morgan is facility administrator without platform role. Open Settings
// and attempt platform deep link. Facility settings available; platform request denied without platform records or
// counts." A facility-admin label is never platform access: the barn role "admin" with no platform_role.
// (The server side is backend/tests/test_ff01_r008_separate_administration.py.)
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser;
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), interceptors: { response: { use: jest.fn(() => 7), eject: jest.fn() } } },
  parseDate: (iso) => new Date(iso),
  activeBarn: { get: () => null, set: jest.fn() },
}));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, loading: false, logout: jest.fn() }) }));
jest.mock("./AdminSidebar", () => () => <nav data-testid="platform-sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="platform-topbar" />);
jest.mock("../../components/MfaCard", () => () => <div data-testid="mfa-card" />);
import { api } from "../../lib/api";
import AdminLayout from "./AdminLayout";
import { getRoleNavigation } from "../../lib/roleNavigation";

const morgan = { id: "morgan", full_name: "Morgan Lee", email: "morgan@cedar.test", role: "admin", barn_id: "cedar",
  barns: [{ barn_id: "cedar", name: "Cedar Barn", role: "admin", home: true, active: true }] };

beforeEach(() => { jest.clearAllMocks(); mockUser = morgan; api.get.mockResolvedValue({ data: {} }); });

test("AC008: a facility admin's platform deep link shows the forbidden page and asks the server for nothing", async () => {
  const fetchSpy = jest.spyOn(globalThis, "fetch").mockImplementation(() => Promise.reject(new Error("no request expected")));
  try {
    render(<MemoryRouter initialEntries={["/admin/portal/users"]}><AdminLayout /></MemoryRouter>);
    expect(screen.getByTestId("admin-forbidden")).toBeInTheDocument();
    // The refusal is said in words, with a way back to her own workspace.
    expect(screen.getByRole("heading", { name: "Platform admin access required." })).toBeVisible();
    expect(screen.getByTestId("admin-forbidden-back")).toHaveTextContent("Back to EquineSync");
    expect(screen.queryByTestId("admin-layout-shell")).not.toBeInTheDocument();
    expect(screen.queryByTestId("platform-sidebar")).not.toBeInTheDocument();
    expect(screen.queryByTestId("platform-topbar")).not.toBeInTheDocument();
    // Let effects and microtasks settle: still no platform request of any kind, so no record or count can arrive.
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(api.get).not.toHaveBeenCalled();
    expect(api.post).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId("admin-forbidden").textContent).not.toMatch(/\d/);
  } finally { fetchSpy.mockRestore(); }
});

test("AC008: the facility admin's menu has Facility Settings and no platform destination", () => {
  const items = getRoleNavigation(morgan).flatMap((section) => section.items || []);
  expect(items).toEqual(expect.arrayContaining([expect.objectContaining({ to: "/settings", label: "Facility Settings" })]));
  expect(items.filter((item) => item.to.startsWith("/admin"))).toEqual([]);
  const sections = getRoleNavigation(morgan).map((section) => section.label);
  expect(sections).not.toContain("Platform");
});

test("with a platform role, the same person gets the platform menu, so the difference is the platform role alone", () => {
  const items = getRoleNavigation({ ...morgan, platform_role: "platform_admin" }).flatMap((section) => section.items || []);
  expect(items.some((item) => item.to.startsWith("/admin/portal"))).toBe(true);
});
