import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Expenses from "./Expenses";
import { useAuth } from "../context/AuthContext";
import { toast } from "sonner";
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
test("export provenance: unmapped rows are counted and the mapping version shown (FF-36-R004)", async()=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",row_count:2,columns:[],rows:[],totals:[],mapping_version:"manual-csv-v1",unmapped_items:[{source:"expense",transaction_id:"e1",reason:"x"},{source:"expense",transaction_id:"e2",reason:"x"}]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 const manifest=await screen.findByTestId("quickbooks-export-manifest");
 expect(screen.getByTestId("quickbooks-unmapped")).toHaveTextContent("2 row(s) have no category, so no account: review them before importing.");
 expect(manifest).toHaveTextContent("Mapping version manual-csv-v1");
});
test("export without provenance shows no unmapped or mapping line", async()=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",row_count:0,columns:[],rows:[],totals:[]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 const manifest=await screen.findByTestId("quickbooks-export-manifest");
 expect(screen.queryByTestId("quickbooks-unmapped")).not.toBeInTheDocument();expect(manifest).not.toHaveTextContent("Mapping version");
});
test.each([["2",3],[{},""],[null,"  "],[[],null]])("malformed provenance fields show nothing (%p, %p)", async(unmapped,version)=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",row_count:0,columns:[],rows:[],totals:[],unmapped_items:unmapped,mapping_version:version}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);fireEvent.click(await screen.findByTestId("export-quickbooks"));
 const manifest=await screen.findByTestId("quickbooks-export-manifest");
 expect(screen.queryByTestId("quickbooks-unmapped")).not.toBeInTheDocument();expect(manifest).not.toHaveTextContent("Mapping version");
});
test("the subtitle makes no profit or loss claim (FF-36-R005)", async()=>{
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 const page=await screen.findByTestId("expenses-page");
 expect(page).toHaveTextContent("Expense totals stay separate from invoices; no profit or loss is calculated.");
 expect(page).not.toHaveTextContent(/profit\/loss reporting/i);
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


const mockExpenseRead = (data) => api.get.mockImplementation(async path => ({data: path === "/feature-modules/expenses" ? data : [{provider:"quickbooks",status:"credentials_required",ready_for:["expense_export","invoice_sync"]}]}));
const readCsvBlob = (blob) => new Promise((resolve, reject) => {
 const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.onerror = reject; reader.readAsText(blob);
});
test("ordinary empty Expenses truthfully offers manual CSV without inactive QuickBooks setup", async()=>{
 mockExpenseRead({records:[],expense_report:{status:"ready",groups:[{currency:"USD",expense_amount_cents:0}],expense_rows:[]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 await screen.findByText("No expenses tracked");
 expect(screen.getByText("USD $0.00")).toBeInTheDocument();
 expect(screen.getByText("Accounting CSV export")).toBeInTheDocument();
 expect(screen.getByText(/Direct QuickBooks connection and synchronization are not available/)).toBeInTheDocument();
 expect(screen.getByRole("button",{name:"Export CSV"})).toBeEnabled();
 expect(screen.queryByRole("button",{name:/Prepare QuickBooks/})).not.toBeInTheDocument();
 expect(screen.queryByText(/scaffolded|expense_export|invoice_sync/)).not.toBeInTheDocument();
 expect(api.get.mock.calls.map(call=>call[0])).toEqual(["/feature-modules/expenses"]);
 expect(api.post).not.toHaveBeenCalled();
});
test("CSV action preserves exact manifest download and describes manual preparation only", async()=>{
 api.post.mockResolvedValue({data:{status:"quickbooks_export_ready",filename:"synthetic.csv",content_type:"text/csv",row_count:1,columns:["source","currency","amount","memo"],rows:[{source:"expense",currency:"USD",amount:"25.00",memo:'Feed, "monthly"'}],totals:[{transaction_type:"Expense",currency:"USD",amount_cents:2500}]}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 fireEvent.click(await screen.findByTestId("export-quickbooks"));
 const manifest=await screen.findByTestId("quickbooks-export-manifest");
 expect(api.post).toHaveBeenCalledTimes(1);
 expect(api.post).toHaveBeenCalledWith("/integrations/quickbooks/export",{include_expenses:true,include_invoices:true,reviewed_mapping:null},{_expectedUser:"manager-a",_expectedBarn:"barn-a"});
 expect(manifest).toHaveTextContent("Latest CSV Export");expect(manifest).toHaveTextContent("CSV ready");
 expect(manifest).not.toHaveTextContent("Latest QuickBooks export");
 expect(manifest).toHaveTextContent("Expense · USD: $25.00");
 expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
 const blob=URL.createObjectURL.mock.calls[0][0];
 expect(blob.type).toBe("text/csv");
 expect(await readCsvBlob(blob)).toBe('source,currency,amount,memo\n"expense","USD","25.00","Feed, ""monthly"""');
 expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:synthetic");
 expect(toast.success).toHaveBeenCalledWith("CSV export prepared for download");
});
test("failed export clears prior manifest without losing expense filters or claiming success", async()=>{
 mockExpenseRead({records:[{id:"feed",data:{vendor:"Visible feed",category:"feed"}}],expense_report:{status:"ready",groups:[{currency:"USD",expense_amount_cents:2500}],expense_rows:[{id:"feed",category:"feed",currency:"USD",amount_cents:2500}]}});
 api.post.mockResolvedValueOnce({data:{status:"quickbooks_export_ready",filename:"first.csv",row_count:0,columns:[],rows:[],totals:[]}}).mockRejectedValueOnce(new Error("Synthetic export failed"));
 render(<MemoryRouter><Expenses /></MemoryRouter>);await screen.findByTestId("expenses-list");
 fireEvent.click(screen.getByTestId("expenses-filter-feed"));
 fireEvent.change(screen.getByPlaceholderText("Search vendor, category, notes…"),{target:{value:"Visible"}});
 fireEvent.click(screen.getByTestId("export-quickbooks"));await screen.findByTestId("quickbooks-export-manifest");
 URL.createObjectURL.mockClear();toast.success.mockClear();
 fireEvent.click(screen.getByTestId("export-quickbooks"));
 await waitFor(()=>expect(toast.error).toHaveBeenCalledWith("Could not prepare CSV export"));
 expect(screen.queryByTestId("quickbooks-export-manifest")).not.toBeInTheDocument();
 expect(screen.getByTestId("expense-row-feed")).toHaveTextContent("Visible feed");
 expect(screen.getByPlaceholderText("Search vendor, category, notes…")).toHaveValue("Visible");
 expect(URL.createObjectURL).not.toHaveBeenCalled();expect(toast.success).not.toHaveBeenCalled();
});
test("unavailable expense read remains an honest error with manual-only export explanation", async()=>{
 api.get.mockRejectedValue(new Error("Synthetic expense read failed"));
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 expect(await screen.findByText("Expenses unavailable")).toBeInTheDocument();
 expect(screen.queryByText("No expenses tracked")).not.toBeInTheDocument();
 expect(screen.getByText(/Direct QuickBooks connection and synchronization are not available/)).toBeInTheDocument();
 expect(api.post).not.toHaveBeenCalled();
});
test.each(["horse_owner","parent","trainer"])("ordinary %s gains no financial scope from export copy",role=>{
 useAuth.mockReturnValue({user:{id:"denied",barn_id:"barn-a",role,minor_status:"adult"}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 expect(api.get).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
 expect(screen.queryByRole("button",{name:"Export CSV"})).not.toBeInTheDocument();
});
test("missing current facility cannot read or prepare an export",()=>{
 activeBarn.get.mockReturnValue(null);useAuth.mockReturnValue({user:{id:"manager-a",role:"barn_manager",minor_status:"adult"}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 expect(api.get).not.toHaveBeenCalled();expect(api.post).not.toHaveBeenCalled();
 expect(screen.queryByTestId("export-quickbooks")).not.toBeInTheDocument();
});
test("a corrected expense keeps showing what was first recorded (FF-36-R005)", async()=>{
 const records=[{id:"fixed",review_status:"unreviewed",data:{vendor:"Feed barn",category:"feed",amount:30}},{id:"plain",data:{vendor:"Plain",category:"feed",amount:10}}];
 const expense_report={status:"ready",groups:[{currency:"USD",expense_amount_cents:4000}],expense_rows:[{id:"fixed",category:"feed",currency:"USD",amount_cents:3000,original_amount_cents:2500,original_currency:"USD",correction_count:1},{id:"plain",category:"feed",currency:"USD",amount_cents:1000}]};
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 expect(await screen.findByTestId("expense-original-fixed")).toHaveTextContent("Corrected 1 time. First recorded as $25.00.");
 expect(screen.queryByTestId("expense-original-plain")).not.toBeInTheDocument();
 expect(screen.getByTestId("expense-row-fixed")).toHaveTextContent("$30.00");
});
test("an unreadable original amount shows unavailable, never zero", async()=>{
 const records=[{id:"odd",data:{vendor:"Odd",category:"feed",amount:30}}];
 const expense_report={status:"ready",groups:[{currency:"USD",expense_amount_cents:3000}],expense_rows:[{id:"odd",category:"feed",currency:"USD",amount_cents:3000,original_amount_cents:null,original_currency:"USD",correction_count:2}]};
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 expect(await screen.findByTestId("expense-original-odd")).toHaveTextContent("Corrected 2 times. First recorded as Unavailable.");
 expect(screen.getByTestId("expense-original-odd")).not.toHaveTextContent("$0.00");
});
test("an unreviewed expense can be marked reviewed; a reviewed one says so; one without the switch shows neither", async()=>{
 const records=[{id:"u",review_status:"unreviewed",updated_at:"2026-11-11T10:00:00+00:00",data:{vendor:"U",amount:1}},{id:"r",review_status:"reviewed",data:{vendor:"R",amount:1}},{id:"n",data:{vendor:"N",amount:1}}];
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report:{status:"ready",groups:[],expense_rows:[]}}:[]}));
 api.post.mockResolvedValue({data:{}});
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 fireEvent.click(await screen.findByTestId("expense-review-u"));
 await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/feature-modules/expenses/records/u/review",{seen_updated_at:"2026-11-11T10:00:00+00:00"},{_expectedUser:"manager-a",_expectedBarn:"barn-a"}));
 expect(screen.getByTestId("expense-row-r")).toHaveTextContent("Reviewed");
 expect(screen.queryByTestId("expense-review-r")).not.toBeInTheDocument();
 expect(screen.queryByTestId("expense-review-n")).not.toBeInTheDocument();
 expect(screen.getByTestId("expense-row-n")).not.toHaveTextContent("Reviewed");
});
test("an original kept from an edit before the log began is labelled as that, not as first recorded", async()=>{
 const records=[{id:"pre",data:{vendor:"Pre",category:"feed",amount:30}}];
 const expense_report={status:"ready",groups:[{currency:"USD",expense_amount_cents:3000}],expense_rows:[{id:"pre",category:"feed",currency:"USD",amount_cents:3000,original_amount_cents:2700,original_currency:"USD",original_basis:"before_first_logged_correction",correction_count:1}]};
 api.get.mockImplementation(async path=>({data:path==="/feature-modules/expenses"?{records,expense_report}:[]}));
 render(<MemoryRouter><Expenses /></MemoryRouter>);
 const line=await screen.findByTestId("expense-original-pre");
 expect(line).toHaveTextContent("Corrected 1 time. Before the first logged correction $27.00.");expect(line).not.toHaveTextContent("First recorded");
});

test("manager reviews accounting rules and each unknown expense before requesting the CSV", async () => {
  const unknown = {source: "expense", transaction_id: "missing-category", reason: "No category is recorded."};
  const version = "manual-csv-v1";
  api.get.mockImplementation(async path => {
    if (path === "/feature-modules/expenses") return {data: {records: [], export_preview_enabled: true}};
    if (path === "/integrations/quickbooks/export/preview") return {data: {
      mapping_version: version, mapping_preview: [{source: "expense", from: "feed", account: "feed"}],
      unmapped_items: [unknown],
    }};
    throw new Error("Unexpected read " + path);
  });
  api.post.mockResolvedValue({data: {filename: "synthetic.csv", row_count: 1, columns: [], rows: [],
    mapping_version: version, unmapped_items: [unknown]}});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", {name: "Review mappings"}));
  expect(await screen.findByText("expense · feed → feed")).toBeVisible();
  expect(screen.getByText("expense · missing-category · No category is recorded.")).toBeVisible();
  expect(screen.getByText("Mapping version manual-csv-v1")).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/integrations/quickbooks/export/preview",
    {_expectedUser: "manager-a", _expectedBarn: "barn-a"});
  expect(api.post).not.toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByTestId("quickbooks-unmapped")).toHaveTextContent("1 row(s) have no category");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
});

test("changed unmapped items require another review before CSV download", async () => {
  const original = {mapping_version: "manual-csv-v1", mapping_preview: [], unmapped_items: []};
  const changed = {...original, unmapped_items: [
    {source: "expense", transaction_id: "added-expense", reason: "No category is recorded."},
  ]};
  api.get.mockImplementation(async (path) => ({data: path === "/feature-modules/expenses"
    ? {records: [], export_preview_enabled: true} : original}));
  api.post.mockRejectedValueOnce({response: {status: 409, data: {detail: {
    code: "accounting_mapping_changed", preview: changed,
  }}}}).mockResolvedValueOnce({data: {filename: "synthetic.csv", row_count: 1, columns: [], rows: [],
    ...changed}});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", {name: "Review mappings"}));
  expect(await screen.findByText("No unmapped items.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByText("expense · added-expense · No category is recorded.")).toBeVisible();
  expect(api.post.mock.calls[0][1].reviewed_mapping).toEqual(original);
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByTestId("quickbooks-unmapped")).toBeVisible();
  expect(api.post.mock.calls[1][1].reviewed_mapping).toEqual(changed);
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
});

test("a page opened with preview off still reviews when the server enables it", async () => {
  const preview = {mapping_version: "manual-csv-v1", mapping_preview: [], unmapped_items: [
    {source: "expense", transaction_id: "newly-visible", reason: "No category is recorded."},
  ]};
  api.post.mockRejectedValueOnce({response: {status: 409, data: {detail: {
    code: "accounting_mapping_changed", preview,
  }}}}).mockResolvedValueOnce({data: {filename: "synthetic.csv", row_count: 1, columns: [], rows: [],
    ...preview}});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  const button = await screen.findByRole("button", {name: "Export CSV"});
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  expect(api.post.mock.calls[0][1].reviewed_mapping).toBeNull();
  expect(await screen.findByText("expense · newly-visible · No category is recorded.")).toBeVisible();
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByTestId("quickbooks-unmapped")).toBeVisible();
  expect(api.post.mock.calls[1][1].reviewed_mapping).toEqual(preview);
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
});

test("unavailable accounting mappings require Refresh before download", async () => {
  const preview = JSON.parse(JSON.stringify({
    mapping_version: "manual-csv-v1", mapping_preview: [], unmapped_items: [
      {source: "expense", transaction_id: "9007199254740993", transaction_id_encoding: "json",
        reason: "No category is recorded."},
    ],
  }));
  let previewEnabled = true;
  api.get.mockImplementation(async (path) => ({data: path === "/feature-modules/expenses"
    ? {records: [], export_preview_enabled: previewEnabled} : preview}));
  api.post.mockRejectedValueOnce({response: {status: 409, data: {detail: {
    code: "accounting_mapping_unavailable",
    message: "Accounting mappings are unavailable. Refresh before exporting.",
  }}}}).mockResolvedValueOnce({data: {filename: "synthetic.csv", row_count: 0, columns: [], rows: []}});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", {name: "Review mappings"}));
  expect(await screen.findByText("expense · 9007199254740993 · No category is recorded.")).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Refresh before exporting.");
  expect(api.post.mock.calls[0][1].reviewed_mapping).toEqual(preview);
  expect(screen.getByRole("button", {name: "Review mappings"})).toBeDisabled();
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
  previewEnabled = false;
  fireEvent.click(screen.getByRole("button", {name: "Refresh"}));
  const exportButton = await screen.findByRole("button", {name: "Export CSV"});
  await waitFor(() => expect(exportButton).toBeEnabled());
  fireEvent.click(exportButton);
  expect(await screen.findByTestId("quickbooks-export-manifest")).toBeVisible();
  expect(api.post.mock.calls[1][1].reviewed_mapping).toBeNull();
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
});

test("CSV keeps the exact legacy numeric expense ID through the browser response", async () => {
  const preview = {mapping_version: "manual-csv-v1", mapping_preview: [], unmapped_items: [
    {source: "expense", transaction_id: "9007199254740993", transaction_id_encoding: "json", reason: "No category."},
  ]};
  api.get.mockImplementation(async (path) => ({data: path === "/feature-modules/expenses"
    ? {records: [], export_preview_enabled: true} : preview}));
  const manifest = JSON.parse(`{"filename":"synthetic.csv","row_count":2,"columns":["source","transaction_id"],
    "rows":[{"source":"expense","transaction_id":9007199254740993,"transaction_id_text":"9007199254740993"},
    {"source":"expense","transaction_id":7.0,"transaction_id_text":"7.0"}]}`);
  api.post.mockResolvedValue({data: manifest});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", {name: "Review mappings"}));
  expect(await screen.findByText("expense · 9007199254740993 · No category.")).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "Export CSV"}));
  expect(await screen.findByTestId("quickbooks-export-manifest")).toBeVisible();
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
  const blob = URL.createObjectURL.mock.calls[0][0];
  expect(await readCsvBlob(blob)).toBe('source,transaction_id\n"expense","9007199254740993"\n"expense","7.0"');
});

test("a transient mapping read can retry and a disabled preview requires Refresh before export", async () => {
  let previewEnabled = true;
  const readPreview = jest.fn()
    .mockRejectedValueOnce({response: {status: 503}})
    .mockRejectedValueOnce({response: {status: 404, data: {detail: {
      code: "accounting_mapping_unavailable",
      message: "Accounting mappings are unavailable. Refresh before exporting.",
    }}}});
  api.get.mockImplementation(async (path) => {
    if (path === "/feature-modules/expenses") return {data: {records: [], export_preview_enabled: previewEnabled}};
    return readPreview();
  });
  api.post.mockResolvedValue({data: {filename: "synthetic.csv", row_count: 0, columns: [], rows: []}});
  render(<MemoryRouter><Expenses /></MemoryRouter>);
  const review = await screen.findByRole("button", {name: "Review mappings"});
  fireEvent.click(review);
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("Could not load accounting mappings."));
  expect(review).toBeEnabled();
  fireEvent.click(review);
  expect(await screen.findByRole("alert")).toHaveTextContent("Refresh before exporting.");
  expect(review).toBeDisabled();
  expect(readPreview).toHaveBeenCalledTimes(2);
  expect(api.post).not.toHaveBeenCalled();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled();

  previewEnabled = false;
  fireEvent.click(screen.getByRole("button", {name: "Refresh"}));
  const exportButton = await screen.findByRole("button", {name: "Export CSV"});
  await waitFor(() => expect(exportButton).toBeEnabled());
  fireEvent.click(exportButton);
  expect(await screen.findByTestId("quickbooks-export-manifest")).toBeVisible();
  expect(api.post.mock.calls[0][1].reviewed_mapping).toBeNull();
  expect(HTMLAnchorElement.prototype.click).toHaveBeenCalledTimes(1);
});
