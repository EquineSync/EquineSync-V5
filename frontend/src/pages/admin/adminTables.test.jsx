// Admin lists on a narrow screen. Jest cannot measure layout, so these hold the classes that control it;
// what the page does with them is looked at in a browser at 375 and 768 px.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminApprovals from "./AdminApprovals";
import AdminBilling from "./AdminBilling";
import AdminFacilities from "./AdminFacilities";
import AdminHorses from "./AdminHorses";
import AdminSubscriptionHealth from "./AdminSubscriptionHealth";
import AdminSubscriptions from "./AdminSubscriptions";
import AdminSupport from "./AdminSupport";
import AdminUsers from "./AdminUsers";
import { contrastOnPages } from "./adminContrast.test.fixture";
import { api } from "../../lib/api";

const mockUser = { id: "admin-1", role: "admin", platform_role: "super_admin" };
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../hooks/useOperationalRecovery", () => {
  const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
  return { useOperationalContext: () => mockContext };
});
jest.mock("../../components/OperationalProofPanel", () => () => null);
jest.mock("../../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null },
  parseDate: (v) => new Date(v), fmtDate: (v) => String(v),
}));

const AT = "2026-12-13T07:00:00Z";
const ROW = { id: "row-1", admin_ref: "ref_1", name: "Example Barn", facility_name: "Example Barn", created_at: AT };
// Each tab's dates, all in December 2026 in any time zone.
const DATES = { payments: { period_start: "2026-12-02T12:00:00Z", period_end: "2026-12-30T12:00:00Z", due_date: "2026-12-15T12:00:00Z" },
  events: { event_created_at: "2026-12-15T12:00:00Z" },
  dunning: { dunning_started_at: "2026-12-02T12:00:00Z", dunning_last_transition_at: "2026-12-15T12:00:00Z" } };
const COUNTS = { warning: 1, final_notice: 0, suspended: 1, restricted: 0 };

// Any class that could hide an element at some width.
const HIDES = /(^|[\s:])!?(hidden|invisible|collapse|(not-)?sr-only|opacity-\S+|table-cell)(?=\s|$)/;

const open = async (page, tab) => {
  api.get.mockResolvedValue({ data: { items: [{ ...ROW, ...DATES[tab] }], total: 1, next_cursor: null, stage_counts: COUNTS } });
  await act(async () => { render(<MemoryRouter>{page}</MemoryRouter>); });
  if (tab) await act(async () => { fireEvent.click(screen.getByTestId(`admin-billing-tab-${tab}`)); });
};

it.each([
  ["users", "Users table", <AdminUsers />, "admin-users-table", null],
  ["approvals", "Approvals table", <AdminApprovals />, "admin-approvals-table", null],
  ["subscriptions", "Subscriptions table", <AdminSubscriptions />, "admin-subscriptions-table", null],
  ["support", "Support tickets table", <AdminSupport />, "admin-support-table", null],
  ["facilities", "Facilities table", <AdminFacilities />, "admin-facilities-table", null],
  ["horses", "Horses table", <AdminHorses />, "admin-horses-table", null],
  ["payments", "Payments table", <AdminBilling />, "admin-billing-payments-table", "payments"],
  ["webhook events", "Webhook events table", <AdminBilling />, "admin-billing-events-table", "events"],
  ["dunning", "Dunning table", <AdminBilling />, "admin-billing-dunning-table", "dunning"],
])("the %s table scrolls sideways inside its card, by keyboard too", async (_, label, page, id, tab) => {
  await open(page, tab);
  const scroll = (await screen.findByTestId(id)).parentElement;
  expect(scroll).toHaveClass("overflow-x-auto");
  expect(screen.getByRole("region", { name: label })).toBe(scroll);
  expect(scroll).toHaveAttribute("tabindex", "0");
  expect(scroll).toHaveClass("focus-visible:outline-2", "focus-visible:-outline-offset-2");
  // Only the table scrolls: what follows it in the card stays in view.
  expect(scroll.children).toHaveLength(1);
});

// Rows on these three tabs open nothing, so a column that is not drawn at some width is nowhere else.
it.each([
  ["payments", "admin-billing-payments-table", ["Facility", "Amount", "Status", "Period", "Due", "Failures"]],
  ["events", "admin-billing-events-table", ["Event type", "Facility", "Status", "Retries", "Created"]],
  ["dunning", "admin-billing-dunning-table", ["Facility", "Stage", "Started", "Last transition", "Reinstatement fee"]],
])("every column of the Billing %s table is drawn at every width", async (tab, id, names) => {
  await open(<AdminBilling />, tab);
  const table = within(await screen.findByTestId(id));
  const headers = table.getAllByRole("columnheader");
  const cells = table.getAllByRole("cell");
  expect(headers.map((th) => th.textContent)).toEqual(names);
  expect(cells).toHaveLength(names.length);
  [...headers, ...cells].forEach((el) =>
    expect(el.className).not.toMatch(HIDES));
});

// A table squeezes a column to its longest word before it scrolls, which would stack a date four lines high.
it.each([["payments", 3], ["events", 1], ["dunning", 2]])("each date in the Billing %s table stays on one line", async (tab, count) => {
  await open(<AdminBilling />, tab);
  const dates = screen.getAllByText(/^Dec \d+, 2026/);
  expect(dates).toHaveLength(count);
  dates.forEach((el) => expect(el).toHaveClass("whitespace-nowrap"));
});

// Cards stand in for this table below 768 px, and they leave Created to the horse's drawer.
it("the Horses table shows when a horse was added wherever the table itself shows", async () => {
  await open(<AdminHorses />);
  const table = within(await screen.findByTestId("admin-horses-table"));
  const at = table.getAllByRole("columnheader").findIndex((th) => th.textContent === "Created");
  expect(table.getAllByRole("cell")[at]).toHaveClass("whitespace-nowrap");
  [table.getAllByRole("columnheader")[at], table.getAllByRole("cell")[at]].forEach((el) =>
    expect(el.className).not.toMatch(HIDES));
});

it("a horse's drawer shows when it was added, at any width", async () => {
  await open(<AdminHorses />);
  api.get.mockResolvedValue({ data: { horse: { id: "row-1", name: "Biscuit", created_at: "2026-08-15T12:00:00Z" }, ledger_summary: {} } });
  await act(async () => { fireEvent.click(screen.getByTestId("admin-horses-card-row-1")); });
  const line = within(screen.getByTestId("admin-horse-drawer-identity")).getByText("Created:").parentElement;
  expect(line).toHaveTextContent(/^Created: Aug \d+, 2026/);
  expect(line.className).not.toMatch(HIDES);
});

it("the Horses scroll area is not a keyboard stop below 768 px, where cards replace the table", async () => {
  await open(<AdminHorses />);
  const scroll = screen.getByRole("region", { name: "Horses table" });
  expect(scroll.parentElement).toHaveClass("hidden", "md:block");
  expect(scroll.parentElement).not.toContainElement(screen.getByTestId("admin-horses-mobile-cards"));
});

it("one account's payouts scroll inside their card too", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/individual/u1")
    ? { id: "u1", full_name: "Casey Vet", status: "eligible", payouts: [{ id: "po_1", status: "paid", amount_cents: 1000, currency: "usd" }] }
    : { items: [{ kind: "individual", id: "u1", full_name: "Casey Vet", role: "veterinarian", status: "eligible",
      payouts: { count: 1, counts_by_status: { paid: 1 }, first: null, last: null } }], total: 1, next_cursor: null } }));
  await act(async () => { render(<MemoryRouter><AdminBilling /></MemoryRouter>); });
  await act(async () => { fireEvent.click(screen.getByTestId("admin-billing-tab-kyc")); });
  await act(async () => { fireEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1")); });
  const scroll = screen.getByRole("region", { name: "Account payouts table" });
  expect(scroll).toHaveClass("overflow-x-auto");
  expect(scroll).toHaveAttribute("tabindex", "0");
  expect(scroll.children).toHaveLength(1);
  expect(scroll.firstElementChild.tagName).toBe("TABLE");
  expect(scroll).toContainElement(screen.getByTestId("admin-billing-payout-po_1"));
});

it("the Billing tabs go onto a second line instead of off the screen", async () => {
  await open(<AdminBilling />);
  const tabs = screen.getByTestId("admin-billing-tabs");
  expect(tabs).toContainElement(screen.getByText("KYC & payouts"));
  expect(tabs).toHaveClass("flex-wrap");
});

// A pill's small label takes its colours from the pill, so the two are measured as one.
const labelContrast = (pill) => contrastOnPages(`${pill.className} ${pill.firstElementChild.className}`);

it.each([["warn", "warning"], ["muted", "final-notice"], ["danger", "suspended"]])(
  "a dunning stage's label meets the contrast rule when it is %s", async (_, stage) => {
    await open(<AdminBilling />, "dunning");
    expect(labelContrast(await screen.findByTestId(`admin-dunning-stage-${stage}`))).toBeGreaterThanOrEqual(4.5);
  });

it("a subscription count's label meets the contrast rule in every tone", () => {
  render(<AdminSubscriptionHealth loading={false} error={null} data={{
    status_counts: { active: 3, trialing: 1, past_due: 2, canceled: 0, incomplete: 0 },
    provider_counts: {}, webhook_health: { failed_last_24h: 1, stuck_in_retry: 1 } }} />);
  const pills = [...document.querySelectorAll("[data-tone]")];
  expect([...new Set(pills.map((pill) => pill.dataset.tone))].sort()).toEqual(["danger", "default", "muted", "warn"]);
  pills.forEach((pill) => expect(labelContrast(pill)).toBeGreaterThanOrEqual(4.5));
});
