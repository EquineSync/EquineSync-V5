import React from "react";
import { render, screen, within } from "@testing-library/react";
import { api } from "../../lib/api";
import AdminAlerts, { mostSevere } from "./AdminAlerts";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (v) => (v ? new Date(v) : null) }));

const row = (ref, severity) => ({
  alert_ref: ref, key: "deleted_owner_payment", severity, facility_id: `barn_${ref}`, count: 1,
  oldest_at: "2026-11-12T10:00:00Z", newest_at: "2026-11-12T10:00:00Z",
});

test("a group's badge is its most severe row, whatever the order", () => {
  expect(mostSevere([row("a", "warning"), row("b", "critical")])).toBe("critical");
  expect(mostSevere([row("a", "info"), row("b", "warning")])).toBe("warning");
  expect(mostSevere([])).toBe("info");
});

test("a deleted account's plan group shows critical, and each row its own severity when they differ", async () => {
  api.get.mockResolvedValue({ data: { items: [row("a", "warning"), row("b", "critical")] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-deleted_owner_payment");
  const header = group.querySelector("header");
  expect(within(header).getByText("critical")).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-a")).getByText("warning")).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-b")).getByText("critical")).toBeInTheDocument();
});

test("a group of one severity shows no per-row badge", async () => {
  api.get.mockResolvedValue({ data: { items: [row("a", "warning"), row("c", "warning")] } });
  render(<AdminAlerts />);
  await screen.findByTestId("admin-alerts-group-deleted_owner_payment");
  expect(within(screen.getByTestId("admin-alerts-row-a")).queryByText("warning")).not.toBeInTheDocument();
});

// The four kinds the server sends for a barn plan a move left behind (backend/core/barn_plan.py, LEFT_ALERT_KEYS).
// Each has words of its own: an alert shown as its raw key tells support nothing.
test.each([
  ["barn_plan_left_barn_has_plan", /that barn had another plan when the move ran\. If this plan is billed, the buyer may be paying for both/],
  ["barn_plan_left_account_holds_another", /did not hold this plan as its current one when the move ran/],
  ["barn_plan_left_barn_has_store_plan", /that barn had a store plan of its own when the move ran/],
  ["barn_plan_left_barn_has_comp", /that barn had a comp record of its own when the move ran/],
])("a barn plan left behind (%s) is shown in words, not as its key", async (key, words) => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("left", "warning"), key }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId(`admin-alerts-group-${key}`);
  expect(within(group).getByText(words)).toBeInTheDocument();
  expect(within(group).queryByText(key)).not.toBeInTheDocument();
});

// What a move found is said as what it found then: nothing reads the barn again while the alert is listed.
test("a barn plan left behind is never said to be what the barn has now", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("left", "warning"), key: "barn_plan_left_barn_has_plan" }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-barn_plan_left_barn_has_plan");
  expect(within(group).getByText(/had another plan when the move ran/)).toBeInTheDocument();
  expect(within(group).queryByText(/already has another plan/)).not.toBeInTheDocument();
});

// Two plans billing one account: support is told, in words, and told that nothing was cancelled for them.
test("two paid plans in force for one account are shown in words", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("two", "critical"), key: "two_paid_plans_in_force", count: 2 }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-two_paid_plans_in_force");
  expect(within(group).getByText(
    "Two or more paid plans are in force for one account and may all be billing. None is cancelled automatically: decide with the customer which to keep",
  )).toBeInTheDocument();
  expect(within(group).queryByText("two_paid_plans_in_force")).not.toBeInTheDocument();
});

// 21g-a: a barn's plan whose buyer's account is deleted keeps billing that person's card. Support reads the steps.
test("a barn plan whose buyer has been deleted is shown in words, with the steps in order", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("gone", "critical"), key: "barn_plan_buyer_deleted", count: 1 }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-barn_plan_buyer_deleted");
  expect(within(group).getByText(
    "A barn's plan is still billing a card entered by a person whose account has been deleted. Nothing is cancelled automatically. In order: ask one of the barn's managers to open Manage in Stripe on the My Membership page of the website and replace the card there, if Stripe's portal offers that (whether it does is a Stripe setting not yet confirmed, item 21x; if it does not, the card cannot be replaced from the app); then change the barn customer's email at Stripe if it is the departed person's. The plan's buyer on record stays the departed person. Critical means the barn has no manager left",
  )).toBeInTheDocument();
  expect(within(group).queryByText("barn_plan_buyer_deleted")).not.toBeInTheDocument();
});

// A Checkout that starts a trial charges nothing, so the alert never says the person "has paid" (#1477's review).
test("a checkout with no plan confirmed is said to be completed, not paid", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("stuck", "critical"), key: "paid_checkout_not_confirmed" }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-paid_checkout_not_confirmed");
  expect(within(group).getByText(/A person completed checkout and their plan is not confirmed/)).toBeInTheDocument();
  expect(within(group).queryByText(/has paid/)).not.toBeInTheDocument();
});

// #960: a debt left on a person's own account holds the barn they created. The alert names the barn that is still
// restricted and, beside it, the account the debt is filed on; a debt on its own barn names one account.
test("a paid barn still restricted names the barn and the account its debt is filed on", async () => {
  api.get.mockResolvedValue({ data: { items: [
    { ...row("moved", "critical"), key: "paid_barn_still_restricted", facility_id: "barn_they_created", debt_account_id: "acct_owner_someone" },
    { ...row("own", "critical"), key: "paid_barn_still_restricted", facility_id: "barn_own", debt_account_id: null },
  ] } });
  render(<AdminAlerts />);
  await screen.findByTestId("admin-alerts-group-paid_barn_still_restricted");
  const moved = screen.getByTestId("admin-alerts-row-moved");
  expect(within(moved).getByText("barn_they_created")).toBeInTheDocument();
  expect(within(moved).getByText(/debt filed on acct_owner_someone/)).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-own")).queryByText(/debt filed on/)).not.toBeInTheDocument();
});

// FF-33-R007 PR 2: a payee whose payout failed after its last paid one. Whether the payee was told depends on how the
// failure was recorded (a backfill tells nobody), so the words don't say so. The row shows the provider or practice it
// opens, or the barn by name.
test("a failed payout is shown in words, with the payee's record", async () => {
  api.get.mockResolvedValue({ data: { items: [
    { ...row("payout-vet", "warning"), key: "provider_payout_failed", count: 2,
      drill_in: { kind: "user", admin_ref: "vet-1" } },
    { ...row("payout-barn", "warning"), key: "provider_payout_failed", facility_id: "barn-1", facility_name: "Oak Hill" },
  ] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-provider_payout_failed");
  expect(within(group).getByText(
    "A payout to a provider, practice or barn failed, and no later payout has been paid. The payee needs to check their payout details",
  )).toBeInTheDocument();
  expect(within(group).queryByText("provider_payout_failed")).not.toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-payout-vet")).getByText(/user · vet-1/)).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-payout-barn")).getByText("Oak Hill")).toBeInTheDocument();
});
