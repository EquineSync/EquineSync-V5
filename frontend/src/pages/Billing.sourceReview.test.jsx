import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import Billing from "./Billing";
import { api } from "../lib/api";
import { toast } from "sonner";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
let mockRestore, mockUser, mockSendRestore;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: ({adapter,onRestore}) => {
  const React = require("react"); const restored=React.useRef(false);
  React.useEffect(() => {
    const saved = adapter === "invoice_composer" ? mockRestore :
      adapter === "invoice_send_attempts" ? mockSendRestore : null;
    if (saved && !restored.current) {
      restored.current = true;
      onRestore(saved);
    }
  }, [adapter, onRestore]);
  return {ready:true,status:"ready",preserve:jest.fn().mockResolvedValue(true),complete:jest.fn().mockResolvedValue(true),update:jest.fn().mockResolvedValue(true),guardLeave:fn=>fn()};
} }));
jest.mock("../components/ConnectStatusPanel", () => () => null);
jest.mock("../components/BarnCatalogCard", () => () => null);
jest.mock("../components/BarnRecurringChargesCard", () => () => null);
jest.mock("../components/InvoiceFinancialReview", () => () => null);
jest.mock("sonner", () => ({toast:{success:jest.fn(),warning:jest.fn(),error:jest.fn()}}));
const basis={version:"facility-invoice-aging-v1",basis:"current_facility_setting",basis_version:"a".repeat(64),status:"ready",issuer_timezone:"America/Chicago"};
let invoice, resolveBasis, scroll;
const originalScroll=HTMLElement.prototype.scrollIntoView;
beforeEach(()=>{
  jest.clearAllMocks(); api.post.mockReset().mockResolvedValue({data:{}}); mockRestore=null; mockSendRestore=null; resolveBasis=null;
  mockUser = { id: "issuer", barn_id: "barn-a", role: "barn_manager", minor_status: "adult" };
  scroll=jest.fn(); HTMLElement.prototype.scrollIntoView=scroll;
  invoice={id:"source-review",invoice_number:"INV-REVIEW",owner_id:"owner",owner_name:"Owner",status:"draft",issue_date:"2099-10-16",due_date:null,total:695,
    items:[{description:"Board",quantity:1,unit_amount:600,catalog_item_id:"catalog-board"},{description:"Feed",quantity:2,unit_amount:25,catalog_item_id:"catalog-feed"},{description:"Manual care",quantity:1,unit_amount:45}]};
  api.get.mockImplementation(path=>{
    if(path==="/billing/aging-basis")return new Promise(resolve=>{resolveBasis=resolve;});
    return Promise.resolve({data:path==="/invoices"?[invoice]:path==="/invoices/quick-items"?[
      {id:"catalog-board",description:"Board",unit_amount:600},{id:"catalog-feed",description:"Feed",unit_amount:25}]:path==="/invoices/payers"?[{id:"owner",full_name:"Owner",role:"horse_owner"}]:[]});
  });
});
afterEach(()=>{if(originalScroll)HTMLElement.prototype.scrollIntoView=originalScroll;else delete HTMLElement.prototype.scrollIntoView;});
const invoicePosts=()=>api.post.mock.calls.filter(([path])=>path==="/invoices"||/^\/invoices\/.+\/send$/.test(path));
const show=()=>render(<MemoryRouter><Billing/></MemoryRouter>);
const openReview=async()=>{await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));await userEvent.click(screen.getByTestId("send-source-review"));};

test("multi-select catalogue lines and a typed line expose their source without changing saved charge payloads",async()=>{
  show();await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  await userEvent.click(screen.getByTestId("quick-add-toggle"));
  await userEvent.click(await screen.findByTestId("quick-item-catalog-board"));
  await userEvent.click(screen.getByTestId("quick-item-catalog-feed"));await userEvent.click(screen.getByTestId("quick-add-selected"));
  await userEvent.click(screen.getByTestId("new-invoice-add-line"));
  fireEvent.change(screen.getByLabelText("Line 3 description"),{target:{value:"Manual care"}});
  fireEvent.change(screen.getByLabelText("Line 3 unit price in USD"),{target:{value:"45"}});
  fireEvent.change(screen.getByLabelText("Line 2 quantity"),{target:{value:"2"}});
  [0,1].forEach(index=>expect(within(screen.getByTestId(`new-invoice-line-${index}`)).getByText("Catalogue item")).toBeVisible());
  expect(within(screen.getByTestId("new-invoice-line-2")).getByText("Manual entry")).toBeVisible();
  fireEvent.change(screen.getByLabelText("Line 1 description"),{target:{value:"Board, October"}});
  expect(within(screen.getByTestId("new-invoice-line-0")).getByText("Catalogue item")).toBeVisible();
  expect(invoicePosts()).toHaveLength(0);
  await userEvent.selectOptions(screen.getByTestId("new-invoice-owner"),"owner");
  api.post.mockImplementation(async(path,body)=>({data:{...body,id:"created",invoice_number:"INV-CREATED"}}));
  await userEvent.click(screen.getByTestId("new-invoice-submit"));
  await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/invoices",expect.objectContaining({status:"draft",items:[
    {description:"Board, October",quantity:1,unit_amount:600,catalog_item_id:"catalog-board"},
    {description:"Feed",quantity:2,unit_amount:25,catalog_item_id:"catalog-feed"},
    {description:"Manual care",quantity:1,unit_amount:45}]})));
  expect(invoicePosts()).toHaveLength(1);
});

test("private composer recovery retains catalogue linkage and manual source labels",async()=>{
  mockRestore={form:{owner_id:"owner",horse_id:"",issue_date:"2099-10-16",due_date:"",notes:""},lines:[
    {id:"restored-catalog",description:"Previously selected",quantity:"1",unit_amount:"25",catalog_item_id:"catalog-removed"},
    {id:"restored-manual",description:"Typed care",quantity:"1",unit_amount:"45"}]};
  show();expect(await screen.findByText("Catalogue item")).toBeVisible();expect(screen.getByText("Manual entry")).toBeVisible();
  expect(screen.getByLabelText("Line 1 description")).toHaveValue("Previously selected");expect(invoicePosts()).toHaveLength(0);
});

test("saved source labels use stored linkage and never invent a manual origin for legacy rows",async()=>{
  show();await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));await userEvent.click(screen.getByTestId("invoice-expand-source-review"));
  const table=screen.getByTestId("invoice-lines-source-review");
  expect(within(table).getAllByText("Catalogue item")).toHaveLength(2);
  expect(within(table).getByText("No catalogue link")).toBeVisible();
  expect(within(table).queryByText("Manual entry")).not.toBeInTheDocument();expect(invoicePosts()).toHaveLength(0);
});

test("opening review focuses and scrolls its own panel once without approving or sending",async()=>{
  show();await openReview();const panel=await screen.findByRole("dialog",{name:"Review invoice INV-REVIEW before sending"});
  expect(panel).toHaveFocus();expect(scroll).toHaveBeenCalledTimes(1);expect(scroll.mock.instances[0]).toBe(panel);
  expect(scroll).toHaveBeenCalledWith({block:"center",behavior:"auto"});
  expect(screen.getByLabelText("Required invoice due date")).toHaveValue("");expect(screen.getByTestId("send-date-keep-source-review")).toBeDisabled();expect(invoicePosts()).toHaveLength(0);
  await act(async()=>resolveBasis({data:basis}));
  const date=screen.getByLabelText("Required invoice due date");date.focus();fireEvent.change(date,{target:{value:"2099-11-02"}});
  expect(date).toHaveFocus();expect(scroll).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("checkbox",{name:/I reviewed/})).not.toBeChecked();expect(screen.getByTestId("send-date-keep-source-review")).toBeDisabled();
  await userEvent.click(within(panel).getByRole("button",{name:"Cancel"}));expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(invoicePosts()).toHaveLength(0);await userEvent.click(screen.getByTestId("send-source-review"));
  expect(await screen.findByRole("dialog",{name:"Review invoice INV-REVIEW before sending"})).toHaveFocus();expect(scroll).toHaveBeenCalledTimes(2);
});

const taxDetails = {
  jurisdiction_code: "TC-FICTION", jurisdiction_label: "Fictional TC jurisdiction",
  category_code: "tc-board", category_label: "Fictional boarding",
  treatment: "taxable", rate_basis_points: 625, taxable_base_cents: 10000,
  tax_cents: 625, total_cents: 10625, currency: "USD",
};
const taxReviewVersion = "b".repeat(64);
const taxReviewPath = "/invoices/source-review/tax-review";
const reviewTerms = () => ({
  owner_name: invoice.owner_name, horse_name: invoice.horse_name || null,
  issue_date: invoice.issue_date, due_date: invoice.due_date,
  items: invoice.items.map(line => ({ ...line, amount: line.quantity * line.unit_amount })),
});

function taxDraft() {
  Object.assign(invoice, { due_date: "2099-11-02", subtotal: 110, discount: 10, total: 100,
    items: [{ description: "Fictional board", quantity: 1, unit_amount: 110 }] });
}

function mockTaxReview(readTaxReview) {
  const ordinaryGet = api.get.getMockImplementation();
  api.get.mockImplementation(path => {
    if (path === "/billing/aging-basis") return Promise.resolve({ data: { ...basis, tax_review_required: true } });
    if (path === taxReviewPath) return readTaxReview();
    return ordinaryGet(path);
  });
}

test("Billing reviews fictional facility tax before sending the saved draft", async () => {
  taxDraft();
  mockTaxReview(() => Promise.resolve({ data: { tax_details: taxDetails, tax_review_version: taxReviewVersion, reviewed_invoice: reviewTerms() } }));
  show();
  await openReview();
  const review = within(await screen.findByRole("dialog", { name: "Review invoice INV-REVIEW before sending" }));
  expect(await review.findByText("Fictional TC jurisdiction")).toBeVisible();
  expect(review.getByText("Fictional boarding")).toBeVisible();
  for (const amount of ["$100.00", "$6.25", "$106.25"]) {
    expect(review.getByText(amount, { exact: true })).toBeVisible();
  }
  expect(invoicePosts()).toHaveLength(0);
  expect(review.getByRole("button", { name: "Send invoice" })).toBeDisabled();
  await userEvent.click(review.getByRole("checkbox", { name: /reviewed the invoice due date and facility timezone/i }));
  await userEvent.click(review.getByRole("checkbox", { name: /reviewed.*tax details/i }));
  await userEvent.click(review.getByRole("button", { name: "Send invoice" }));
  await waitFor(() => expect(invoicePosts()).toEqual([
    ["/invoices/source-review/send", expect.objectContaining({
      request_id: expect.any(String), aging_basis_version: basis.basis_version, tax_review_version: taxReviewVersion,
    })],
  ]));
});

test("Billing holds Send when draft tax details are missing", async () => {
  taxDraft();
  mockTaxReview(() => Promise.reject({ response: { status: 409, data: { detail: "Tax details are unavailable" } } }));
  show();
  await openReview();
  const review = within(await screen.findByRole("dialog", { name: "Review invoice INV-REVIEW before sending" }));
  expect(await review.findByText("Tax details are unavailable")).toBeVisible();
  await userEvent.click(review.getByRole("checkbox", { name: /reviewed the invoice due date and facility timezone/i }));
  expect(review.getByRole("button", { name: "Send invoice" })).toBeDisabled();
  expect(invoicePosts()).toHaveLength(0);
});

test("Billing keeps the historical total and PDF available when tax details were never recorded", async () => {
  taxDraft();
  invoice = { ...invoice, id: "historical-tax", invoice_number: "INV-HISTORICAL", status: "paid",
    total: 106.25, tax_amount: 6.25, tax_rate: 6.25,
    issued_document: { id: "document-old", sha256: "c".repeat(64) } };
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("invoice-expand-historical-tax"));
  const detail = within(screen.getByTestId("invoice-detail-historical-tax"));
  expect(detail.getByRole("button", { name: "Download invoice PDF" })).toBeEnabled();
  expect(within(screen.getByTestId("invoice-original-amount-historical-tax")).getByText("$106.25", { exact: true })).toBeVisible();
  expect(detail.getByText("Tax details were not recorded")).toBeVisible();
  expect(invoicePosts()).toHaveLength(0);
});

async function fillTaxSettings(settings) {
  for (const [name, value] of [
    ["Jurisdiction code", "TC-FICTION"], ["Jurisdiction name", "Fictional TC jurisdiction"],
    ["Category code", "tc-board"], ["Category name", "Fictional boarding"],
    ["Effective from", "2026-01-01"], ["Effective through", "2027-12-31"], ["Tax rate (%)", "6.25"],
  ]) {
    fireEvent.change(settings.getByLabelText(name), { target: { value } });
  }
  await userEvent.selectOptions(settings.getByLabelText("Tax treatment"), "taxable");
}

test("Billing publishes and updates the selected facility tax source with its reviewed version", async () => {
  const path = "/billing/facility-tax-source";
  const ordinaryGet = api.get.getMockImplementation();
  let current = null;
  api.get.mockImplementation((url, ...args) => url === path
    ? Promise.resolve({ data: current }) : ordinaryGet(url, ...args));
  api.post.mockImplementation(async (url, body) => {
    if (url !== path) throw Error("Unexpected write");
    current = { ...body, barn_id: "barn-a", version: (current?.version || 0) + 1 };
    return { data: current };
  });
  show();
  await userEvent.click(await screen.findByRole("button", { name: "Facility tax settings" }));
  const settings = within(await screen.findByRole("region", { name: "Facility tax settings" }));
  await fillTaxSettings(settings);
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(settings.getByRole("button", { name: "Publish tax version" }));
  expect(await settings.findByText("Current version 1")).toBeVisible();
  fireEvent.change(settings.getByLabelText("Tax rate (%)"), { target: { value: "8.00" } });
  await userEvent.click(settings.getByRole("button", { name: "Publish tax version" }));
  expect(await settings.findByText("Current version 2")).toBeVisible();
  expect(api.post.mock.calls).toEqual([
    [path, expect.objectContaining({ expected_version: null, rate_basis_points: 625, request_id: expect.any(String) })],
    [path, expect.objectContaining({ expected_version: 1, rate_basis_points: 800, request_id: expect.any(String) })],
  ]);
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
});

test.each(["current", "unavailable"])(
  "Billing recovers a publication receipt and reads current settings separately (%s)",
  async refresh => {
    mockUser = { ...mockUser, home_barn_id: "barn-home", home_role: "horse_owner" };
    const path = "/billing/facility-tax-source";
    const v1 = { ...taxDetails, barn_id: "barn-a", version: 1,
      effective_from: "2026-01-01", effective_through: "2027-12-31" };
    const v2 = { ...v1, version: 2, rate_basis_points: 800, category_label: "Later fictional boarding" };
    const ordinaryGet = api.get.getMockImplementation();
    let published = false;
    let failRefresh = refresh === "unavailable";
    api.get.mockImplementation((url, ...args) => {
      if (url !== path) return ordinaryGet(url, ...args);
      if (published && failRefresh) return Promise.reject({ response: { status: 503 } });
      return Promise.resolve({ data: published ? v2 : null });
    });
    api.post.mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValueOnce({ data: v1 });
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Facility tax settings" }));
    const settings = within(screen.getByRole("region", { name: "Facility tax settings" }));
    await fillTaxSettings(settings);
    await userEvent.click(settings.getByRole("button", { name: "Publish tax version" }));
    expect(await settings.findByText(/Publication is unconfirmed/i)).toBeVisible();
    const [firstPath, firstCommand] = api.post.mock.calls[0];
    expect(firstPath).toBe(path);
    expect(firstCommand).toMatchObject({ expected_barn_id: "barn-a", expected_version: null, rate_basis_points: 625 });
    expect(firstCommand.request_id).toBeTruthy();
    published = true;

    await userEvent.click(settings.getByRole("button", { name: /publish tax version|retry publication/i }));
    await waitFor(() => expect(api.post.mock.calls).toEqual([[path, firstCommand], [path, firstCommand]]));
    if (refresh === "unavailable") {
      expect(await screen.findByText(/current tax version unavailable/i)).toBeVisible();
      expect(screen.queryByText("Current version 1")).not.toBeInTheDocument();
      const publish = screen.queryByRole("button", { name: "Publish tax version" });
      if (publish) expect(publish).toBeDisabled();
      failRefresh = false;
      await userEvent.click(screen.getByRole("button", { name: /retry current tax settings/i }));
    }
    expect(await screen.findByText("Current version 2")).toBeVisible();
    expect(screen.getByText(/published version 1/i)).toBeVisible();
    expect(screen.queryByText("Current version 1")).not.toBeInTheDocument();
    const currentSettings = within(screen.getByRole("region", { name: "Facility tax settings" }));
    expect(currentSettings.getByLabelText("Category name")).toHaveValue("Later fictional boarding");
    expect(currentSettings.getByLabelText("Tax rate (%)")).toHaveValue(8);
    expect(currentSettings.getByRole("button", { name: "Publish tax version" })).toBeEnabled();
    expect(api.get.mock.calls.filter(([url]) => url === path).length).toBeGreaterThanOrEqual(refresh === "current" ? 2 : 3);
    expect(api.post).toHaveBeenCalledTimes(2);
  },
);

test("Billing with a trainer role in the selected facility offers no facility tax publication", async () => {
  mockUser = { ...mockUser, role: "trainer", home_role: "barn_manager", home_barn_id: "barn-home" };
  show();
  expect(await screen.findByRole("heading", { name: "All Invoices" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Facility tax settings" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/facility-tax-source");
  expect(api.post).not.toHaveBeenCalled();
});

test("Billing sends the version of the payer, horse, dates and lines visible in the current server review", async () => {
  taxDraft();
  invoice = { ...invoice, owner_name: "Earlier list payer", horse_name: "Earlier list horse" };
  const reviewed = {
    owner_name: "Current review payer", horse_name: "Current review horse",
    issue_date: "2099-10-18", due_date: "2099-11-03",
    items: [{ description: "Current reviewed boarding line", quantity: 2, unit_amount: 55, amount: 110 }],
  };
  const currentVersion = "d".repeat(64);
  mockTaxReview(() => Promise.resolve({ data: {
    tax_details: taxDetails, tax_review_version: currentVersion, reviewed_invoice: reviewed,
  } }));
  show();
  await openReview();
  const dialog = await screen.findByRole("dialog", { name: "Review invoice INV-REVIEW before sending" });
  const review = within(dialog);
  expect(await review.findByText("$106.25", { exact: true })).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(taxReviewPath);
  expect(review.getByText(/Current review payer/)).toBeVisible();
  expect(review.getByText(/Current review horse/)).toBeVisible();
  expect(dialog).toHaveTextContent(/2099-10-18|Oct(?:ober)? 18, 2099/i);
  expect(dialog).toHaveTextContent(/2099-11-03|Nov(?:ember)? 3, 2099/i);
  const line = within(review.getByRole("row", { name: /Current reviewed boarding line/ }));
  for (const text of ["Current reviewed boarding line", "2", "$55.00", "$110.00"]) {
    expect(line.getByText(text, { exact: true })).toBeVisible();
  }
  expect(dialog).not.toHaveTextContent(/Earlier list payer|Earlier list horse|2099-11-02/);
  expect(invoicePosts()).toHaveLength(0);
  await userEvent.click(review.getByRole("checkbox", { name: /reviewed the invoice due date and facility timezone/i }));
  await userEvent.click(review.getByRole("checkbox", { name: /reviewed.*tax details/i }));
  await userEvent.click(review.getByRole("button", { name: "Send invoice" }));
  await waitFor(() => expect(invoicePosts()).toEqual([
    ["/invoices/source-review/send", expect.objectContaining({
      aging_basis_version: basis.basis_version, tax_review_version: currentVersion,
    })],
  ]));
});

async function confirmRound3Send(panel) {
  await userEvent.click(panel.getByRole("checkbox", { name: /reviewed the invoice due date and facility timezone/i }));
  await userEvent.click(panel.getByRole("checkbox", { name: /reviewed.*tax details/i }));
  await userEvent.click(panel.getByRole("button", { name: "Send invoice" }));
}

test.each([
  ["first equal name", "Equal Payer", "first@example.invalid"],
  ["second equal name", "Equal Payer", "second@example.invalid"],
  ["unnamed with chooser email", null, "second@example.invalid"],
  ["unidentifiable", null, null],
])("round3 Send identifies the reviewed payer (%s)", async (scenario, name, email) => {
  taxDraft();
  invoice = { ...invoice, owner_name: "Old list payer" };
  const reviewedVersion = (scenario === "first equal name" ? "e" : "f").repeat(64);
  mockTaxReview(() => Promise.resolve({ data: {
    tax_details: taxDetails, tax_review_version: reviewedVersion,
    reviewed_invoice: { ...reviewTerms(), owner_name: name, owner_email: email },
  } }));
  show();
  await openReview();
  const review = within(await screen.findByRole("dialog", { name: /Review invoice INV-REVIEW/ }));
  if (!email) {
    await waitFor(() => expect(review.getByText(/payer.*(unavailable|identify|identification)|name unavailable|tax details are unavailable/i)).toBeVisible());
    await userEvent.click(review.getByRole("checkbox", { name: /reviewed the invoice due date and facility timezone/i }));
    const taxCheck = review.queryByRole("checkbox", { name: /reviewed.*tax details/i });
    if (taxCheck && !taxCheck.disabled) await userEvent.click(taxCheck);
    expect(review.getByRole("button", { name: "Send invoice" })).toBeDisabled();
    expect(invoicePosts()).toHaveLength(0);
  } else {
    expect(await review.findByText((_, element) => [...element.childNodes].some(node => node.nodeType === 3 && node.textContent.includes(email)))).toBeVisible();
    if (name) expect(review.getByText(/Equal Payer/)).toBeVisible();
    expect(review.queryByText(/Old list payer/)).not.toBeInTheDocument();
    expect(review.queryByText(new RegExp(email.startsWith("first") ? "second@example" : "first@example"))).not.toBeInTheDocument();
    await confirmRound3Send(review);
    const [[url, command]] = invoicePosts();
    expect(url).toBe("/invoices/source-review/send");
    expect(command.tax_review_version).toBe(reviewedVersion);
    expect(command.request_id).toBeTruthy();
  }
});

test.each(["definitive", "uncertain"])("round3 Send recovers according to the %s outcome", async outcome => {
  taxDraft();
  const freshVersion = "e".repeat(64);
  let reviewVersion = taxReviewVersion;
  mockTaxReview(() => Promise.resolve({ data: {
    tax_details: taxDetails, tax_review_version: reviewVersion,
    reviewed_invoice: { ...reviewTerms(), owner_email: "owner@example.invalid" },
  } }));
  const refusal = { response: { status: 409, data: { detail: {
    code: "invoice_responsibility_changed", message: "Billing responsibility changed. Review the current assignment.",
  } } } };
  api.post.mockRejectedValueOnce(outcome === "definitive" ? refusal : new Error("Synthetic lost response"));
  show();
  await openReview();
  const dialog = () => screen.findByRole("dialog", { name: /Review invoice INV-REVIEW/ });
  await confirmRound3Send(within(await dialog()));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.warning).not.toHaveBeenCalled();
  const [[firstPath, first]] = invoicePosts();
  expect(first.tax_review_version).toBe(taxReviewVersion);
  reviewVersion = freshVersion;
  api.post.mockResolvedValueOnce({ data: {
    invoice_number: "INV-REVIEW", status: "open", delivery_state: "notification_unknown", delivery: null,
  } });
  if (outcome === "definitive") {
    expect(screen.queryByText(/outcome needs confirmation/i)).not.toBeInTheDocument();
    expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/responsibility|review/i));
    await userEvent.click(screen.getByTestId("send-source-review"));
    const reopened = within(await dialog());
    expect(reopened.getByRole("button", { name: "Send invoice" })).toBeDisabled();
    await confirmRound3Send(reopened);
    const [, [path, corrected]] = invoicePosts();
    expect(path).toBe(firstPath);
    expect(corrected.tax_review_version).toBe(freshVersion);
    expect(corrected.request_id).toBeTruthy();
    expect(corrected.request_id).not.toBe(first.request_id);
  } else {
    expect(screen.getByText(/outcome needs confirmation/i)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Retry original Send" }));
    await waitFor(() => expect(invoicePosts()).toEqual([[firstPath, first], [firstPath, first]]));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.get.mock.calls.filter(([path]) => path === taxReviewPath)).toHaveLength(1);
  }
});


test.each(["colliding", "distinct"])("round4 New Invoice shows actionable payer choices when labels are %s", async scenario => {
  // Colliding is intended red. Distinct email and two assignments for one payer are controls.
  const both = [
    { id: "payer-one", full_name: "Alex Payer", email: "alex@example.invalid", role: "horse_owner" },
    { id: "payer-two", full_name: " Alex   PAYER ", email: scenario === "colliding" ? " ALEX@EXAMPLE.INVALID " : "second@example.invalid", role: "parent" },
  ];
  const assignments = ["Boarding", "Lessons"].map(terms => ({
    ...both[0], payer_assignment_id: `assignment-${terms}`, payer_assignment_version: 1, reviewed_terms: terms,
  }));
  const rows = scenario === "colliding" ? both : [...both, ...assignments];
  const ordinaryGet = api.get.getMockImplementation();
  api.get.mockImplementation(path => path === "/invoices/payers"
    ? Promise.resolve({ data: rows }) : ordinaryGet(path));
  show();
  await userEvent.click(await screen.findByTestId("new-invoice-toggle"));
  const chooser = screen.getByRole("combobox", { name: "Bill to" });
  await waitFor(() => expect(chooser).toHaveAttribute("aria-busy", "false"));
  const actions = within(chooser).getAllByRole("option").filter(option => option.value && !option.disabled);
  if (scenario === "colliding") {
    expect(actions).toHaveLength(0);
    expect(screen.getByText(/payer.*(indistinguishable|same|match|identify)|distinguish.*payer/i)).toBeVisible();
  } else {
    expect(actions.map(option => option.value)).toEqual(expect.arrayContaining([
      "payer-one", "payer-two", "assignment-Boarding", "assignment-Lessons",
    ]));
    expect(within(chooser).getByRole("option", { name: /second@example\.invalid/i })).toBeEnabled();
    expect(within(chooser).getByRole("option", { name: /boarding/i })).toBeEnabled();
    expect(within(chooser).getByRole("option", { name: /lessons/i })).toBeEnabled();
  }
  expect(chooser).not.toHaveTextContent(/payer-one|payer-two|assignment-Boarding|assignment-Lessons/);
  expect(invoicePosts()).toHaveLength(0);
});

test("round4 Send explains an indistinguishable reviewed payer and withholds approval", async () => {
  // Intended red for the actionable review refusal. The disabled Send is a control.
  taxDraft();
  mockTaxReview(() => Promise.reject({ response: { status: 409, data: { detail: {
    code: "invoice_payer_unidentifiable",
    message: "Eligible payers have the same displayed identity. Review the payer choices before sending.",
  } } } }));
  show();
  await openReview();
  const review = within(await screen.findByRole("dialog", { name: /Review invoice INV-REVIEW/ }));
  expect(await review.findByRole("alert")).toHaveTextContent(/payer/i);
  expect(review.getByRole("button", { name: "Send invoice" })).toBeDisabled();
  expect(invoicePosts()).toHaveLength(0);
  expect(review.getByRole("alert")).toHaveTextContent(/(same|distinguish|identical|match).*(choices|select|resolve|contact|change|review)/i);
});

test.each(["current", "other-command", "current-unsent", "other-command-unsent"])("round4 refreshed Billing uses only %s pending delivery evidence", async scope => {
  const unsent = scope.endsWith("-unsent");
  const current = scope.startsWith("current");
  invoice = { ...invoice, status: "open", sent_at: "2099-10-17T18:00:00Z",
    last_delivery: { protocol: "invoice-channels-v1", request_id: "current-send", inbox: false,
      in_app: { status: "pending" }, email: { status: "pending" } },
    email_delivery: { protocol: "invoice-email-delivery-v1",
      request_id: current ? "current-send" : "old-send", status: unsent ? "not_sent" : "awaiting_receipt",
      awaiting_receipt: unsent ? 0 : 1, not_sent: unsent ? 1 : 0, delivered: 0, bounced: 0 } };
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("invoice-expand-source-review"));
  const status = screen.getByTestId("invoice-notice-source-review");
  expect(status).not.toHaveTextContent(/delivered to|invoice (was )?viewed/i);
  if (scope === "current-unsent") {
    expect(status).toHaveTextContent(/email (was )?not sent/i);
    expect(status).not.toHaveTextContent(/disabled|sandbox|failed|held|accepted|email pending confirmation/i);
  } else if (current) {
    expect(status).toHaveTextContent(/accepted.*(delivery.*(pending|not confirmed|unconfirmed)|awaiting.*delivery)/i);
  } else {
    expect(status).toHaveTextContent(/email pending confirmation/i);
    expect(status).not.toHaveTextContent(/accepted|email (was )?not sent/i);
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("round4 paid invoice checks only its retained original Send command", async () => {
  // Intended red. The other paid row has no recoverable command or Send action.
  taxDraft();
  invoice = { ...invoice, status: "paid", total: 106.25, tax_details: taxDetails };
  const other = { ...invoice, id: "other-paid", invoice_number: "INV-OTHER" };
  const ordinaryGet = api.get.getMockImplementation();
  api.get.mockImplementation(path => path === "/invoices"
    ? Promise.resolve({ data: [invoice, other] }) : ordinaryGet(path));
  const original = { request_id: "original-paid-send", tax_review_version: taxReviewVersion,
    aging_basis_version: basis.basis_version };
  mockSendRestore = { attempts: { [invoice.id]: original } };
  api.post.mockResolvedValueOnce({ data: { ...invoice, status: "open",
    delivery: null, delivery_state: "notification_unknown" } });
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  const otherRow = within(screen.getByTestId("invoice-row-other-paid"));
  expect(otherRow.queryByRole("button", { name: /check.*(send|receipt|original|notification)|^send/i })).not.toBeInTheDocument();
  const row = within(screen.getByTestId("invoice-row-source-review"));
  expect(row.queryByRole("button", { name: /^send( again)?$|record payment/i })).not.toBeInTheDocument();
  expect(row.queryByRole("button", { name: "Retry original Send" })).not.toBeInTheDocument();
  const check = await row.findByRole("button", { name: /check.*(send|receipt|original|notification)/i });
  await userEvent.click(check);
  await waitFor(() => expect(api.post.mock.calls).toEqual([
    ["/invoices/source-review/send", original, { params: { receipt_only: true } }],
  ]));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith(expect.stringMatching(/(notification|outcome).*(unavailable|unknown)/i)));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test.each([0, 4])("round6 refreshed Billing counts accepted and unsent email with %i unknown", async unknown => {
  invoice = { ...invoice, status: "open", sent_at: "2099-10-17T18:00:00Z",
    last_delivery: { protocol: "invoice-channels-v1", request_id: "current-send", inbox: false,
      in_app: { status: "pending" }, email: { status: "pending" } },
    email_delivery: { protocol: "invoice-email-delivery-v1", request_id: "current-send", status: "partial",
      awaiting_receipt: 2, not_sent: 3, unknown, delivered: 0, bounced: 0, conflicting: 0, held: 0 } };
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  await userEvent.click(screen.getByTestId("invoice-expand-source-review"));
  const status = screen.getByTestId("invoice-notice-source-review");
  expect(status).toHaveTextContent(/2(?: recipients?)? accepted.*(awaiting|unconfirmed|not confirmed)/i);
  expect(status).toHaveTextContent(/3(?: recipients?)? (?:were )?not sent/i);
  if (unknown) {
    expect(status).toHaveTextContent(/4(?: recipients?)? (?:remain )?(?:unknown|unconfirmed)/i);
  } else {
    expect(status).not.toHaveTextContent(/other recipients remain unconfirmed|(?:\d+ )?(?:outcomes? )?unknown/i);
  }
  expect(status).not.toHaveTextContent(/\b[1-9]\d* delivered|disabled|sandbox|failed|held/i);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([
  ["retained-403", "open", 403, true, true],
  ["retained-404", "overdue", 404, true, true],
  ["retained-rejected", "open", 409, true, false],
  ["initial-denied", "open", 403, false, false],
  ["initial-uncertain", "open", null, false, true],
])("round6 %s keeps a Send key only when the outcome remains unknown", async (scenario, status, errorStatus, retained, keep) => {
  const path = "/invoices/source-review/send";
  const original = { request_id: "original-notification-send" };
  invoice = { ...invoice, status, due_date: "2099-11-02", sent_at: "2099-10-17T18:00:00Z" };
  if (retained) mockSendRestore = { attempts: { [invoice.id]: original } };
  const detail = errorStatus === 409 ? { code: "invoice_send_rejected" }
    : errorStatus === 404 ? "Invoice not found" : "Barn staff only";
  api.post.mockRejectedValueOnce(errorStatus
    ? { response: { status: errorStatus, data: { detail } } } : new Error("Synthetic lost Send response"));

  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  const row = within(screen.getByTestId("invoice-row-source-review"));
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(await row.findByRole("button", { name: retained ? "Retry original Send" : "Send again" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  const body = retained ? original : { request_id: expect.any(String) };
  expect(api.post.mock.calls).toEqual([[path, body]]);
  const [, submitted] = api.post.mock.calls[0];
  expect(submitted.request_id).toBeTruthy();
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.warning).not.toHaveBeenCalled();

  if (keep) {
    const check = await row.findByRole("button", { name: "Check original Send receipt" });
    await waitFor(() => expect(check).toBeEnabled());
    expect(api.post).toHaveBeenCalledTimes(1);
    api.post.mockResolvedValueOnce({ data: { ...invoice,
      delivery: { inbox: true, in_app: { status: "created" }, email: { status: "provider_accepted" } } } });
    await userEvent.click(check);
    await waitFor(() => expect(api.post.mock.calls).toEqual([
      [path, submitted], [path, submitted, { params: { receipt_only: true } }],
    ]));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(expect.stringMatching(/in-app notice created.*delivery is not confirmed/i)));
  } else {
    expect(await row.findByRole("button", { name: "Send again" })).toBeEnabled();
    expect(row.queryByRole("button", { name: /original Send/ })).not.toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  }
});

test.each(["draft", "open", "overdue"])("round5 %s checks a missing Send receipt before a deliberate retry", async status => {
  const path = "/invoices/source-review/send";
  const original = {
    request_id: "retained-original-send",
    ...(status === "draft" ? { tax_review_version: taxReviewVersion, aging_basis_version: basis.basis_version } : {}),
  };
  invoice = { ...invoice, status, due_date: "2099-11-02",
    ...(status === "draft" ? {} : { sent_at: "2099-10-17T18:00:00Z" }) };
  mockSendRestore = { attempts: { [invoice.id]: original } };
  api.post.mockRejectedValueOnce({ response: { status: 409, data: {
    detail: "The original Send receipt is unavailable for this invoice.",
  } } });

  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  const row = within(screen.getByTestId("invoice-row-source-review"));
  expect(api.post).not.toHaveBeenCalled();
  await userEvent.click(await row.findByRole("button", { name: "Check original Send receipt" }));
  await waitFor(() => expect(api.post.mock.calls).toEqual([[path, original, { params: { receipt_only: true } }]]));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/receipt.*(unavailable|unconfirmed|not found)/i)));
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.warning).not.toHaveBeenCalled();

  const retry = await row.findByRole("button", { name: "Retry original Send" });
  const effect = status === "draft" ? /issu(e|ance|ing)/i : /notif(y|ication)/i;
  expect(retry).toHaveAccessibleDescription(effect);
  api.post.mockResolvedValueOnce({ data: { ...invoice, status: "open",
    delivery: null, delivery_state: "notification_unknown" } });
  await userEvent.click(retry);
  await waitFor(() => expect(api.post.mock.calls).toEqual([
    [path, original, { params: { receipt_only: true } }],
    [path, original],
  ]));
});

test("round5 checking an open invoice's recorded Send receipt does not start another Send as the row becomes paid", async () => {
  const path = "/invoices/source-review/send";
  const original = { request_id: "retained-recorded-send" };
  invoice = { ...invoice, status: "open", due_date: "2099-11-02", sent_at: "2099-10-17T18:00:00Z" };
  mockSendRestore = { attempts: { [invoice.id]: original } };
  const receipt = { ...invoice, delivery: { inbox: true, in_app: { status: "created" },
    email: { status: "provider_accepted" } } };
  api.post.mockImplementationOnce(async () => {
    invoice = { ...invoice, status: "paid" };
    return { data: receipt };
  });
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  const row = within(screen.getByTestId("invoice-row-source-review"));
  await userEvent.click(await row.findByRole("button", { name: "Check original Send receipt" }));
  await waitFor(() => expect(api.post.mock.calls).toEqual([[path, original, { params: { receipt_only: true } }]]));
  await waitFor(() => expect(toast.success.mock.calls.flat().join(" ")).toMatch(/in-app notice created.*delivery is not confirmed/i));
  expect(await row.findByText("Paid", { exact: true })).toBeVisible();
  expect(row.queryByRole("button", { name: /^(check original send receipt|retry original send|send( again)?)$/i })).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["attachment-refusal", "uncertain"])("round4 restored attachment Send recovers after %s", async outcome => {
  // Definitive 422 is intended red. A lost response retains the exact command.
  taxDraft();
  const file = { id: "file-1", name: "Boarding terms.pdf", type: "application/pdf", size: 300, sha256: "a".repeat(64) };
  invoice = { ...invoice, attachments: [file], attachment_version: 2 };
  const original = { request_id: "original-attachment-send", attachment_review_hash: "b".repeat(64),
    tax_review_version: taxReviewVersion, aging_basis_version: basis.basis_version };
  const freshHash = "c".repeat(64);
  const freshVersion = "d".repeat(64);
  mockSendRestore = { attempts: { [invoice.id]: original } };
  const path = "/invoices/source-review/send";
  const attachmentPath = "/invoices/source-review/attachment-review";
  const ordinaryGet = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === attachmentPath ? Promise.resolve({ data: {
    invoice_id: invoice.id, attachments: invoice.attachments, attachment_version: invoice.attachment_version,
    payer: { id: "owner", display_name: "Current Reviewed Payer" }, attachment_review_hash: freshHash,
  } }) : ordinaryGet(url));
  mockTaxReview(() => Promise.resolve({ data: {
    tax_details: taxDetails, tax_review_version: freshVersion, reviewed_invoice: reviewTerms(),
  } }));
  api.post.mockRejectedValueOnce(outcome === "attachment-refusal" ? { response: { status: 422, data: { detail: {
    code: "invoice_attachment_review_required", message: "Review the current attachments and payer before sending this invoice.",
  } } } } : new Error("Synthetic lost response"));
  show();
  await userEvent.click(await screen.findByTestId("invoice-group-toggle-owner"));
  const row = within(screen.getByTestId("invoice-row-source-review"));
  await userEvent.click(row.getByRole("button", { name: "Retry original Send" }));
  await waitFor(() => expect(toast.error).toHaveBeenCalled());
  expect(invoicePosts()).toEqual([[path, original]]);
  expect(toast.success).not.toHaveBeenCalled();
  expect(toast.warning).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Working…" })).not.toBeInTheDocument());
  await userEvent.click(row.getByRole("button", { name: outcome === "uncertain" ? "Retry original Send" : "Send" }));
  if (outcome === "uncertain") {
    await waitFor(() => expect(invoicePosts()).toEqual([[path, original], [path, original]]));
    expect(api.get).not.toHaveBeenCalledWith(attachmentPath);
    expect(api.get).not.toHaveBeenCalledWith(taxReviewPath);
  } else {
    expect(await screen.findByText("Recipient: Current Reviewed Payer")).toBeVisible();
    const approve = screen.getByRole("checkbox", { name: /approve sharing/i });
    expect(approve).not.toBeChecked();
    expect(invoicePosts()).toEqual([[path, original]]);
    await userEvent.click(approve);
    await userEvent.click(screen.getByRole("button", { name: "Continue to send" }));
    await confirmRound3Send(within(await screen.findByRole("dialog", { name: /Review invoice INV-REVIEW/ })));
    const [, [target, corrected]] = invoicePosts();
    expect(target).toBe(path);
    expect(corrected).toMatchObject({ attachment_review_hash: freshHash, tax_review_version: freshVersion });
    expect(corrected.request_id).toBeTruthy();
    expect(corrected.request_id).not.toBe(original.request_id);
  }
});
