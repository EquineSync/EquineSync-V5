import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn() },
}));

beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockResolvedValue({ data: {} });
});

test.each(["network", "malformed"])("%s failure leaves the balance unknown and supports recovery", async (failure) => {
  let invoiceRequests = 0;
  api.get.mockImplementation((url) => {
    if (url !== "/billing/my-invoices") return Promise.resolve({ data: { rails: [{ rail: "card" }] } });
    invoiceRequests += 1;
    if (invoiceRequests === 1) return failure === "network"
      ? Promise.reject(new Error("Unavailable"))
      : Promise.resolve({ data: { detail: "Unavailable" } });
    return Promise.resolve({ data: [{ id: "recover-1", financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "recover-1", issuer_kind: "facility", issuer_id: "primary", remaining_service_amount_cents: 67000, state: "payable", collectable: true, currency: "USD", quote: { proceeds_cents: 67000, buyer_price_cents: 70350, platform_service_fee_cents: 3350 } }, total: 670, status: "open", due_date: "2026-11-01", items: [] }] });
  });
  render(<OwnerBillingCard />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your balance is unavailable");
  expect(screen.queryByTestId("owner-billing-empty")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-balance")).not.toBeInTheDocument();
  expect(screen.queryByText(/settled up/)).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("$703.50");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a successful empty response shows no invoices without asserting every account is settled", async () => {
  api.get.mockResolvedValue({ data: [] });
  render(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-billing-empty")).toHaveTextContent("No invoices on file.");
  expect(screen.queryByText(/settled up/)).not.toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("an old account request cannot mark invoices viewed after its component unmounts", async () => {
  let finish;
  api.get.mockImplementation((url) => url === "/billing/my-invoices"
    ? new Promise((resolve) => { finish = resolve; })
    : Promise.resolve({ data: {} }));
  const { unmount } = render(<OwnerBillingCard />);
  unmount();
  finish({ data: [{ id: "old-account", sent_at: "2026-10-13" }] });
  await Promise.resolve();
  expect(api.post).not.toHaveBeenCalled();
});
