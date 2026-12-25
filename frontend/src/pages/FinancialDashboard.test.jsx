import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import FinancialDashboard from "./FinancialDashboard";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: jest.fn() }, fmtDate: value => value || "Unavailable" }));
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({}) }));
const group = (extra = {}) => ({ aging_status: "ready", aging_bases: [], currency: "USD", issued_service_amount_cents: 69500, remaining_service_amount_cents: 59500, overdue_service_amount_cents: 0, recorded_payment_cents: 10000, recorded_credit_cents: 0, recorded_refund_cents: 0, recorded_return_cents: 0, returned_payment_fee_due_cents: 0, expense_amount_cents: 2500, ...extra });
const report = (extra = {}) => ({ status: "ready", groups: [group()], as_of_date: "2026-10-15", profit_loss_available: false,
 invoice_rows: [{ id: "invoice-a", invoice_number: "INV-0003", owner_name: "Synthetic payer", status: "open", due_date: "2026-11-01", currency: "USD", issued_service_amount_cents: 69500, remaining_service_amount_cents: 59500 }],
 expense_rows: [{ id: "expense-a", vendor: "Synthetic feed", amount_cents: 2500, currency: "USD" }], ...extra });
let data;
beforeEach(() => {
 jest.clearAllMocks(); data=report(); activeBarn.get.mockReturnValue("barn-a");
 useAuth.mockReturnValue({ user: { id: "manager-a", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" } });
 api.get.mockImplementation(async path => ({ data: path === "/reports/backlog-dashboard" ? { financial: data } : { records: [] } }));
});
const show=()=>render(<MemoryRouter><FinancialDashboard /></MemoryRouter>);

test("canonical issued695/payment100/remaining595 remain distinct and no cash or profit is invented", async () => {
 show();await screen.findByTestId("finance-currency-USD");
 expect(screen.getByTestId("finance-USD-issued_service_amount_cents")).toHaveTextContent("$695.00");
 expect(screen.getByTestId("finance-USD-remaining_service_amount_cents")).toHaveTextContent("$595.00");
 expect(screen.getByTestId("finance-USD-recorded_payment_cents")).toHaveTextContent("$100.00");
 expect(screen.getByTestId("finance-USD-overdue_service_amount_cents")).toHaveTextContent("$0.00");
 expect(screen.getByTestId("finance-invoice-invoice-a")).toHaveTextContent("Originally issued service: $695.00");
 expect(screen.getByTestId("finance-invoice-invoice-a")).toHaveTextContent("Remaining service balance: $595.00");
 expect(screen.getByText(/Profit or loss is unavailable/)).toBeInTheDocument();
 expect(api.get).not.toHaveBeenCalledWith("/invoices", expect.anything());
 for(const [,config] of api.get.mock.calls) expect(config).toMatchObject({_expectedUser:"manager-a",_expectedBarn:"barn-a"});
});

test.each([null, {status:"ready",groups:[]}, report({groups:[group({remaining_service_amount_cents:null})]}), report({groups:[group({remaining_service_amount_cents:"59500"})]})])("missing or malformed projection is unavailable rather than zero or gross %p", async bad => {
 data=bad;show();expect(await screen.findByRole("alert")).toHaveTextContent("unavailable");expect(screen.queryByText("$0.00")).not.toBeInTheDocument();expect(screen.queryByText("$695.00")).not.toBeInTheDocument();
});

test("held balances are explicitly unresolved and never combined", async () => {
 data=report({status:"review_required",groups:[],review_required_count:1,invoice_rows:[{...report().invoice_rows[0],collection_hold:"reconcile",remaining_service_amount_cents:null}]});show();
 expect(await screen.findByRole("alert")).toHaveTextContent("Totals need review");
 expect(screen.getByTestId("finance-invoice-invoice-a")).toHaveTextContent("Remaining service balance: Needs review");
 expect(screen.queryByTestId("finance-currency-USD")).not.toBeInTheDocument();
});

test("expense currencies are not summed together", async () => {
 data=report({groups:[group(),group({currency:"EUR",issued_service_amount_cents:0,remaining_service_amount_cents:0,recorded_payment_cents:0,expense_amount_cents:3000})]});show();
 expect(await screen.findByTestId("finance-USD-expense_amount_cents")).toHaveTextContent("$25.00");
 expect(screen.getByTestId("finance-EUR-expense_amount_cents")).toHaveTextContent("€30.00");
});

test.each(["under_13","minor_13_to_17","unknown"])("minor financial page makes no data requests %s", async age => {
 useAuth.mockReturnValue({user:{id:"minor",role:"barn_manager",barn_id:"barn-a",minor_status:age}});show();
 expect(screen.getByText(/unavailable in this account/)).toBeInTheDocument();expect(api.get).not.toHaveBeenCalled();
});

test("failed refresh removes prior balances", async () => {
 show();await screen.findByTestId("finance-currency-USD");api.get.mockRejectedValueOnce(new Error("failed"));fireEvent.click(screen.getByTestId("financial-dashboard-refresh"));
 expect(await screen.findByRole("alert")).toHaveTextContent("unavailable");expect(screen.queryByTestId("finance-currency-USD")).not.toBeInTheDocument();
});

test("facility switch hides loaded prior financial data and rejects its delayed refresh", async () => {
 const view=show();await screen.findByTestId("finance-currency-USD");let resolveOld;
 api.get.mockImplementation(path=>path==="/reports/backlog-dashboard"?new Promise(resolve=>{resolveOld=resolve;}):Promise.resolve({data:{records:[]}}));
 fireEvent.click(screen.getByTestId("financial-dashboard-refresh"));
 activeBarn.get.mockReturnValue("barn-b");data=report({groups:[group({remaining_service_amount_cents:1900})],invoice_rows:[]});
 api.get.mockImplementation(async path=>({data:path==="/reports/backlog-dashboard"?{financial:data}:{records:[]}}));
 view.rerender(<MemoryRouter><FinancialDashboard /></MemoryRouter>);
 expect(await screen.findByTestId("finance-USD-remaining_service_amount_cents")).toHaveTextContent("$19.00");
 await act(async()=>resolveOld({data:{financial:report()}}));
 expect(screen.getByTestId("finance-USD-remaining_service_amount_cents")).toHaveTextContent("$19.00");expect(screen.queryByTestId("finance-invoice-invoice-a")).not.toBeInTheDocument();
});

test("forced session seal withholds current values immediately", async () => {
 show();await screen.findByTestId("finance-currency-USD");await act(async()=>sealRecovery());
 expect(screen.queryByTestId("finance-currency-USD")).not.toBeInTheDocument();expect(screen.getByText(/unavailable in this account/)).toBeInTheDocument();
});

test("recurring weekly/monthly prices are counts rather than a fabricated MRR sum", async () => {
 api.get.mockImplementation(async path=>({data:path==="/reports/backlog-dashboard"?{financial:data}:path.endsWith("recurring-billing")?{records:[{id:"weekly",data:{amount:100,interval:"weekly"}},{id:"monthly",data:{amount:300,interval:"monthly"}}]}:{records:[]}}));
 show();await screen.findByTestId("finance-currency-USD");expect(screen.getByText(/2 loaded active rule/)).toBeInTheDocument();expect(screen.queryByText("$400.00")).not.toBeInTheDocument();
});


test("server financial refusal without row arrays withholds instead of rendering or crashing", async () => {
 data={status:"not_authorized",groups:[],profit_loss_available:false};show();
 expect(await screen.findByText(/unavailable in this account/)).toBeInTheDocument();
 expect(screen.queryByTestId("finance-currency-USD")).not.toBeInTheDocument();
 expect(screen.queryByText(/Recent Invoices/)).not.toBeInTheDocument();
});


test("unknown overdue classification leaves verified balances visible without a viewer report date", async () => {
 data=report({groups:[group({overdue_service_amount_cents:null, aging_status:"unavailable", aging_review_count:1})]}); show();
 expect(await screen.findByTestId("finance-USD-remaining_service_amount_cents")).toHaveTextContent("$595.00");
 expect(screen.getByTestId("finance-USD-overdue_service_amount_cents")).toHaveTextContent("Overdue status unavailable");
 const [,config]=api.get.mock.calls.find(([path])=>path==="/reports/backlog-dashboard"); expect(config.params?.as_of_date).toBeUndefined();
});
test("a corrected expense shows its first-recorded amount beside the current one (FF-36-R005)", async () => {
 data=report({expense_rows:[{ id: "fixed", vendor: "Feed barn", amount_cents: 3000, currency: "USD", original_amount_cents: 2500, original_currency: "USD", correction_count: 1 }, { id: "plain", vendor: "Plain", amount_cents: 1000, currency: "USD" }]});
 show();
 expect(await screen.findByTestId("finance-expense-original-fixed")).toHaveTextContent("Corrected; first recorded as $25.00");
 expect(screen.getByTestId("finance-expense-fixed")).toHaveTextContent("$30.00");
 expect(screen.queryByTestId("finance-expense-original-plain")).not.toBeInTheDocument();
});
test("a dashboard original kept from an earlier edit is not called first recorded", async () => {
 data=report({expense_rows:[{ id: "pre", vendor: "Pre", amount_cents: 3000, currency: "USD", original_amount_cents: 2700, original_currency: "USD", original_basis: "before_first_logged_correction", correction_count: 1 }]});
 show();
 const line=await screen.findByTestId("finance-expense-original-pre");
 expect(line).toHaveTextContent("Corrected; before the first logged correction $27.00");expect(line).not.toHaveTextContent("first recorded");
});

// FF-37-R009 PR 2 (AC009, the lead's Q30 ruling on #1701): a held invoice withholds only its own currency's totals.
// The report names each withheld currency and why, in words; every other currency shows its figures as before.
const PENDING_TEXT = "$60.00 remaining, payment attempt pending, not received";
const eurGroup = group({ currency: "EUR", issued_service_amount_cents: 0, remaining_service_amount_cents: 0, recorded_payment_cents: 0, expense_amount_cents: 1000 });
const heldUsd = { currency: "USD", held_invoice_count: 1, pending_attempt_count: 1, reason: "USD totals are withheld: 1 invoice has a payment attempt pending, not received." };
const pendingRow = { id: "inv-ac009", invoice_number: "INV-0009", owner_name: "Avery", status: "open", due_date: "2026-10-30", currency: "USD",
 issued_service_amount_cents: 18000, remaining_service_amount_cents: null, recorded_payment_cents: 12000,
 collection_hold: "Another payment or adjustment needs confirmation. Refresh this bill; do not submit another payment.",
 projection_state: "pending_confirmation", payment_attempt: "pending", confirmed_remaining_service_amount_cents: 6000, payment_attempt_summary: PENDING_TEXT };
const ac009 = (extra = {}) => report({ status: "review_required", review_required_count: 1, groups: [eurGroup], withheld_groups: [heldUsd], all_withheld_reason: null,
 invoice_rows: [pendingRow], expense_rows: [{ id: "exp-eur", vendor: "Hay EU", amount_cents: 1000, currency: "EUR" }], ...extra });
const settled = () => waitFor(() => expect(screen.queryByText("Loading Money Summary...")).not.toBeInTheDocument());

test("a withheld currency is named with its reason in words while the other currency shows its figures", async () => {
 data = ac009(); show(); await settled();
 expect(screen.queryByText(/Totals need review/)).not.toBeInTheDocument();
 const usd = screen.queryByTestId("finance-withheld-USD");
 expect(usd).toHaveTextContent("USD totals are withheld: 1 invoice has a payment attempt pending, not received.");
 expect(usd).toHaveTextContent("Totals withheld");
 expect(screen.queryByTestId("finance-currency-USD")).not.toBeInTheDocument();
 expect(screen.getByTestId("finance-EUR-expense_amount_cents")).toHaveTextContent("€10.00");
 expect(screen.getByTestId("finance-EUR-remaining_service_amount_cents")).toHaveTextContent("€0.00");
 expect(screen.getByText(/Profit or loss is unavailable/)).toBeInTheDocument();
});

test("the held row reads what remains after confirmed payments, that an attempt is pending, and that it is not received", async () => {
 data = ac009(); show(); await settled();
 const held = screen.getByTestId("finance-invoice-inv-ac009");
 expect(held).toHaveTextContent(PENDING_TEXT);
 expect(held).toHaveTextContent("Originally issued service: $180.00");
 expect(held).not.toHaveTextContent("Needs review");
 expect(held).not.toHaveTextContent("$120.00 remaining");
});

test("only a pending row with a whole remaining figure is labelled; any other reads Needs review, never a made-up amount", async () => {
 data = ac009({ invoice_rows: [pendingRow, { ...pendingRow, id: "text", confirmed_remaining_service_amount_cents: "6000" }, { ...pendingRow, id: "negative", confirmed_remaining_service_amount_cents: -1 },
  { ...pendingRow, id: "not-held", collection_hold: null, remaining_service_amount_cents: 6000 }] });
 show(); await settled();
 expect(screen.getByTestId("finance-invoice-not-held")).toHaveTextContent("Remaining service balance: $60.00");
 expect(screen.getByTestId("finance-invoice-inv-ac009")).toHaveTextContent(PENDING_TEXT);
 expect(screen.getByTestId("finance-invoice-text")).toHaveTextContent("Remaining service balance: Needs review");
 expect(screen.getByTestId("finance-invoice-negative")).toHaveTextContent("Remaining service balance: Needs review");
 expect(screen.getAllByText(/remaining, payment attempt pending, not received/)).toHaveLength(1);
});

test("a held row that is not a payment attempt still reads Needs review", async () => {
 data = ac009({ withheld_groups: [{ ...heldUsd, pending_attempt_count: 0, reason: "USD totals are withheld: 1 invoice needs review." }],
  invoice_rows: [{ ...pendingRow, payment_attempt: undefined, confirmed_remaining_service_amount_cents: undefined, payment_attempt_summary: undefined }] });
 show(); await settled();
 expect(screen.queryByTestId("finance-withheld-USD")).toHaveTextContent("USD totals are withheld: 1 invoice needs review.");
 expect(screen.getByTestId("finance-invoice-inv-ac009")).toHaveTextContent("Remaining service balance: Needs review");
 expect(screen.getByTestId("finance-EUR-expense_amount_cents")).toHaveTextContent("€10.00");
});

test("one withheld currency and nothing else to show still names that currency and why", async () => {
 data = ac009({ groups: [] }); show(); await settled();
 expect(screen.queryByTestId("finance-withheld-USD")).toHaveTextContent(heldUsd.reason);
 expect(screen.queryByText(/Totals need review/)).not.toBeInTheDocument();
});

test("a report that withholds every currency says why", async () => {
 const why = "No currency totals are shown. The report reached its row limit, so it may be missing records in any currency.";
 data = ac009({ groups: [], withheld_groups: [], all_withheld_reason: why }); show(); await settled();
 const alert = screen.getByRole("alert");
 expect(alert).toHaveTextContent("Totals need review");
 expect(alert).toHaveTextContent(why);
 expect(screen.queryByTestId("finance-withheld-USD")).not.toBeInTheDocument();
 expect(screen.queryByTestId("finance-currency-EUR")).not.toBeInTheDocument();
});

test.each([
 ["a partial report that names no withheld currency", () => ac009({ withheld_groups: undefined })],
 ["a currency both shown and withheld", () => ac009({ groups: [group(), eurGroup] })],
 ["a ready report that withholds a currency", () => ac009({ status: "ready" })],
 ["a withheld currency with no reason in words", () => ac009({ withheld_groups: [{ ...heldUsd, reason: " " }] })],
 ["a withheld currency that is no currency code", () => ac009({ withheld_groups: [{ ...heldUsd, currency: "usd" }] })],
 ["a currency withheld twice", () => ac009({ withheld_groups: [heldUsd, heldUsd] })],
 ["a reason for withholding everything beside shown figures", () => ac009({ all_withheld_reason: "No currency totals are shown." })],
 ["a malformed shown group beside a withheld one", () => ac009({ groups: [{ ...eurGroup, expense_amount_cents: "1000" }] })],
])("%s is not trusted and shows no figures", async (_, make) => {
 data = make(); show(); await settled();
 expect(screen.queryByRole("alert")).toHaveTextContent("unavailable");
 expect(screen.queryByText("€10.00")).not.toBeInTheDocument();
 expect(screen.queryByTestId("finance-withheld-USD")).not.toBeInTheDocument();
});

test("the withheld notice and the held row carry no low-contrast text classes", async () => {
 data = ac009(); show(); await settled();
 const markup = (screen.queryByTestId("finance-withheld-USD")?.outerHTML || "") + screen.getByTestId("finance-invoice-inv-ac009").outerHTML;
 expect(markup).toContain("Totals withheld");
 expect(markup).not.toMatch(/equine-platinum|inkSoft/);
});
