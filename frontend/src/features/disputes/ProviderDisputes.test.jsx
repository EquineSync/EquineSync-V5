// FF-27-R008, provider side: the cases on ProviderInvoices where the provider is the
// respondent, against backend/routes/dispute_cases.py and backend/core/dispute_cases.py.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";
import ProviderInvoices from "../../pages/ProviderInvoices";
import { nextWords } from "./disputeWords";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => {
  const actual = jest.requireActual("../../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() } };
});
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "prov-1", barn_id: "barn", role: "trainer" } }) }));
jest.mock("../../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: (action) => action() }) }));
jest.mock("../../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, clearDisplay: jest.fn() }) }));

const CONFIG = expect.objectContaining({ _expectedUser: "prov-1", _expectedBarn: "barn" });
const INV = { id: "pinv-1", horse_id: "h1", horse_name: "Bella", total: 300, status: "open", created_at: "2026-11-20T10:00:00Z",
  items: [{ description: "Vaccine", amount: 30 }, { description: "Farm call", amount: 270 }] };
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "owner-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [], created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
const RESPONDED = { status: "under_review", responses: [{ text: "Given on the 3rd", at: "2026-12-02T10:00:00Z" }] };
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

let disputesAnswer;
let caseAnswer;
let invoices;
let disputePost;
function serve({ rows = [INV], items = [] } = {}) {
  invoices = rows;
  disputesAnswer = () => Promise.resolve({ data: { items, kinds: ["invoice_dispute", "service_complaint"] } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: { shared_horses: [{ id: "h1", name: "Bella" }], grants: [], entitlements: { capabilities: { recurring_invoices: "locked" } } } });
    if (url === "/service-provider/invoices") return Promise.resolve({ data: invoices });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    if (url === "/disputes") return disputesAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
  disputePost = jest.fn();
  api.post.mockReset();
  api.post.mockImplementation((url, body, config) => (url.startsWith("/disputes") ? disputePost(url, body, config) : Promise.reject(new Error(`unexpected ${url}`))));
  serve();
});

const renderPage = () => render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);

// ---- switched off first ----

test.each([
  ["404, the switch is off", () => Promise.reject(refused(404, "Not found"))],
  ["403", () => Promise.reject(refused(403, "Service provider account required"))],
  ["402", () => Promise.reject(refused(402, { code: "payment_required", message: "Add a payment method to start using EquineSync." }))],
  ["500", () => Promise.reject(refused(500, "Internal Server Error"))],
  ["a network failure", () => Promise.reject(new Error("Network Error"))],
  ["a 200 that is not the list", () => Promise.resolve({ data: [] })],
])("%s: the page shows its invoices and nothing about disputes", async (_, answer) => {
  disputesAnswer = answer;
  renderPage();
  expect(await screen.findByTestId("provider-invoice-pinv-1")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes", expect.objectContaining({ _expectedUser: "prov-1", params: { limit: 200 } })));
  await flush();
  expect(screen.queryByTestId("provider-disputes")).toBeNull();
  expect(screen.queryByText(/dispute/i)).toBeNull();
  expect(disputePost).not.toHaveBeenCalled();
});

test("switched on: an empty list says so, and a case where the provider is the payer is not listed here", async () => {
  serve({ items: [caseRow({ id: "dsp-mine-as-payer", opened_by: "prov-1", respondent_user_id: "prov-2" })] });
  renderPage();
  expect(await screen.findByTestId("provider-disputes-empty")).toHaveTextContent("No disputes about your invoices.");
  expect(screen.getByTestId("provider-disputes")).toHaveTextContent("EquineSync records every step and does not decide.");
  expect(screen.getByTestId("provider-disputes")).toHaveTextContent("You are not notified of new cases or steps");
  expect(screen.queryByTestId("provider-dispute-dsp-mine-as-payer")).toBeNull();
});

// ---- every status: words and who acts next ----

test.each([
  caseRow({ status: "submitted" }),
  caseRow({ status: "received" }),
  caseRow({ status: "awaiting_information" }),
  caseRow({ status: "under_review" }),
  caseRow(RESPONDED),
  caseRow({ ...RESPONDED, kind: "service_complaint", lines: [], protective_hold: false }),
  caseRow({ ...RESPONDED, outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15 } }),
  caseRow({ ...RESPONDED, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "refund" } }),
  caseRow({ ...RESPONDED, outcome: { state: "accepted" }, treatment: { state: "awaiting_confirmation", kind: "credit" } }),
  caseRow({ status: "resolved", closed_at: "2026-12-05T10:00:00Z" }),
  caseRow({ status: "partially_resolved", closed_at: "2026-12-05T10:00:00Z" }),
  caseRow({ status: "withdrawn", closed_at: "2026-12-05T10:00:00Z" }),
])("the provider's list says the status in words and who acts next (%#)", async (row) => {
  serve({ items: [row] });
  renderPage();
  expect(await screen.findByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(row, "provider"));
});

// ---- the provider's steps, each with the body its route takes ----

async function openCase(row, rows = [INV]) {
  serve({ rows, items: [row] });
  renderPage();
  fireEvent.click(await screen.findByTestId(`provider-dispute-toggle-${row.id}`));
  return screen.getByTestId(`dispute-case-${row.id}`);
}
const answered = (over) => Promise.resolve({ data: caseRow(over) });
const type = (testid, value) => fireEvent.change(screen.getByTestId(testid), { target: { value } });

test("acknowledge, then start the review: no body", async () => {
  disputePost.mockReturnValueOnce(answered({ status: "received" })).mockReturnValueOnce(answered({ status: "under_review" }));
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/acknowledge", undefined, CONFIG));
  fireEvent.click(await screen.findByTestId("dispute-review-dsp-1"));
  await waitFor(() => expect(disputePost).toHaveBeenLastCalledWith("/disputes/dsp-1/review", undefined, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Review started.");
});

test("ask for information: {text}, and the payer sees it when they open their disputes", async () => {
  disputePost.mockReturnValueOnce(answered({ status: "awaiting_information", information_requests: [{ question: "Which day?", answer: null }] }));
  await openCase(caseRow({ status: "received" }));
  fireEvent.click(screen.getByTestId("dispute-request-open-dsp-1"));
  expect(screen.getByTestId("dispute-request-dsp-1-text")).toHaveAttribute("maxLength", "1000");
  type("dispute-request-dsp-1-text", "Which day?");
  fireEvent.click(screen.getByTestId("dispute-request-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/request-information", { text: "Which day?" }, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("The payer sees it when they open their disputes.");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the payer, to answer the provider's question.");
});

test("respond: {text}; no outcome can be proposed before a response", async () => {
  disputePost.mockReturnValueOnce(answered(RESPONDED));
  await openCase(caseRow({ status: "under_review" }));
  expect(screen.getByTestId("dispute-needs-response-dsp-1")).toHaveTextContent("Record a response before proposing an outcome.");
  expect(screen.queryByTestId("dispute-outcome-open-dsp-1")).toBeNull();
  fireEvent.click(screen.getByTestId("dispute-response-open-dsp-1"));
  expect(screen.getByTestId("dispute-response-dsp-1-text")).toHaveAttribute("maxLength", "4000");
  type("dispute-response-dsp-1-text", "Given on the 3rd");
  fireEvent.click(screen.getByTestId("dispute-response-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/response", { text: "Given on the 3rd" }, CONFIG));
  expect(await screen.findByTestId("dispute-outcome-open-dsp-1")).toBeInTheDocument();
});

test("add evidence as the provider: {note, links}", async () => {
  disputePost.mockReturnValueOnce(answered({}));
  await openCase(caseRow({ status: "received" }));
  fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
  type("dispute-evidence-dsp-1-note", "Signed visit log");
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-links-add"));
  type("dispute-evidence-dsp-1-links-type-0", "provider_visit");
  type("dispute-evidence-dsp-1-links-id-0", "pvisit_9");
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/evidence", { note: "Signed visit log", links: [{ type: "provider_visit", id: "pvisit_9" }] }, CONFIG));
});

test.each([
  ["a credit names its amount", "partial", "credit", "15", { resolution: "partial", obligation_treatment: "credit", summary: "Credit half the vaccine", amount: 15 }],
  ["a rework carries no amount", "full", "rework", null, { resolution: "full", obligation_treatment: "rework", summary: "Credit half the vaccine" }],
  ["no change pairs only with no change", "no_change", null, null, { resolution: "no_change", obligation_treatment: "no_change", summary: "Credit half the vaccine" }],
])("propose an outcome: %s", async (_, resolution, treatment, amount, body) => {
  disputePost.mockReturnValueOnce(answered({ ...RESPONDED, outcome: { state: "proposed", ...body } }));
  await openCase(caseRow(RESPONDED));
  fireEvent.click(screen.getByTestId("dispute-outcome-open-dsp-1"));
  type("dispute-outcome-dsp-1-resolution", resolution);
  if (treatment) type("dispute-outcome-dsp-1-treatment", treatment);
  if (resolution === "no_change") {
    const options = within(screen.getByTestId("dispute-outcome-dsp-1-treatment")).getAllByRole("option").map((o) => o.value);
    expect(options).toEqual(["no_change"]);
  }
  if (amount) type("dispute-outcome-dsp-1-amount", amount);
  else expect(screen.queryByTestId("dispute-outcome-dsp-1-amount")).toBeNull();
  type("dispute-outcome-dsp-1-summary", " Credit half the vaccine ");
  fireEvent.click(screen.getByTestId("dispute-outcome-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/outcome", body, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Outcome proposed. The payer sees it when they open their disputes.");
});

test("a void is never offered; a refund only on a paid invoice", async () => {
  await openCase(caseRow(RESPONDED));
  fireEvent.click(screen.getByTestId("dispute-outcome-open-dsp-1"));
  const options = within(screen.getByTestId("dispute-outcome-dsp-1-treatment")).getAllByRole("option").map((o) => o.value);
  expect(options).toEqual(["credit", "rework", "other"]);
  expect(screen.getByTestId("dispute-outcome-dsp-1")).toHaveTextContent("A void is not offered here");
  expect(screen.getByTestId("dispute-outcome-dsp-1")).toHaveTextContent("an appeal comes back to you");
});

test("on a paid invoice a refund may be proposed, never a void", async () => {
  await openCase(caseRow(RESPONDED), [{ ...INV, status: "paid", stripe_payment_intent_id: "pi_1" }]);
  fireEvent.click(screen.getByTestId("dispute-outcome-open-dsp-1"));
  const options = within(screen.getByTestId("dispute-outcome-dsp-1-treatment")).getAllByRole("option").map((o) => o.value);
  expect(options).toEqual(["credit", "refund", "rework", "other"]);
});

test("a service complaint has no proposed outcome here, in the server's words", async () => {
  await openCase(caseRow({ ...RESPONDED, kind: "service_complaint", lines: [], protective_hold: false }));
  expect(screen.getByTestId("dispute-complaint-dsp-1")).toHaveTextContent("A service complaint is settled by remedies, each accepted separately.");
  expect(screen.queryByTestId("dispute-outcome-open-dsp-1")).toBeNull();
});

test("while the payer decides, no response, question or outcome is offered", async () => {
  await openCase(caseRow({ ...RESPONDED, outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15 } }));
  expect(screen.getByTestId("dispute-steps-dsp-1")).toHaveTextContent("The payer is deciding on your proposed outcome.");
  expect(screen.queryByTestId("dispute-response-open-dsp-1")).toBeNull();
  expect(screen.queryByTestId("dispute-request-open-dsp-1")).toBeNull();
  expect(screen.queryByTestId("dispute-outcome-open-dsp-1")).toBeNull();
});

// ---- recording the correction ----

const DUE = (kind, amount = null) => caseRow({ ...RESPONDED, outcome: { state: "accepted", resolution: "partial", obligation_treatment: kind, amount },
  treatment: { state: "awaiting_correction", kind } });

test("a credit, rework or other correction: say what was done, with links", async () => {
  disputePost.mockReturnValueOnce(answered({ ...DUE("credit", 15), treatment: { state: "awaiting_confirmation", kind: "credit", note: "Credit on the next invoice" } }));
  await openCase(DUE("credit", 15));
  expect(screen.queryByTestId("dispute-reopen-open-dsp-1")).toBeNull();
  fireEvent.click(screen.getByTestId("dispute-correction-open-dsp-1"));
  type("dispute-correction-dsp-1-note", "Credit on the next invoice");
  fireEvent.click(screen.getByTestId("dispute-correction-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/correction", { note: "Credit on the next invoice", links: [] }, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Correction recorded. The payer confirms it next.");
});

test("a refund correction links the refund made on this page by its billing-action id", async () => {
  const paid = { ...INV, status: "paid", stripe_payment_intent_id: "pi_1" };
  const action = { id: "provider_billing_action_0123456789ab", action: "refund", tier: "provider", invoice_id: "pinv-1", amount_cents: 1500, created_at: "2026-12-04T10:00:00Z" };
  api.post.mockImplementation((url, body, config) => {
    if (url === "/editor-commands/provider_finance/refund") {
      return Promise.resolve({ data: { request_id: body.request_id, adapter: "provider_finance", action: "refund", state: "completed",
        result: { ok: true, stripe_refund_id: "re_1", amount_cents: 1500, status: "paid", action } } });
    }
    return url.startsWith("/disputes") ? disputePost(url, body, config) : Promise.reject(new Error(`unexpected ${url}`));
  });
  disputePost.mockReturnValueOnce(answered({ ...DUE("refund", 15), status: "partially_resolved", closed_at: "2026-12-04T10:05:00Z",
    treatment: { state: "verified", kind: "refund" } }));
  serve({ rows: [paid], items: [DUE("refund", 15)] });
  renderPage();
  fireEvent.click(await screen.findByTestId("provider-invoice-refund-pinv-1"));
  type("provider-invoice-refund-cents", "1500");
  type("provider-invoice-action-reason", "Dispute outcome");
  fireEvent.click(screen.getByTestId("provider-invoice-action-confirm"));
  expect(await screen.findByTestId("provider-invoice-refund-action-pinv-1")).toHaveTextContent("Refund recorded as billing action provider_billing_action_0123456789ab.");
  fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-correction-open-dsp-1"));
  expect(screen.getByTestId("dispute-correction-dsp-1-action")).toHaveValue("provider_billing_action_0123456789ab");
  expect(screen.getByTestId("dispute-correction-dsp-1")).toHaveTextContent("for at least $15.00");
  fireEvent.click(screen.getByTestId("dispute-correction-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/correction",
    { note: null, links: [{ type: "billing_action", id: "provider_billing_action_0123456789ab" }] }, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Correction recorded and checked. The case is closed.");
});

test("a refund correction refused shows the server's words", async () => {
  disputePost.mockImplementationOnce(() => Promise.reject(refused(422, "Link the refund made on this invoice after the outcome was accepted for at least the accepted amount, not one already used to close another case.")));
  await openCase(DUE("refund", 15), [{ ...INV, status: "paid" }]);
  fireEvent.click(screen.getByTestId("dispute-correction-open-dsp-1"));
  type("dispute-correction-dsp-1-action", "provider_billing_action_old");
  fireEvent.click(screen.getByTestId("dispute-correction-dsp-1-send"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Link the refund made on this invoice after the outcome was accepted for at least the accepted amount");
});

test("a refund due on an invoice that is not paid: the provider may reopen it, with {text}", async () => {
  disputePost.mockReturnValueOnce(answered({ ...RESPONDED, outcome: null, treatment: null }));
  await openCase(DUE("refund", 15));
  fireEvent.click(screen.getByTestId("dispute-reopen-open-dsp-1"));
  type("dispute-reopen-dsp-1-text", "The invoice was never paid");
  fireEvent.click(screen.getByTestId("dispute-reopen-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/outcome/reopen", { text: "The invoice was never paid" }, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Reopened. The case is back under review.");
});

test("a void due cannot be recorded here: the screen says why and what can be done instead", async () => {
  await openCase(DUE("void"));
  expect(screen.getByTestId("dispute-correction-dsp-1-void")).toHaveTextContent(
    "Recording a void needs the void's billing-action id, which no screen shows yet, so it can't be recorded here. The payer can reopen the accepted outcome; you can reopen it once the invoice can no longer be voided.");
  expect(screen.queryByTestId("dispute-correction-dsp-1-send")).toBeNull();
  expect(screen.queryByTestId("dispute-reopen-open-dsp-1")).toBeNull();   // an open invoice can still be voided
});

test("a void due on a paid invoice: the provider may reopen it", async () => {
  await openCase(DUE("void"), [{ ...INV, status: "paid" }]);
  expect(screen.getByTestId("dispute-reopen-open-dsp-1")).toBeInTheDocument();
});

// ---- refusals and the version fence ----

test.each([
  [refused(422, "The amount is more than the invoice total."), "The amount is more than the invoice total."],
  [refused(409, "An outcome or a correction is already waiting."), "An outcome or a correction is already waiting."],
  [refused(403, "Only the invoice's provider can do that."), "Only the invoice's provider can do that."],
  [refused(422, [{ type: "string_too_long", loc: ["body", "summary"], msg: "String should have at most 2000 characters", input: "x", ctx: { max_length: 2000 } }]),
    "summary: String should have at most 2000 characters"],
])("a refused outcome shows the server's words (%#)", async (error, words) => {
  disputePost.mockImplementationOnce(() => Promise.reject(error));
  caseAnswer = () => answered(RESPONDED);
  await openCase(caseRow(RESPONDED));
  fireEvent.click(screen.getByTestId("dispute-outcome-open-dsp-1"));
  type("dispute-outcome-dsp-1-amount", "400");
  type("dispute-outcome-dsp-1-summary", "Credit it all");
  fireEvent.click(screen.getByTestId("dispute-outcome-dsp-1-send"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(words);
});

test("a 409 from the version fence reads the case again and shows where it stands", async () => {
  disputePost.mockImplementationOnce(() => Promise.reject(refused(409, "The case changed. Reload it and try again.")));
  caseAnswer = () => answered({ status: "withdrawn", closed_at: "2026-12-05T10:00:00Z" });
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("The case changed. Reload it and try again. The case was read again; this is where it stands now.");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Closed. No one acts on it now.");
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();
});

test("a closed case offers no steps", async () => {
  await openCase(caseRow({ status: "resolved", closed_at: "2026-12-05T10:00:00Z" }));
  expect(within(screen.getByTestId("dispute-steps-dsp-1")).queryAllByRole("button")).toHaveLength(0);
});
