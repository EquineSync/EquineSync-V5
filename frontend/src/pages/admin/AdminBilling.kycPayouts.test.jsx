// FD-2026-09-19-01: the KYC & payouts tab shows each account's payout
// summary, flags a failed first payout, and lists one account's payouts.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn(), post: jest.fn() } }));

import { api } from "../../lib/api";
import AdminBilling from "./AdminBilling";

const roster = { items: [
  { kind: "individual", id: "u1", full_name: "Casey Vet", email: "casey@example.test", role: "veterinarian", status: "eligible",
    payouts: { count: 2, counts_by_status: { failed: 1, paid: 1 }, first_payout_failed: true, any_failed: true,
      first: { id: "po_1", status: "failed", amount_cents: 2463, currency: "usd", arrival_date: "2026-09-22T00:00:00+00:00" },
      last: { id: "po_2", status: "paid", amount_cents: 1000, currency: "usd" } } },
  { kind: "individual", id: "u2", full_name: "Sam Shoes", role: "farrier", status: "not_started",
    payouts: { count: 0, counts_by_status: {}, first: null, last: null, first_payout_failed: false, any_failed: false } },
] };
const detail = { id: "u1", full_name: "Casey Vet", status: "eligible",
  payout_summary: { first_payout_failed: true },
  payouts: [
    { id: "po_2", status: "paid", amount_cents: 1000, currency: "usd", arrival_date: "2026-09-24T00:00:00+00:00", automatic: true, destination_label: "bank_account ****6789" },
    { id: "po_1", status: "failed", amount_cents: 2463, currency: "usd", failure_code: "account_closed", failure_message: "The bank account has been closed." },
  ] };

beforeEach(() => {
  api.get.mockImplementation((url) => {
    if (url === "/admin/billing/kyc/accounts") return Promise.resolve({ data: roster });
    if (url === "/admin/billing/kyc/accounts/individual/u1") return Promise.resolve({ data: detail });
    return Promise.resolve({ data: { items: [], total: 0, next_cursor: null } });
  });
});

test("the roster shows payout summaries and flags the failed first payout", async () => {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  const row = await screen.findByTestId("admin-billing-kyc-row-u1");
  expect(row).toHaveAttribute("data-first-payout-failed", "true");
  expect(row).toHaveTextContent("failed · 24.63 USD · 2026-09-22");
  expect(screen.getByTestId("admin-billing-kyc-row-u2")).toHaveTextContent("none yet");
  expect(screen.getByTestId("admin-billing-kyc-status-u1")).toHaveTextContent("eligible");
});

test("opening an account lists its payouts with failure reasons and no bank detail beyond the label", async () => {
  render(<AdminBilling />);
  await userEvent.click(screen.getByTestId("admin-billing-tab-kyc"));
  await userEvent.click(await screen.findByTestId("admin-billing-kyc-open-u1"));
  expect(await screen.findByTestId("admin-billing-kyc-tripwire")).toHaveTextContent("first payout failed");
  expect(screen.getByTestId("admin-billing-payout-po_1")).toHaveTextContent("account_closed · The bank account has been closed.");
  expect(screen.getByTestId("admin-billing-payout-po_2")).toHaveTextContent("bank_account ****6789");
  expect(api.get).toHaveBeenCalledWith("/admin/billing/kyc/accounts/individual/u1");
});
