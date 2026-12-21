import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import MyBills from "./MyBills";
import { api } from "../lib/api";
let mockUser;
const mockRefresh = jest.fn();
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: mockRefresh }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({
  status: "ready", ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true),
}) }));
const view = () => <MemoryRouter initialEntries={["/my-bills"]}><MyBills /></MemoryRouter>;

test.each(["checking", "paid"])("return payment=%s only enables bounded reads for checking", async payment => {
  jest.useFakeTimers();
  try {
    let trainerReads = 0;
    const invoice = { id: "trainer-return", owner_id: "mixed", invoice_number: "Return", status: "open", total: 100, currency: "USD", items: [], financial_projection: { settlement_status: "processing", collectable: false, remaining_service_amount_cents: 10000 } };
    api.get.mockImplementation(url => Promise.resolve({ data: url === "/billing/capabilities" ? { my_bills: false, trainer_invoices: true }
      : url === "/billing/trainer-invoices" ? [{ ...invoice, status: ++trainerReads > 1 ? "paid" : "open" }] : [] }));
    render(<MemoryRouter initialEntries={[`/my-bills?payment=${payment}`]}><MyBills /></MemoryRouter>);
    await act(async () => {});
    expect(screen.getByText(/USD 100.00 · open/)).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(5000); });
    expect(trainerReads).toBe(payment === "checking" ? 2 : 1); expect(api.post).not.toHaveBeenCalled();
  } finally { jest.clearAllTimers(); jest.useRealTimers(); }
});

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "mixed", role: "barn_manager", barn_id: "barn", minor_status: "adult" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: true, manage_invoices: true, trainer_invoices: true } });
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [{ id: "personal", status: "open", total: 50, due_date: "2099-01-01" }] });
    if (url.endsWith("payment-options")) return Promise.resolve({ data: { rails: [] } });
    // Barn credit answers 404 while FINANCE_FEATURES does not name barn_credit, as in production by default.
    if (url === "/billing/my-barn-credit" || url === "/billing/barn-credit-transfers") return Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: [] });
  });
  api.post.mockResolvedValue({ data: {} });
});

// FF-34-R004 PR 1: the payer's barn credit card. Credit stays with the barn it was paid to, so it shows even when the
// payer has no current bills there; with the switch off (404) the page shows none.
test.each([[true], [false]])("My Bills shows the payer's barn credit whether or not they have current bills (my_bills %s)", async (myBills) => {
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: myBills } });
    if (url === "/billing/my-barn-credit") return Promise.resolve({ data: { barn_id: "barn", balance_cents: 1250, entries: [], other_barns: [] } });
    if (url === "/billing/barn-credit-transfers") return Promise.resolve({ data: { transfers: [] } });
    if (url.endsWith("payment-options")) return Promise.resolve({ data: { rails: [] } });
    return Promise.resolve({ data: [] });
  });
  render(view());
  expect(await screen.findByTestId("barn-credit-balance")).toHaveTextContent("Your credit with this barn: $12.50");
});

test("with barn credit switched off, My Bills shows no barn credit", async () => {
  render(view());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/billing/my-barn-credit", expect.anything()));
  await act(async () => {});
  expect(screen.queryByTestId("barn-credit")).toBeNull();
  expect(screen.queryByTestId("barn-credit-error")).toBeNull();
});

function facilityInvoice(id, state, status, collectionHold, rowFields = {}) {
  return {
    id, status, barn_id: "barn", total: 24, ...rowFields,
    financial_projection: {
      version: "invoice-financial-projection-v1", issuer_kind: "facility", issuer_id: "barn",
      invoice_id: id, currency: "USD", state, collectable: false, collection_hold: collectionHold,
      issued_amount_cents: 2400, remaining_service_amount_cents: state === "history" ? 0 : null,
    },
  };
}

test.each([
  ["open", "A payment attempt needs confirmation before another payment."],
  ["overdue", "Another payment or adjustment needs confirmation. Refresh this bill; do not submit another payment."],
])("a held %s facility invoice shows a pending status and prevents a second checkout on reload", async (status, hold) => {
  const invoice = facilityInvoice("pending", "pending_confirmation", status, hold);
  api.get.mockImplementation(url => Promise.resolve({
    data: url === "/billing/capabilities" ? { my_bills: true }
      : url === "/billing/my-invoices" ? [invoice] : [],
  }));

  for (const visit of [1, 2]) {
    const page = render(view());
    const row = within(await screen.findByTestId("owner-invoice-pending"));
    expect(within(row.getByRole("button", { expanded: false })).getByText("Confirmation pending")).toBeVisible();
    expect(row.getByText(hold)).toBeVisible();
    expect(row.queryByRole("button", { name: /^Pay$/i })).toBeNull();
    expect(api.get.mock.calls.filter(([url]) => url === "/billing/my-invoices")).toHaveLength(visit);
    expect(api.get.mock.calls.some(([url]) => url.endsWith("/fee-preview"))).toBe(false);
    expect(api.post).not.toHaveBeenCalled();
    page.unmount();
  }
});

test("facility invoice rows distinguish a processing bank transfer from a confirmed paid invoice", async () => {
  const processing = facilityInvoice("bank", "pending_settlement", "open",
    "Payment confirmation is pending; do not pay again.", { payment_rail: "bank_transfer", settlement_status: "processing" });
  const paid = facilityInvoice("paid", "history", "paid", null);
  api.get.mockImplementation(url => Promise.resolve({
    data: url === "/billing/capabilities" ? { my_bills: true }
      : url === "/billing/my-invoices" ? [processing, paid] : [],
  }));
  render(view());
  for (const [id, status] of [["bank", "awaiting bank transfer"], ["paid", "paid"]]) {
    const row = within(await screen.findByTestId(`owner-invoice-${id}`));
    expect(row.getByText(status, { exact: true })).toBeVisible();
    expect(row.queryByText("Confirmation pending")).toBeNull();
    expect(row.queryByRole("button", { name: /^Pay$/i })).toBeNull();
  }
  expect(api.post).not.toHaveBeenCalled();
});

test("staff personal page fetches only scoped personal invoice/provider/package endpoints", async () => {
  render(view());
  expect(await screen.findByTestId("owner-invoice-personal")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage invoices" })).toHaveAttribute("href", "/billing");
  const paths = api.get.mock.calls.map(([path]) => path);
  expect(paths).toEqual(expect.arrayContaining(["/billing/my-invoices", "/billing/my-provider-invoices", "/billing/my-package-purchases"]));
  expect(paths).not.toContain("/invoices");
  expect(paths).not.toContain("/provider-invoices");
});

test("an issuer without current trainer-payer eligibility does not make a doomed trainer invoice request", async () => {
  mockUser = { id: "legacy-manager", role: "barn_manager", barn_id: "barn" };
  api.get.mockImplementation(url => url === "/billing/capabilities"
    ? Promise.resolve({ data: { manage_invoices: true, my_bills: false, trainer_invoices: false } })
    : Promise.reject({ response: { status: 409, data: { detail: "The payer must confirm adult billing age eligibility and be available in this facility" } } }));
  render(view());
  expect(await screen.findByText("No current billing responsibility is available for this account.")).toBeInTheDocument();
  await act(async () => {});
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/billing/trainer-invoices");
  expect(screen.queryByText(/Trainer invoice status is unavailable/)).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage invoices" })).toHaveAttribute("href", "/billing");
  expect(api.post).not.toHaveBeenCalled();
});

test("adult acceptance is disabled until the exact responsibility is reviewed and checked", async () => {
  let accepted = false;
  mockUser = { ...mockUser, role: "rider" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: accepted, review_responsibility: !accepted } });
    if (url === "/billing/my-responsibilities") return Promise.resolve({ data: [{ id: "r1", version: 3, status: "pending", issuer_id: "barn", effective_from: "2026-10-01", source_reference: "Contract 7", source_version: "v2", reviewed_terms: "Monthly lessons at the agreed rate." }] });
    return Promise.resolve({ data: [] });
  });
  api.post.mockImplementation(() => { accepted = true; return Promise.resolve({ data: {} }); });
  render(view());
  const button = await screen.findByRole("button", { name: "Accept responsibility" });
  expect(button).toBeDisabled();
  expect(screen.getByText("Monthly lessons at the agreed rate.")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/my-invoices");
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(button);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/billing/responsibilities/r1/accept", { version: 3, accept_responsibility: true },expect.objectContaining({_expectedUser:"mixed",_expectedBarn:"barn"})));
  await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
});

test.each(["unknown", "minor_13_to_17", "under_13"])("%s cannot load any financial projection", (minor_status) => {
  mockUser = { ...mockUser, minor_status };
  render(view());
  expect(screen.getByText("Billing is not available on this account.")).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
});

test("late previous-account capability response never opens the new account's bills", async () => {
  let finish;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; })).mockResolvedValue({ data: { my_bills: false } });
  const { rerender } = render(view());
  mockUser = { id: "new", role: "rider", minor_status: "adult", barn_id: "elsewhere" };
  rerender(view());
  await screen.findByText("No current billing responsibility is available for this account.");
  await act(async () => finish({ data: { my_bills: true } }));
  expect(screen.queryByTestId("owner-billing-card")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/my-invoices");
});

test("late old-account responsibility acceptance cannot refresh the new identity",async()=>{
 let resolve;api.post.mockImplementation(()=>new Promise(r=>{resolve=r;}));
 api.get.mockImplementation(url=>Promise.resolve({data:url==="/billing/capabilities"?{my_bills:false,review_responsibility:true}:url==="/billing/my-responsibilities"?[{id:"r1",version:3,status:"pending",reviewed_terms:"Reviewed terms",source_reference:"agreement"}]:[]}));
 const {rerender}=render(view());await screen.findByRole("button",{name:"Accept responsibility"});fireEvent.click(screen.getByRole("checkbox"));fireEvent.click(screen.getByRole("button",{name:"Accept responsibility"}));
 mockUser={id:"new",role:"rider",minor_status:"adult",barn_id:"other"};rerender(view());
 await act(async()=>resolve({data:{status:"active"}}));expect(mockRefresh).not.toHaveBeenCalled();
});

test("an invoice link expands only its matching authorized current-facility invoice", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=personal&facility_id=barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByTestId("owner-invoice-detail-personal")).toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/invoices/personal");
});

test("an unavailable invoice id cannot load or expand another person's invoice", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=unavailable&facility_id=barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText(/This invoice is not available to your account/)).toBeInTheDocument();
  expect(screen.queryByTestId("owner-invoice-unavailable")).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([url]) => url).some(url => url.includes("unavailable"))).toBe(false);
});

test("a different-facility invoice link leaves context unchanged and explains the authorized switch", async () => {
  render(<MemoryRouter initialEntries={["/my-bills?invoice_id=personal&facility_id=another-barn"]}><MyBills /></MemoryRouter>);
  expect(await screen.findByTestId("invoice-expand-personal")).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByText(/Your current facility has not changed/)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/billing/my-invoices", expect.objectContaining({ _expectedBarn: "barn" }));
  expect(api.get.mock.calls.some(([, config]) => config?._expectedBarn === "another-barn")).toBe(false);
});

const setupEligibility = { status: "confirmation_required", eligible: false, can_confirm: true,
  evidence_method: null, policy_id: "billing-age-self-declaration-v1", reason: "Confirm your own billing eligibility." };

test.each(["confirmation_required", "age_endpoint_failure", "malformed_age_response"])("%s preserves authorized legacy bill and purchase reads while holding trainer/history discovery", async (state) => {
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/age-eligibility") return state === "age_endpoint_failure" ? Promise.reject(new Error("unavailable")) : Promise.resolve({ data: state === "malformed_age_response" ? {} : setupEligibility });
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: true, trainer_agreements: false, historical_bills: false } });
    if (url === "/billing/my-invoices") return Promise.resolve({ data: [{ id: "legacy-invoice", status: "open", total: 50, due_date: "2099-01-01" }] });
    if (url === "/billing/my-package-purchases") return Promise.resolve({ data: [{ id: "legacy-package", package_name: "Previous lesson package", status: "paid", amount_cents: 10000 }] });
    return Promise.resolve({ data: [] });
  });
  render(view());
  expect(await screen.findByTestId("owner-invoice-legacy-invoice")).toBeInTheDocument();
  expect(await screen.findByText("Previous lesson package")).toBeInTheDocument();
  if (state === "confirmation_required") expect(screen.getByRole("heading", { name: "Confirm your billing eligibility" })).toBeInTheDocument();
  else expect(screen.getByText(/Billing eligibility could not be checked/)).toBeInTheDocument();
  const paths = api.get.mock.calls.map(([path]) => path);
  expect(paths).toEqual(expect.arrayContaining(["/billing/my-invoices", "/billing/my-provider-invoices", "/billing/my-package-purchases"]));
  expect(paths).not.toContain("/billing/trainer-invoices"); expect(paths).not.toContain("/billing/my-history");
  expect(screen.queryByRole("link", { name: "Trainer Agreements" })).not.toBeInTheDocument();
});

test("an explicit unknown-age owner receives review guidance, without self-confirmation or financial access", async () => {
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn", minor_status: "unknown" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/age-eligibility"
    ? { ...setupEligibility, status: "review_required", can_confirm: false, reason: "Existing age information requires review." }
    : { my_bills: false, trainer_agreements: false, historical_bills: false } }));
  render(view());
  expect(await screen.findByText("Billing eligibility needs review")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Confirm billing eligibility" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).toEqual(expect.arrayContaining(["/billing/age-eligibility", "/billing/capabilities"]));
  expect(api.get.mock.calls.some(([path]) => /my-invoices|my-provider-invoices|my-package-purchases|trainer-invoices|my-history/.test(path))).toBe(false);
});

test.each(["confirmation_required", "unavailable", "age_endpoint_failure"])("an exact historical capability preserves read-only history while current eligibility is %s", async (state) => {
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn" };
  api.get.mockImplementation((url) => {
    if (url === "/billing/age-eligibility") return state === "age_endpoint_failure" ? Promise.reject(new Error("unavailable"))
      : Promise.resolve({ data: state === "unavailable" ? { ...setupEligibility, status: "unavailable", can_confirm: false } : setupEligibility });
    if (url === "/billing/capabilities") return Promise.resolve({ data: { my_bills: false, trainer_agreements: false, historical_bills: true } });
    if (url === "/billing/my-history") return Promise.resolve({ data: [{ id: "past-invoice", barn_id: "former-barn", invoice_number: "Historical invoice 42", total: 75, status: "paid" }] });
    return Promise.resolve({ data: [] });
  });
  render(view());
  expect(await screen.findByText("Historical invoice 42")).toBeInTheDocument();
  expect(screen.getByText("These records are read only. Historical access does not authorize a payment.")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/billing/my-history", expect.objectContaining({ _expectedUser: "owner", _expectedBarn: "barn" }));
  const paths = api.get.mock.calls.map(([path]) => path);
  expect(paths).not.toContain("/billing/trainer-invoices");
  expect(paths).not.toContain("/billing/my-invoices");
  expect(screen.queryByRole("link", { name: "Trainer Agreements" })).not.toBeInTheDocument();
});

test("confirmed billing eligibility opens authorized ordinary billing but does not invent agreement or history grants", async () => {
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/age-eligibility"
    ? { ...setupEligibility, status: "eligible", can_confirm: false, eligible: true, evidence_method: "self_declared" }
    : url === "/billing/capabilities" ? { my_bills: true, trainer_agreements: false, trainer_invoices: true, historical_bills: false } : [] }));
  render(view());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/billing/trainer-invoices", expect.any(Object)));
  expect(screen.queryByRole("link", { name: "Trainer Agreements" })).not.toBeInTheDocument();
  expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/billing/my-history");
  expect(mockUser.minor_status).toBeUndefined();
});

test("successful billing confirmation announces its scope after refreshing billing access", async () => {
  const requestId = "11111111-2222-4333-8444-555555555555";
  Object.defineProperty(globalThis, "crypto", { configurable: true, value: { randomUUID: () => requestId } });
  mockUser = { id: "owner", role: "horse_owner", barn_id: "barn" };
  let confirmed = false;
  const eligible = { ...setupEligibility, status: "eligible", eligible: true, can_confirm: false, evidence_method: "self_declared" };
  api.get.mockImplementation((url) => Promise.resolve({ data: url === "/billing/age-eligibility" ? confirmed ? eligible : setupEligibility
    : url === "/billing/capabilities" ? { my_bills: true, trainer_agreements: false, historical_bills: false } : [] }));
  api.post.mockImplementation(() => { confirmed = true; return Promise.resolve({ data: { state: "completed", request_id: requestId, eligibility: eligible } }); });
  render(view());
  fireEvent.change(await screen.findByLabelText("Your date of birth"), { target: { value: "1990-01-02" } });
  fireEvent.click(screen.getByRole("checkbox")); fireEvent.click(screen.getByRole("button", { name: "Confirm billing eligibility" }));
  await waitFor(() => expect(mockRefresh).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("Your age declaration is confirmed for billing. Other billing permissions still apply.")).toBeInTheDocument();
  expect(mockUser.minor_status).toBeUndefined();
});

test("round3 My Bills preserves the recorded legacy trainer reconciliation explanation", async () => {
  const reconciliation = "This historical trainer invoice needs an explicit reviewed program and payee binding.";
  const ordinaryGet = api.get.getMockImplementation();
  api.get.mockImplementation((url, ...args) => url === "/billing/my-invoices"
    ? Promise.resolve({ data: [{
      id: "legacy-trainer", barn_id: "barn", created_by_role: "trainer", created_by_user_id: "fictional-trainer",
      invoice_number: "INV-LEGACY", status: "open", total: 50, due_date: "2099-01-01",
      financial_projection: {
        version: "invoice-financial-projection-v1", invoice_id: "legacy-trainer", currency: "USD",
        issuer_kind: "trainer", issuer_id: "fictional-trainer", issued_amount_cents: 5000,
        state: "review_required", collectable: false, collection_hold: reconciliation,
      },
    }] })
    : ordinaryGet(url, ...args));
  render(view());
  expect(await screen.findByText(reconciliation, { exact: true })).toBeVisible();
  expect(screen.queryByTestId("owner-invoice-pay-legacy-trainer")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
