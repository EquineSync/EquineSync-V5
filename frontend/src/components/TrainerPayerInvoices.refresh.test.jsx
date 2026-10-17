import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import TrainerPayerInvoices from "./TrainerPayerInvoices";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";

let mockUser, mockBarn;
jest.mock("../lib/api", () => ({ activeBarn: { get: () => mockBarn }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
// Use the real lifecycle scope to exercise invalidation rather than mock it away.
const list = "/billing/trainer-invoices";
const row = { id: "invoice", owner_id: "payer", invoice_number: "November", total: 100, currency: "USD",
  status: "open", items: [], financial_projection: {
    settlement_status: "processing",
    remaining_service_amount_cents: 10000, collectable: false, collection_hold: "Payment needs confirmation. Do not submit another payment.",
  } };
const paid = { ...row, status: "paid",
  financial_projection: { settlement_status: "settled", remaining_service_amount_cents: 0, collectable: false, collection_hold: null } };
const response = value => ({ data: value });
const flush = () => act(async () => {});
const advance = () => act(async () => { jest.advanceTimersByTime(5000); });
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };
const view = (checkingPayment = true) => <TrainerPayerInvoices checkingPayment={checkingPayment} />;
const reads = () => api.get.mock.calls.filter(([path]) => path === list);

beforeEach(() => {
  jest.useFakeTimers(); jest.clearAllMocks();
  mockUser = { id: "payer", barn_id: "barn", role: "horse_owner", minor_status: "adult" }; mockBarn = "barn";
  api.get.mockResolvedValue(response([row]));
});
afterEach(() => { cleanup(); jest.clearAllTimers(); jest.useRealTimers(); });

test("manual Refresh status updates pending balance and status together using GET only", async () => {
  api.get.mockResolvedValueOnce(response([row])).mockResolvedValueOnce(response([paid]));
  render(view(false)); await flush();
  expect(screen.getByText("Remaining service amount: 100.00")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh status" })); await flush();
  expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument();
  expect(screen.getByText("Remaining service amount: 0.00")).toBeInTheDocument();
  expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});

test("checking return rechecks pending then paid and stops without posting", async () => {
  api.get.mockResolvedValueOnce(response([row])).mockResolvedValueOnce(response([row])).mockResolvedValue(response([paid]));
  render(view()); await flush();
  expect(screen.getByText("Checking for bill updates.")).toBeInTheDocument();
  await advance(); expect(screen.getByText(/USD 100.00 · open/)).toBeInTheDocument();
  await advance(); expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument();
  await advance(); await advance();
  expect(reads()).toHaveLength(3);
  reads().forEach(([, config]) => expect(config).toMatchObject({ _expectedUser: "payer", _expectedBarn: "barn" }));
  expect(api.post).not.toHaveBeenCalled();
});

test("ordinary page load never starts automatic return reads", async () => {
  render(view(false)); await flush(); await advance(); await advance();
  expect(reads()).toHaveLength(1); expect(api.post).not.toHaveBeenCalled();
});

test("six automatic checks have a hard ceiling; manual refresh does not reset it", async () => {
  render(view()); await flush();
  for (let i = 0; i < 9; i += 1) await advance();
  expect(reads()).toHaveLength(7); expect(screen.getByText(/Automatic checks have stopped/)).toBeInTheDocument();
  expect(screen.getByText(/USD 100.00 · open/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh status" })); await flush(); await advance();
  expect(reads()).toHaveLength(8); expect(api.post).not.toHaveBeenCalled();
});

test.each([paid, { ...row, financial_projection: { ...row.financial_projection, settlement_status: "returned" } }, { ...row, status: "void" }, null])("terminal or absent invoices do not schedule checks: %p", async terminal => {
  api.get.mockResolvedValue(response(terminal ? [terminal] : [])); render(view()); await flush(); await advance();
  expect(reads()).toHaveLength(1); expect(api.post).not.toHaveBeenCalled();
});

test.each(["settled", "returned", "failed", "expired"])("actual payer projection stops checks after %s without a top-level settlement field", async settlement => {
  // list_invoices exposes settlement only inside the financial projection for payers.
  const terminal = { ...row, financial_projection: { ...row.financial_projection, settlement_status: settlement } };
  expect(terminal).not.toHaveProperty("settlement_status");
  api.get.mockResolvedValueOnce(response([row])).mockResolvedValue(response([terminal]));
  render(view()); await flush(); await advance();
  expect(reads()).toHaveLength(2);
  expect(screen.queryByText(/Checking for bill updates/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Automatic checks have stopped/)).not.toBeInTheDocument();
  await advance(); await advance();
  expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});

test("failed recheck stops automatically and never infers paid; explicit refresh can recover", async () => {
  api.get.mockResolvedValueOnce(response([row])).mockRejectedValueOnce(new Error("offline")).mockResolvedValue(response([paid]));
  render(view()); await flush(); await advance();
  expect(screen.getByRole("alert")).toHaveTextContent("Check again before making another payment");
  expect(screen.queryByText(/USD 100.00 · paid/)).not.toBeInTheDocument();
  await advance(); expect(reads()).toHaveLength(2);
  fireEvent.click(screen.getByRole("button", { name: "Refresh status" })); await flush();
  expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test.each(["actor", "barn"])("late pending response cannot cross a changed %s scope", async kind => {
  const old = deferred(); api.get.mockResolvedValueOnce(response([row])).mockImplementationOnce(() => old.promise).mockResolvedValue(response([]));
  const { rerender } = render(view()); await flush(); await advance();
  if (kind === "actor") mockUser = { ...mockUser, id: "other" }; else mockBarn = "other-barn";
  rerender(view()); await flush();
  await act(async () => old.resolve(response([paid]))); await advance();
  expect(screen.queryByText("Invoice November")).not.toBeInTheDocument(); expect(reads()).toHaveLength(3);
  expect(reads()[2][1]).toMatchObject({ _expectedUser: kind === "actor" ? "other" : "payer", _expectedBarn: kind === "barn" ? "other-barn" : "barn" });
  expect(api.post).not.toHaveBeenCalled();
});

test("unmount cancels a scheduled read and fences an already in-flight read", async () => {
  const next = deferred(); api.get.mockResolvedValueOnce(response([row])).mockImplementationOnce(() => next.promise);
  const { unmount } = render(view()); await flush(); await advance(); unmount();
  await act(async () => next.resolve(response([row]))); await advance(); expect(reads()).toHaveLength(2);
  api.get.mockResolvedValue(response([row])); const second = render(view()); await flush(); second.unmount(); await advance();
  expect(reads()).toHaveLength(3); expect(api.post).not.toHaveBeenCalled();
});

test("forced identity expiry fences in-flight output and stops timer", async () => {
  const next = deferred(); api.get.mockResolvedValueOnce(response([row])).mockImplementationOnce(() => next.promise);
  render(view()); await flush(); await advance(); await act(async () => sealRecovery());
  await act(async () => next.resolve(response([paid]))); await advance();
  expect(screen.queryByText("Invoice November")).not.toBeInTheDocument(); expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});

test("manual and automatic status reads cannot overlap", async () => {
  const next = deferred(); api.get.mockResolvedValueOnce(response([row])).mockImplementationOnce(() => next.promise);
  render(view()); await flush(); const button = screen.getByRole("button", { name: "Refresh status" });
  fireEvent.click(button); fireEvent.click(button); await advance(); expect(reads()).toHaveLength(2);
  expect(button).toBeDisabled(); expect(screen.getByRole("button", { name: "Review payment" })).toBeDisabled();
  await act(async () => next.resolve(response([paid]))); await advance(); expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});

test("payment preview in flight pauses polling; refreshed invoice discards old payable preview", async () => {
  const next = deferred(); let listReads = 0;
  api.get.mockImplementation(path => path === list ? Promise.resolve(response(++listReads === 1 ? [row] : [paid])) : next.promise);
  render(view()); await flush(); fireEvent.click(screen.getByRole("button", { name: "Review payment" }));
  expect(screen.getByRole("button", { name: "Refresh status" })).toBeDisabled(); await advance(); expect(reads()).toHaveLength(1);
  await act(async () => next.resolve(response({ collectable: true, payment_options: { rails: [{ rail: "card", label: "Card" }] }, financial_projection: { quote: { buyer_price_cents: 10700 } } })));
  expect(screen.getByRole("button", { name: "Continue to secure payment" })).toBeInTheDocument();
  await advance(); expect(screen.queryByRole("button", { name: "Continue to secure payment" })).not.toBeInTheDocument();
  expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test("changing return mode fences an old list response rather than reviving its checks", async () => {
  const old = deferred(); api.get.mockImplementationOnce(() => old.promise).mockResolvedValue(response([paid]));
  const { rerender } = render(view()); rerender(view(false)); await flush();
  await act(async () => old.resolve(response([row]))); await advance();
  expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument(); expect(reads()).toHaveLength(2);
});

test("an old account's payment preview cannot reappear after the scope changes", async () => {
  const old = deferred();
  api.get.mockImplementation(path => path === list ? Promise.resolve(response(mockUser.id === "payer" ? [row] : [])) : old.promise);
  const { rerender } = render(view()); await flush(); fireEvent.click(screen.getByRole("button", { name: "Review payment" }));
  mockUser = { ...mockUser, id: "other" }; rerender(view()); await flush();
  await act(async () => old.resolve(response({ collectable: true, financial_projection: { quote: { buyer_price_cents: 10700 } } })));
  await advance(); expect(screen.queryByRole("button", { name: "Continue to secure payment" })).not.toBeInTheDocument();
  expect(screen.queryByText("Invoice November")).not.toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});

test("revoked list access clears previous rows and never automatically retries", async () => {
  api.get.mockResolvedValueOnce(response([row])).mockRejectedValue({ response: { status: 403 } });
  render(view()); await flush(); await advance(); await advance();
  expect(screen.queryByText("Invoice November")).not.toBeInTheDocument(); expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});

test("refresh never repeats an explicitly submitted checkout or interrupts its pending response", async () => {
  const checkout = deferred(); api.post.mockImplementation(() => checkout.promise);
  api.get.mockImplementation(path => Promise.resolve(response(path === list ? [row] : {
    collectable: true, payment_options: { rails: [{ rail: "card", label: "Card" }] }, financial_projection: { quote: { buyer_price_cents: 10700 } },
  })));
  render(view()); await flush(); fireEvent.click(screen.getByRole("button", { name: "Review payment" })); await flush();
  fireEvent.click(screen.getByRole("button", { name: "Continue to secure payment" }));
  await advance(); await advance(); expect(reads()).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Refresh status" })).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => checkout.resolve(response({})));
  for (let i = 0; i < 7; i += 1) await advance();
  expect(api.post).toHaveBeenCalledTimes(1); expect(reads()).toHaveLength(7);
});


// Ordinary unpaid/expired bills are payable records, not proof of a payment attempt.
const ordinaryPayable = {
  ...row, id: "other-invoice", invoice_number: "December", status: "open",
  financial_projection: { state: "payable", settlement_status: null, collectable: true,
    collection_hold: null, remaining_service_amount_cents: 10000, quote: { buyer_price_cents: 10700 } },
};

test("paid return plus unrelated ordinary unpaid bill never claims payment is pending", async () => {
  api.get.mockResolvedValue(response([paid, ordinaryPayable]));
  render(view()); await flush();
  expect(screen.getByText(/USD 100.00 · paid/)).toBeInTheDocument();
  expect(screen.getByText("Invoice December")).toBeInTheDocument();
  expect(screen.getByTestId("trainer-invoice-payable-other-invoice")).toHaveTextContent("107.00");
  expect(screen.queryByText(/Payment remains unconfirmed/)).not.toBeInTheDocument();
  for (let i = 0; i < 8; i += 1) await advance();
  expect(screen.queryByText(/do not submit another payment while confirmation is pending/i)).not.toBeInTheDocument();
  expect(reads()).toHaveLength(7); expect(api.post).not.toHaveBeenCalled();
});

test("actual expired Checkout payer projection does not invent a pending payment", async () => {
  // Expiry clears the private Checkout/settlement fields; payer gets the payable projection.
  api.get.mockResolvedValue(response([ordinaryPayable]));
  render(view()); await flush();
  expect(screen.queryByText(/Payment remains unconfirmed/)).not.toBeInTheDocument();
  for (let i = 0; i < 7; i += 1) await advance();
  expect(screen.queryByText(/do not submit another payment while confirmation is pending/i)).not.toBeInTheDocument();
  expect(reads()).toHaveLength(7); expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["pending_settlement", "processing", "Payment confirmation is pending; do not pay again."],
  ["pending_confirmation", null, "A payment attempt needs confirmation before another payment."],
])("explicit %s projection keeps its own authoritative collection hold", async (state, settlement, hold) => {
  const pending = { ...row, id: "pending-invoice", invoice_number: "Pending", financial_projection: { ...row.financial_projection,
    state, settlement_status: settlement, collection_hold: hold } };
  api.get.mockResolvedValue(response([paid, pending]));
  render(view()); await flush();
  expect(screen.getByRole("note")).toHaveTextContent(hold);
  await advance(); expect(reads()).toHaveLength(2); expect(api.post).not.toHaveBeenCalled();
});
