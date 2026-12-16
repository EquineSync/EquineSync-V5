// Admin lists on a narrow screen. Jest cannot measure layout, so these hold the classes that control it;
// what the page does with them is looked at in a browser at 375 and 768 px.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminApprovals from "./AdminApprovals";
import AdminBilling from "./AdminBilling";
import AdminFacilities from "./AdminFacilities";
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
const COUNTS = { warning: 1, final_notice: 0, suspended: 1, restricted: 0 };

const open = async (page, tab) => {
  api.get.mockResolvedValue({ data: { items: [ROW], total: 1, next_cursor: null, stage_counts: COUNTS } });
  await act(async () => { render(<MemoryRouter>{page}</MemoryRouter>); });
  if (tab) await act(async () => { fireEvent.click(screen.getByTestId(`admin-billing-tab-${tab}`)); });
};

it.each([
  ["users", "Users table", <AdminUsers />, "admin-users-table", null],
  ["approvals", "Approvals table", <AdminApprovals />, "admin-approvals-table", null],
  ["subscriptions", "Subscriptions table", <AdminSubscriptions />, "admin-subscriptions-table", null],
  ["support", "Support tickets table", <AdminSupport />, "admin-support-table", null],
  ["facilities", "Facilities table", <AdminFacilities />, "admin-facilities-table", null],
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
