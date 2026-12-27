// FF-01-R006: an Admin Portal page that throws while rendering says so inside the portal; its menu and top bar stay, and
// another page opens as usual. AppShell.pageGuard.test.jsx covers the guard's own behaviour.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), interceptors: { response: { use: jest.fn(() => 7), eject: jest.fn() } } },
  parseDate: (iso) => new Date(iso),
  activeBarn: { get: () => null, set: jest.fn() },
}));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ loading: false, logout: jest.fn(),
  user: { id: "platform", full_name: "Synthetic Admin", role: "admin", platform_role: "platform_admin" } }) }));
jest.mock("./AdminSidebar", () => () => <nav data-testid="platform-sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="platform-topbar" />);
jest.mock("../../components/MfaCard", () => () => <div data-testid="mfa-card" />);
import { api } from "../../lib/api";
import AdminLayout from "./AdminLayout";

const Broken = () => <p>{{ code: "synthetic-code", message: "Synthetic server words" }}</p>;
let logged;
beforeEach(() => { jest.clearAllMocks(); api.get.mockResolvedValue({ data: {} }); logged = jest.spyOn(console, "error").mockImplementation(() => {}); });
afterEach(() => { logged.mockRestore(); });

test("a portal page that throws leaves the portal's menu and top bar, and another page opens", async () => {
  const caught = [];
  await act(async () => {
    render(
      <MemoryRouter initialEntries={["/admin/portal/users"]}>
        <Link to="/admin/portal/alerts">Alerts</Link>
        <Routes><Route path="/admin/portal" element={<AdminLayout />}>
          <Route path="users" element={<Broken />} />
          <Route path="alerts" element={<h1>Alerts page</h1>} />
        </Route></Routes>
      </MemoryRouter>, { onCaughtError: (error) => caught.push(error) });
  });
  const content = within(screen.getByTestId("admin-content"));
  expect(content.getByRole("alert")).toHaveTextContent("This page could not be shown. Try again, or open another page from the menu.");
  expect(content.getByTestId("page-problem").textContent).toBe("This page could not be shown. Try again, or open another page from the menu.Try Again");
  expect(screen.getByTestId("platform-sidebar")).toBeInTheDocument();
  expect(screen.getByTestId("platform-topbar")).toBeInTheDocument();
  expect(caught).toHaveLength(1);
  fireEvent.click(screen.getByRole("link", { name: "Alerts" }));
  expect(content.getByRole("heading", { name: "Alerts page" })).toBeInTheDocument();
  expect(screen.queryByTestId("page-problem")).not.toBeInTheDocument();
});
