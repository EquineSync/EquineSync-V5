// FF-37-R009 PR A (#1701 item 10; a live fix, Q31): the Financial Dashboard is in the menu of each financial role.
// The page has been live at /financial-dashboard for admin, barn owner and barn manager (App.js permits it to
// ROLE_GROUPS.financial) with no menu linking to it. The lead (24 Nov): it "counts as built only when the link is on a
// screen for each financial role". So: the item, in each financial role's own menu section; never for a minor account
// (the page refuses one) or any other role; the menu and the route admit the same roles; and on screen, the rendered
// sidebar shows the link by name and following it opens the page.
import React from "react";
import fs from "fs";
import path from "path";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import Sidebar from "../components/Sidebar";
import FinancialDashboard from "../pages/FinancialDashboard";
import { FINANCIAL_DASHBOARD_ROUTE, getRoleNavigation } from "./roleNavigation";
import { ROLE_GROUPS } from "./permissions";
import { activeBarn, api } from "./api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("./api", () => ({ ...jest.requireActual("./api"), api: { get: jest.fn(() => Promise.resolve({ data: [] })) } }));
jest.mock("../components/ProfileMenu", () => () => <button>Profile</button>);
jest.mock("../components/Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const PATH = "/financial-dashboard";   // the address App.js serves the page at (checked below), not the menu's constant
const LABEL = "Financial Dashboard";
// Each financial role's menu, the section the item sits in, and the entry it follows there.
const PLACES = {
  admin: { section: "Business", after: "/billing" },
  barn_manager: { section: "Operations", after: "/billing" },
  barn_owner: { section: "Facility", after: "/reports" },
};
const OTHER_ROLES = ["trainer", "groom", "working_student", "horse_owner", "rider", "parent", "service_provider",
  "veterinarian", "farrier"];
const adult = (role, extra = {}) => ({ id: `actor-${role}`, role, barn_id: "barn-a", minor_status: "adult", ...extra });
const entries = (user) => getRoleNavigation(user).flatMap((section) => section.items.map((item) => ({ ...item, section: section.label })));
const financial = (user) => entries(user).filter((item) => item.to === PATH);

const REPORT = { status: "ready", as_of_date: "2026-10-15", profit_loss_available: false, invoice_rows: [], expense_rows: [],
  groups: [{ currency: "USD", aging_status: "ready", aging_bases: [], issued_service_amount_cents: 18000,
    remaining_service_amount_cents: 6000, overdue_service_amount_cents: 0, recorded_payment_cents: 12000,
    recorded_credit_cents: 0, recorded_refund_cents: 0, recorded_return_cents: 0, returned_payment_fee_due_cents: 0,
    expense_amount_cents: 7000 }] };
// The sidebar's own reads get a list; the page's three reads get the financial report and its two record lists.
const answer = async (path) => ({ data: path === "/reports/backlog-dashboard" ? { financial: REPORT }
  : path.startsWith("/feature-modules/") ? { records: [] } : [] });

beforeEach(() => { api.get.mockImplementation(answer); window.localStorage.clear(); activeBarn.clear(); });

test.each(Object.entries(PLACES))("%s has Financial Dashboard in its own menu section", (role, { section, after }) => {
  expect(financial(adult(role))).toEqual([expect.objectContaining({ label: LABEL, to: PATH, section })]);
  const items = getRoleNavigation(adult(role)).find((group) => group.label === section).items.map((item) => item.to);
  expect(items[items.indexOf(after) + 1]).toBe(PATH);
});

test.each(Object.keys(PLACES))("a minor %s has no Financial Dashboard, as the page refuses one", (role) => {
  for (const minor_status of ["minor_13_to_17", "under_13"]) {
    expect(financial(adult(role, { minor_status }))).toEqual([]);
  }
  // A stale capability or platform label adds nothing back, working in a chosen barn (so the barn role's menu, the one
  // with the item, is what is filtered; with no barn chosen a platform label shows the platform menu instead).
  activeBarn.set("barn-a");
  try {
    const stale = adult(role, { minor_status: "minor_13_to_17", platform_role: "super_admin",
      billing_capabilities: { manage_invoices: true } });
    expect(entries(stale).some((item) => item.section === PLACES[role].section)).toBe(true);
    expect(financial(stale)).toEqual([]);
  } finally {
    activeBarn.clear();
  }
});

test.each(OTHER_ROLES)("%s has no Financial Dashboard", (role) => {
  expect(financial(adult(role))).toEqual([]);
  expect(financial(adult(role, { billing_capabilities: { manage_invoices: true, my_bills: true } }))).toEqual([]);
});

test("a platform admin sees it only while working in a chosen barn, under that barn role's menu", () => {
  const platform = { id: "p", role: "admin", platform_role: "super_admin", minor_status: "adult", barn_id: "barn-a" };
  activeBarn.clear();
  expect(financial(platform)).toEqual([]);
  activeBarn.set("barn-a");
  try {
    expect(financial(platform)).toEqual([expect.objectContaining({ label: LABEL, section: "Business" })]);
  } finally {
    activeBarn.clear();
  }
});

test("the menu shows the link to exactly the roles the route admits", () => {
  expect(FINANCIAL_DASHBOARD_ROUTE).toBe(PATH);
  const roles = [...Object.keys(PLACES), ...OTHER_ROLES];
  expect(roles.filter((role) => financial(adult(role)).length).sort()).toEqual([...ROLE_GROUPS.financial].sort());
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  expect(app).toMatch(/<Route path="\/financial-dashboard" element=\{permit\(<FinancialDashboard \/>, ROLE_GROUPS\.financial\)\} \/>/);
});

test.each(Object.keys(PLACES))("on screen, %s's sidebar shows Financial Dashboard and it opens the page, figures and all",
  async (role) => {
    mockActor = adult(role);
    render(<MemoryRouter initialEntries={["/somewhere-unlisted"]}>
      <Sidebar />
      <Routes><Route path={PATH} element={<FinancialDashboard />} /><Route path="*" element={null} /></Routes>
    </MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: new RegExp(`^${PLACES[role].section}`) }));
    const link = screen.getByRole("link", { name: LABEL });
    expect(link).toHaveAttribute("href", PATH);
    await userEvent.click(link);
    // The real page, past its own check for this role: its heading, and the report's figures rather than "unavailable".
    expect(await screen.findByTestId("finance-USD-remaining_service_amount_cents")).toHaveTextContent("$60.00");
    expect(screen.getByRole("heading", { name: "Financial Dashboard" })).toBeInTheDocument();
    expect(screen.queryByText(/unavailable in this account/)).toBeNull();
    expect(api.get).toHaveBeenCalledWith("/reports/backlog-dashboard",
      expect.objectContaining({ _expectedUser: `actor-${role}`, _expectedBarn: "barn-a" }));
  });

test("a minor manager's sidebar has no Financial Dashboard link at all", async () => {
  mockActor = adult("barn_manager", { minor_status: "minor_13_to_17" });
  render(<MemoryRouter initialEntries={["/somewhere-unlisted"]}><Sidebar /></MemoryRouter>);
  await waitFor(() => expect(screen.getAllByRole("link", { hidden: true }).length).toBeGreaterThan(0));
  expect(screen.queryByRole("link", { name: LABEL, hidden: true })).toBeNull();
  expect(document.querySelector(`a[href="${PATH}"]`)).toBeNull();
});
