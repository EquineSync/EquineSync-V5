import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Expenses from "./Expenses";
import { useAuth } from "../context/AuthContext";
import { sealRecovery } from "../lib/recoveryLifecycle";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({}) }));
import { activeBarn, api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: jest.fn() }, money: value => `$${Number(value || 0).toFixed(2)}`, fmtDate: value => value || "" }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
beforeEach(() => {
 jest.clearAllMocks(); activeBarn.get.mockReturnValue("barn-a");
 useAuth.mockReturnValue({user:{id:"manager-a",barn_id:"barn-a",role:"barn_manager",minor_status:"adult"}});
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records:[]}:[]}));
 URL.createObjectURL=jest.fn(()=>"blob:synthetic");URL.revokeObjectURL=jest.fn();jest.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(()=>{});
});
afterEach(()=>jest.restoreAllMocks());
test("manual QuickBooks manifest separates issued invoice and recorded expense totals", async()=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",row_count:3,columns:[],rows:[],totals:[{transaction_type:"Invoice",currency:"USD",amount_cents:69500},{transaction_type:"Expense",currency:"USD",amount_cents:2500},{transaction_type:"Expense",currency:"EUR",amount_cents:3000}]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 const manifest=await screen.findByTestId("quickbooks-export-manifest");
 expect(manifest).toHaveTextContent("Invoice · USD: $695.00");expect(manifest).toHaveTextContent("Expense · USD: $25.00");expect(manifest).toHaveTextContent("Expense · EUR: €30.00");
 expect(manifest).toHaveTextContent("no combined profit or payment total");expect(manifest).not.toHaveTextContent("$0.00 total");
});
test("missing total is unavailable and cannot become zero", async()=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",row_count:1,columns:[],rows:[],totals:[{transaction_type:"Invoice",currency:"USD",amount_cents:null}]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 expect(await screen.findByTestId("quickbooks-export-manifest")).toHaveTextContent("Invoice · USD: Unavailable");
});

const lateExport = () => {
 let resolve;api.post.mockImplementation(()=>new Promise(done=>{resolve=done;}));
 return ()=>resolve({data:{status:"quickbooks_export_ready",filename:"OLD_FACILITY.csv",row_count:1,columns:[],rows:[],totals:[]}});
};
test("late export after facility switch cannot download or show the old facility manifest", async()=>{
 const finish=lateExport();const view=render(<MemoryRouter><Expenses /></MemoryRouter>);
 fireEvent.click(await screen.findByTestId("export-quickbooks"));
 expect(api.post).toHaveBeenCalledWith("/integrations/quickbooks/export",expect.any(Object),{_expectedUser:"manager-a",_expectedBarn:"barn-a"});
 activeBarn.get.mockReturnValue("barn-b");view.rerender(<MemoryRouter><Expenses /></MemoryRouter>);
 await act(async()=>finish());expect(URL.createObjectURL).not.toHaveBeenCalled();expect(screen.queryByText("OLD_FACILITY.csv")).not.toBeInTheDocument();
});
test("late export after session seal cannot download or retain financial content", async()=>{
 const finish=lateExport();render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 await act(async()=>sealRecovery());await act(async()=>finish());
 expect(URL.createObjectURL).not.toHaveBeenCalled();expect(screen.getByText(/unavailable in this account/)).toBeInTheDocument();
});
test("minor expense page performs no read or export request",()=>{
 useAuth.mockReturnValue({user:{id:"minor",barn_id:"barn-a",role:"barn_manager",minor_status:"minor_13_to_17"}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);expect(api.get).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();expect(screen.queryByTestId("export-quickbooks")).not.toBeInTheDocument();
});
test("late expense read after actor switch cannot show old records",async()=>{
 let complete;api.get.mockImplementation(path=>path==="/feature-modules/expenses"?new Promise(done=>{complete=done;}):Promise.resolve({data:[]}));
 const view=render(<MemoryRouter><Expenses /></MemoryRouter>);
 useAuth.mockReturnValue({user:{id:"manager-b",barn_id:"barn-a",role:"barn_manager",minor_status:"adult"}});
 api.get.mockResolvedValue({data:{records:[]}});view.rerender(<MemoryRouter><Expenses /></MemoryRouter>);
 await act(async()=>complete({data:{records:[{id:"old",data:{vendor:"OLD PRIVATE EXPENSE",amount:900}}]}}));
 expect(screen.queryByText("OLD PRIVATE EXPENSE")).not.toBeInTheDocument();
});

test("expense headline, category and rows use authoritative currency cents, never raw coercion",async()=>{
 const records=[{id:"usd",data:{vendor:"USD expense",category:"feed",amount:999}},{id:"eur",data:{vendor:"EUR expense",category:"feed",amount:888}}];
 const expense_report={status:"ready",groups:[{currency:"USD",expense_amount_cents:2500},{currency:"EUR",expense_amount_cents:3000}],expense_rows:[{id:"usd",category:"feed",currency:"USD",amount_cents:2500},{id:"eur",category:"feed",currency:"EUR",amount_cents:3000}]};
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);await screen.findByTestId("expenses-list");
 expect(screen.getByTestId("expense-row-usd")).toHaveTextContent("$25.00");expect(screen.getByTestId("expense-row-eur")).toHaveTextContent("€30.00");
 expect(screen.getByTestId("expenses-filter-feed")).toHaveTextContent("USD $25.00 · EUR €30.00");
 expect(screen.queryByText("$1,887.00")).not.toBeInTheDocument();expect(screen.queryByText("$999.00")).not.toBeInTheDocument();
});
test("held expense amount stays unavailable in headline, category and row instead of zero",async()=>{
 const records=[{id:"bad",data:{vendor:"Invalid expense",category:"feed",amount:"not numeric"}}];
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report:{status:"review_required",groups:[],expense_rows:[{id:"bad",category:"feed",currency:"USD",amount_cents:null,collection_hold:"Review"}]}}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);await screen.findByTestId("expenses-list");
 expect(screen.getByTestId("expense-row-bad")).toHaveTextContent("Needs review");expect(screen.getByTestId("expenses-filter-feed")).not.toHaveTextContent("$0");expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
});

test("arbitrary stored category cannot mutate the object prototype",async()=>{
 const records=[{id:"odd",data:{vendor:"Odd category",category:"__proto__",amount:25}}];
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report:{status:"ready",groups:[{currency:"USD",expense_amount_cents:2500}],expense_rows:[{id:"odd",category:"__proto__",currency:"USD",amount_cents:2500}]}}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);await screen.findByTestId("expenses-list");
 expect(Object.prototype.USD).toBeUndefined();expect(screen.getByTestId("expense-row-odd")).toHaveTextContent("$25.00");
});
test("malformed optional expense projection cannot render raw amounts or crash",async()=>{
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records:[{id:"raw",data:{vendor:"Raw only",amount:999}}],expense_report:{expense_rows:"invalid"}}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);await screen.findByTestId("expenses-list");
 expect(screen.getByTestId("expense-row-raw")).toHaveTextContent("Unavailable");expect(screen.queryByText("$999.00")).not.toBeInTheDocument();
});
