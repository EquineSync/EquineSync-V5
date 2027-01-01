import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import CompactBillingCard from "./CompactBillingCard";
import GuardianDashboard from "../features/dashboards/GuardianDashboard";
import OwnerDashboard from "../features/dashboards/OwnerDashboard";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() }, fmtDate: (v) => v }));
jest.mock("./GuardianContactRestrictions", () => () => null);
jest.mock("../features/directory/FindProviderLink", () => () => null);
const payload = (extra = {}) => ({ barn_id: "barn", facility_name: "Test barn", status: "ready", has_invoices: true,
  groups: [{ issuer_name: "Test barn", issuer_kind: "facility", currency: "USD", invoice_count: 2, aging_status: "ready", aging_bases: [{basis: "issuance_snapshot", issuer_timezone: "America/Chicago", as_of_date: "2026-10-16"}],
    amount_due_cents: 12700, service_amount_cents: 12000, platform_fee_cents: 700, overdue_cents: 10500, next_due_date: "2026-10-12" }], ...extra });
const view = () => <MemoryRouter><CompactBillingCard /></MemoryRouter>;
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "payer", barn_id: "barn", role: "horse_owner" }; });

test("compact amount/dates/issuer link to full bills without a viewed or payment mutation", async () => {
  api.get.mockResolvedValue({ data: payload() });
  render(view());
  expect(screen.getByRole("status")).toHaveTextContent("Loading your balance");
  expect(await screen.findByText("$127.00")).toBeInTheDocument();
  expect(screen.getByText("Overdue: $105.00")).toBeInTheDocument();
  expect(screen.getByText("Next due: 2026-10-12")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View Bills" })).toHaveAttribute("href", "/my-bills");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith("/billing/my-summary");
  expect(api.post).not.toHaveBeenCalled();
});

test("error and malformed results never say zero; retry can recover", async () => {
  api.get.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: payload({ groups: [], has_invoices: false }) });
  render(view());
  expect(await screen.findByRole("alert")).toHaveTextContent("balance is unavailable");
  expect(screen.queryByText("No amount due")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByText("No invoices on file")).toBeInTheDocument();
});

test("an old account response never appears in a new context", async () => {
  let finish;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; })).mockResolvedValue({ data: payload({ barn_id: "other", groups: [], has_invoices: true }) });
  const { rerender } = render(view());
  mockUser = { id: "second", barn_id: "other", role: "parent" };
  rerender(view());
  expect(await screen.findByText("No amount due")).toBeInTheDocument();
  await act(async () => finish({ data: payload() }));
  expect(screen.queryByText("$127.00")).not.toBeInTheDocument();
});

test.each(["rider", "trainer", "groom"])("%s does not inherit payer access", (role) => {
  mockUser.role = role;
  render(view());
  expect(screen.queryByTestId("compact-billing-card")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test.each(["minor_13_to_17", "under_13", "unknown"])("%s hides financial data and makes no request", (minor_status) => {
  mockUser.minor_status = minor_status;
  render(view());
  expect(screen.queryByTestId("compact-billing-card")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("reconciliation state retains a bills link without inventing a balance", async () => {
  api.get.mockResolvedValue({ data: payload({ status: "review_required", groups: [] }) });
  render(view());
  expect(await screen.findByText(/Some bills need review/)).toBeInTheDocument();
  expect(screen.queryByText("No amount due")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "View Bills" })).toBeInTheDocument();
});

test("removing current financial authority clears already displayed content immediately", async () => {
  api.get.mockResolvedValue({ data: payload() });
  const { rerender } = render(view());
  await screen.findByText("$127.00");
  mockUser = { ...mockUser, minor_status: "unknown" };
  rerender(view());
  expect(screen.queryByText("$127.00")).not.toBeInTheDocument();
});


test("mixed staff with current personal authority uses only the personal summary", async () => {
  mockUser = { ...mockUser, role: "barn_manager", minor_status: "adult", billing_capabilities: { my_bills: true, manage_invoices: true } };
  api.get.mockResolvedValue({ data: payload() });
  render(view());
  await screen.findByText("$127.00");
  expect(api.get.mock.calls.map((call) => call[0])).toEqual(["/billing/my-summary"]);
  expect(screen.getByRole("link", { name: "View Bills" })).toHaveAttribute("href", "/my-bills");
});


test("unknown aging keeps the verified amount due without implying zero overdue", async () => {
  const data = payload(); Object.assign(data.groups[0], { overdue_cents: null, aging_status: "unavailable", aging_review_count: 2, aging_bases: [] });
  api.get.mockResolvedValue({ data }); render(view());
  expect(await screen.findByText("$127.00")).toBeVisible();
  expect(screen.getByText(/Overdue status unavailable for 2/)).toBeVisible();
  expect(screen.queryByText(/Overdue: /)).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/billing/my-summary");
});

test("the guardian home distinguishes denied Billing from a populated balance", async () => {
  mockUser = { ...mockUser, role: "parent", minor_status: "adult" };
  let readSummary = () => Promise.reject({ response: { status: 403, data: { detail: "Private refusal detail" } } });
  api.get.mockImplementation((path) => {
    if (path === "/billing/my-summary") return readSummary();
    if (path === "/trainer-authority/capabilities") return Promise.resolve({ data: { enabled: false } });
    if (path === "/emergency-care-clause/to-approve") return Promise.resolve({ data: { to_approve: [] } });
    throw new Error(`Unexpected read: ${path}`);
  });
  const home = () => render(<MemoryRouter initialEntries={["/dashboard/guardian"]}>
    <Routes><Route path="/dashboard/guardian" element={<GuardianDashboard />} /></Routes>
  </MemoryRouter>);

  const refused = home();
  expect(screen.getByRole("heading", { name: "Guardian Dashboard" })).toBeVisible();
  const denied = within(screen.getByTestId("compact-billing-card"));
  expect(await denied.findByRole("alert")).toHaveTextContent("Billing is not available on this account.");
  expect(denied.queryByText(/Private refusal detail|No invoices on file|No amount due/)).not.toBeInTheDocument();
  expect(denied.queryByRole("button", { name: "Try Again" })).not.toBeInTheDocument();
  expect(denied.queryByRole("link", { name: "View Bills" })).not.toBeInTheDocument();
  refused.unmount();

  readSummary = () => Promise.resolve({ data: payload() });
  home();
  const allowed = within(screen.getByTestId("compact-billing-card"));
  expect(await allowed.findByText("$127.00")).toBeVisible();
  expect(allowed.getByRole("link", { name: "View Bills" })).toHaveAttribute("href", "/my-bills");
  expect(allowed.queryByRole("alert")).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([path]) => path === "/billing/my-summary")).toHaveLength(2);
  expect(api.post).not.toHaveBeenCalled();
});

test("the horse owner home recovers Billing from a failed summary read", async () => {
  mockUser = { ...mockUser, minor_status: "adult" };
  const readSummary = jest.fn()
    .mockRejectedValueOnce({ response: { status: 503, data: { detail: "Private outage detail" } } })
    .mockResolvedValueOnce({ data: payload() });
  api.get.mockImplementation((path) => {
    if (path === "/billing/my-summary") return readSummary();
    if (path === "/trainer-authority/capabilities") return Promise.resolve({ data: { enabled: false } });
    if (path === "/emergency-care-clause/to-approve") return Promise.resolve({ data: { to_approve: [] } });
    throw new Error(`Unexpected read: ${path}`);
  });
  render(<MemoryRouter initialEntries={["/dashboard/owner"]}>
    <Routes><Route path="/dashboard/owner" element={<OwnerDashboard />} /></Routes>
  </MemoryRouter>);

  expect(screen.getByRole("heading", { name: "Horse Owner Dashboard" })).toBeVisible();
  const billing = within(screen.getByTestId("compact-billing-card"));
  expect(await billing.findByRole("alert")).toHaveTextContent("Your balance is unavailable.");
  expect(billing.queryByText(/Private outage detail|No invoices on file|No amount due|Test barn|Amount due|\$127\.00/)).not.toBeInTheDocument();
  expect(readSummary).toHaveBeenCalledTimes(1);

  fireEvent.click(billing.getByRole("button", { name: "Try Again" }));
  expect(await billing.findByText("$127.00")).toBeVisible();
  expect(billing.getByRole("link", { name: "View Bills" })).toHaveAttribute("href", "/my-bills");
  expect(billing.queryByRole("alert")).not.toBeInTheDocument();
  expect(readSummary).toHaveBeenCalledTimes(2);
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});
