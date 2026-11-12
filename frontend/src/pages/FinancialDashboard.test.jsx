import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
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
 expect(screen.queryByText(/Recent invoices/)).not.toBeInTheDocument();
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
