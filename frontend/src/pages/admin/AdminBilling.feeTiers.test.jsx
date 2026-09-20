// G1 close-out A5: the fee-tier tab reads the schedule and roster, refuses
// to assign without a reason, and writes through the audited endpoint.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const schedule = {
  standard_bps: 150, max_fee_cents: 4000, ordinary_max_bps: 200, default_tier: "standard",
  tiers: [
    { tier: "free", bps: 0, requires_override: false },
    { tier: "standard", bps: 150, requires_override: false },
    { tier: "pro", bps: 100, requires_override: false },
    { tier: "enterprise", bps: null, requires_override: true, override_min_bps: 25, override_max_bps: 200 },
  ],
};
const roster = { items: [
  { kind: "individual", user_id: "u1", full_name: "Casey Farrier", email: "casey@example.test", role: "farrier", status: "eligible" },
  { kind: "practice", id: "p1", full_name: "Group Practice", status: "eligible" },
] };
const current = { user_id: "u1", role: "farrier", full_name: "Casey Farrier", tier: "standard", assigned: false, override_bps: null, effective_bps: 150 };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/fee-tiers") return Promise.resolve({ data: schedule });
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/providers/u1/fee-tier") return Promise.resolve({ data: current });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
  api.put.mockReset();
});

async function openTierForm() {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-tiers"));
  const select = await screen.findByTestId("admin-billing-fee-tier-select");
  await waitFor(() => expect(select.querySelectorAll("option").length).toBeGreaterThan(1));
  await userEvent.selectOptions(select, "u1");
  await screen.findByTestId("admin-billing-fee-tier-form");
}

test("the roster shows individuals only and the form shows the current assignment", async () => {
  await openTierForm();
  const options = Array.from(screen.getByTestId("admin-billing-fee-tier-select").querySelectorAll("option")).map((o) => o.textContent);
  expect(options.some((t) => t.includes("Casey Farrier"))).toBe(true);
  expect(options.some((t) => t.includes("Group Practice"))).toBe(false);
  expect(screen.getByTestId("admin-billing-fee-tier-form")).toHaveTextContent(/current tier standard \(150 bps\)/);
  expect(screen.getByTestId("admin-billing-fee-tier-form")).toHaveTextContent(/default, never assigned/);
});

test("assigning without a reason is refused before any request", async () => {
  await openTierForm();
  await userEvent.click(screen.getByTestId("admin-billing-fee-tier-assign"));
  expect(await screen.findByTestId("admin-billing-fee-tier-error")).toHaveTextContent(/give a reason/i);
  expect(api.put).not.toHaveBeenCalled();
});

test("a tier change with a reason is sent to the audited endpoint; override only for enterprise", async () => {
  api.put.mockResolvedValue({ data: { ok: true, current: { ...current, tier: "pro", effective_bps: 100, assigned: true } } });
  await openTierForm();
  await userEvent.selectOptions(screen.getByTestId("admin-billing-fee-tier-tier"), "pro");
  expect(screen.getByTestId("admin-billing-fee-tier-override")).toBeDisabled();
  await userEvent.type(screen.getByTestId("admin-billing-fee-tier-reason"), "Negotiated at onboarding");
  await userEvent.click(screen.getByTestId("admin-billing-fee-tier-assign"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/admin/billing/providers/u1/fee-tier", {
    tier: "pro", reason: "Negotiated at onboarding", override_bps: null,
  }));
  expect(await screen.findByTestId("admin-billing-fee-tier-message")).toHaveTextContent(/Assigned pro \(100 bps\)/);
});

test("enterprise enables the negotiated basis points and sends them", async () => {
  api.put.mockResolvedValue({ data: { ok: true, current: { ...current, tier: "enterprise", override_bps: 75, effective_bps: 75, assigned: true } } });
  await openTierForm();
  await userEvent.selectOptions(screen.getByTestId("admin-billing-fee-tier-tier"), "enterprise");
  const override = screen.getByTestId("admin-billing-fee-tier-override");
  expect(override).toBeEnabled();
  await userEvent.type(override, "75");
  await userEvent.type(screen.getByTestId("admin-billing-fee-tier-reason"), "Enterprise contract");
  await userEvent.click(screen.getByTestId("admin-billing-fee-tier-assign"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/admin/billing/providers/u1/fee-tier", {
    tier: "enterprise", reason: "Enterprise contract", override_bps: 75,
  }));
});
