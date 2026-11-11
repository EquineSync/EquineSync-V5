import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OwnerBillingCard from "./OwnerBillingCard";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
const payable = { id: "good", status: "open", total: 100, due_date: "2026-10-14", items: [],
  financial_projection: { version: "invoice-financial-projection-v1", invoice_id: "good", issuer_kind: "facility", issuer_id: "primary", remaining_service_amount_cents: 10000, state: "payable", currency: "USD", collectable: true,
    quote: { proceeds_cents: 10000, buyer_price_cents: 10500, platform_service_fee_cents: 500 } } };

beforeEach(() => { jest.clearAllMocks(); useAuth.mockReturnValue({ user: { id: "payer", barn_id: "primary", role: "horse_owner" } }); api.post.mockResolvedValue({ data: {} }); });
function show(rows) {
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/my-invoices" ? rows : {} }));
  render(<OwnerBillingCard />);
}

test("list and expanded detail keep original charges while showing the authoritative fee-inclusive amount", async () => {
  show([payable]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("$105.00");
  expect(screen.getByTestId("owner-invoice-good")).toHaveTextContent("$105.00 due");
  expect(screen.getByTestId("owner-invoice-good")).toHaveTextContent("Includes $5.00 service fee");
  await userEvent.click(screen.getByTestId("invoice-expand-good"));
  expect(screen.getByTestId("invoice-total-good")).toHaveTextContent("$100");
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["pending_settlement", "returned_payment", "refund_review", "review_required"])("%s is not counted as a payable or zero balance", async (state) => {
  show([payable, { ...payable, id: "held", financial_projection: { ...payable.financial_projection, invoice_id: "held",
    state, currency: "USD", collectable: false, quote: null, collection_hold: "Issuer reconciliation is needed." } }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.getByTestId("owner-balance")).not.toHaveTextContent("$105.00");
  expect(screen.getByTestId("owner-next-due")).toHaveTextContent("—");
  expect(screen.getByTestId("owner-invoice-hold-held")).toHaveTextContent("Issuer reconciliation");
  expect(screen.queryByTestId("owner-invoice-pay-held")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a missing projection does not fall back to adding raw issued totals", async () => {
  show([{ ...payable, financial_projection: undefined }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});

test.each([
  { quote: null }, { invoice_id: "different" }, { version: "unknown" },
  { currency: "EUR" }, { issuer_id: "another-facility" },
  { quote: { proceeds_cents: 10000, buyer_price_cents: 10500.5, platform_service_fee_cents: 500 } },
])("a malformed or mismatched projection is held without a render failure: %j", async (change) => {
  show([{ ...payable, financial_projection: { ...payable.financial_projection, ...change } }]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});

test("same-endpoint context change hides prior amounts immediately and ignores a late previous-account response", async () => {
  let oldResponse;
  api.get.mockImplementation((url) => url === "/billing/my-invoices"
    ? new Promise((resolve) => { oldResponse = resolve; }) : Promise.resolve({ data: {} }));
  const view = render(<OwnerBillingCard />);
  useAuth.mockReturnValue({ user: { id: "other", barn_id: "other-barn", role: "horse_owner" } });
  api.get.mockResolvedValue({ data: [] });
  view.rerender(<OwnerBillingCard />);
  expect(await screen.findByTestId("owner-billing-empty")).toBeInTheDocument();
  await act(async () => { oldResponse({ data: [{ ...payable, sent_at: "2026-10-14" }] }); });
  expect(screen.queryByTestId("owner-invoice-good")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

const partiallyPaid = () => ({ ...payable, total: 695,
  financial_projection: { ...payable.financial_projection, payment_basis: "issuer_reviewed_allocation_ledger",
    issued_amount_cents: 69500, recorded_payment_cents: 10000, recorded_credit_cents: 0,
    recorded_return_cents: 0, recorded_refund_cents: 0, returned_payment_fee_due_cents: 0,
    remaining_service_amount_cents: 59500,
    quote: { proceeds_cents: 59500, platform_service_fee_cents: 2975, buyer_price_cents: 62475 } } });

test("a partial allocation explains the original 695, recorded 100, remaining 595 and fee-inclusive 624.75", async () => {
  show([partiallyPaid()]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("$624.75");
  await userEvent.click(screen.getByTestId("invoice-expand-good"));
  expect(screen.getByTestId("invoice-breakdown-good")).toHaveTextContent("Original invoice total$695");
  const detail = screen.getByTestId("owner-invoice-balance-good");
  expect(detail).toHaveTextContent("Recorded payments$100.00");
  expect(detail).toHaveTextContent("Remaining service amount$595.00");
  expect(detail).toHaveTextContent("Service fee$29.75");
  expect(detail).toHaveTextContent("Amount due including service fee$624.75");
  expect(detail).not.toHaveTextContent("Applied credits");
  expect(api.post).not.toHaveBeenCalled();
});

test("credits, payment returns and refunds stay distinct while a collection hold hides the payment quote", async () => {
  const row = partiallyPaid();
  Object.assign(row.financial_projection, { recorded_payment_cents: 10000, recorded_credit_cents: 2000,
    recorded_return_cents: 4000, recorded_refund_cents: 1000, remaining_service_amount_cents: 61500,
    returned_payment_fee_due_cents: 2500, state: "returned_payment", collectable: false, quote: null,
    collection_hold: "Returned-payment fees require separate reviewed collection." });
  show([row]);
  await userEvent.click(await screen.findByTestId("invoice-expand-good"));
  const detail = screen.getByTestId("owner-invoice-balance-good");
  expect(detail).toHaveTextContent("Recorded payments$100.00");
  expect(detail).toHaveTextContent("Applied credits$20.00");
  expect(detail).toHaveTextContent("Returned payments$40.00");
  expect(detail).toHaveTextContent("Recorded refunds$10.00");
  expect(detail).toHaveTextContent("Returned-payment fee still due$25.00");
  expect(detail).toHaveTextContent("Remaining service amount$615.00");
  expect(detail).not.toHaveTextContent("Amount due including service fee");
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});

test("an inconsistent allocation projection is held without inventing a payment from the balance difference", async () => {
  const row = partiallyPaid(); row.financial_projection.recorded_payment_cents = undefined;
  show([row]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("Needs review");
  await userEvent.click(screen.getByTestId("invoice-expand-good"));
  expect(screen.queryByTestId("owner-invoice-balance-good")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-invoice-pay-good")).not.toBeInTheDocument();
});


test("unknown aging never blocks an otherwise verified payable invoice", async () => {
 show([payable]);
 const row=await screen.findByTestId("owner-invoice-good");
 expect(row).toHaveTextContent("Overdue status unavailable");
 expect(screen.getByTestId("owner-invoice-pay-good")).toBeEnabled();
 expect(row).toHaveTextContent("$105.00 due");
});
test("server due-today classification shows the issuer zone rather than viewer clock aging", async () => {
 show([{...payable,aging_projection:{version:"facility-invoice-aging-v1",basis:"issuance_snapshot",issuer_timezone:"America/Chicago",due_date:payable.due_date,state:"due"}}]);
 const row=await screen.findByTestId("owner-invoice-good");expect(row).toHaveTextContent("Due today · America/Chicago · timezone saved at issuance");expect(row).not.toHaveTextContent("Past due");
});


// FF-34-R001 slice B: a discount reduces the remaining balance; the projection carries it, so the
// balance still adds up and the invoice stays payable.
test("a discounted invoice stays payable and explains its discount", async () => {
  const discounted = partiallyPaid();
  Object.assign(discounted.financial_projection, { recorded_discount_cents: 9500, remaining_service_amount_cents: 50000,
    quote: { proceeds_cents: 50000, platform_service_fee_cents: 2500, buyer_price_cents: 52500 } });
  show([discounted]);
  expect(await screen.findByTestId("owner-balance")).toHaveTextContent("$525.00");
  await userEvent.click(screen.getByTestId("invoice-expand-good"));
  const detail = screen.getByTestId("owner-invoice-balance-good");
  expect(detail).toHaveTextContent("Discounts$95.00");
  expect(detail).toHaveTextContent("Remaining service amount$500.00");
});

test("a projection whose discount does not add up is not offered for payment", async () => {
  const wrong = partiallyPaid();
  Object.assign(wrong.financial_projection, { recorded_discount_cents: 100 });  // remaining was not reduced by it
  show([wrong]);
  await screen.findByTestId("owner-invoice-good");
  expect(screen.queryByTestId("owner-balance")?.textContent || "").not.toContain("$624.75");
});

// Founder, 7 Nov: My Bills follows the server's aging. A past-due invoice stored as open reads "overdue" in the solid
// urgent label; a held one reads "Needs review" and stays critical.
const pastDueAging = { version: "facility-invoice-aging-v1", basis: "issuance_snapshot", issuer_timezone: "America/Chicago", due_date: "2026-10-14", state: "past_due" };
test("a past-due invoice stored as open reads overdue and is urgent, and a held one is not", async () => {
  show([{ ...payable, aging_projection: pastDueAging }, { ...payable, id: "held", aging_projection: pastDueAging, financial_projection: { ...payable.financial_projection, invoice_id: "held",
    state: "review_required", collectable: false, quote: null, collection_hold: "Issuer reconciliation is needed." } }]);
  const urgent = (await screen.findByTestId("owner-invoice-good")).querySelector(".status-label");
  expect(urgent).toHaveTextContent("overdue");
  expect(urgent).toHaveAttribute("data-tone", "urgent");
  const held = screen.getByTestId("owner-invoice-held").querySelector(".status-label");
  expect(held).toHaveTextContent("Needs review");
  expect(held).toHaveAttribute("data-tone", "critical");
});
