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
  ["barn_plan_left_barn_has_plan", /that barn already has another plan/],
  ["barn_plan_left_account_holds_another", /does not hold this plan as its current one/],
  ["barn_plan_left_barn_has_store_plan", /that barn has a store plan of its own/],
  ["barn_plan_left_barn_has_comp", /that barn has a comp record of its own/],
])("a barn plan left behind (%s) is shown in words, not as its key", async (key, words) => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("left", "warning"), key }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId(`admin-alerts-group-${key}`);
  expect(within(group).getByText(words)).toBeInTheDocument();
  expect(within(group).queryByText(key)).not.toBeInTheDocument();
});

// A Checkout that starts a trial charges nothing, so the alert never says the person "has paid" (#1477's review).
test("a checkout with no plan confirmed is said to be completed, not paid", async () => {
  api.get.mockResolvedValue({ data: { items: [{ ...row("stuck", "critical"), key: "paid_checkout_not_confirmed" }] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-paid_checkout_not_confirmed");
  expect(within(group).getByText(/A person completed checkout and their plan is not confirmed/)).toBeInTheDocument();
  expect(within(group).queryByText(/has paid/)).not.toBeInTheDocument();
});
