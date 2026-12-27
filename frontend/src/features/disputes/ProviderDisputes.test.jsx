// FF-27-R008, provider side: the cases on ProviderInvoices where the provider is the
// respondent, against backend/routes/dispute_cases.py and backend/core/dispute_cases.py.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";
import ProviderInvoices from "../../pages/ProviderInvoices";
import ProviderDisputesSection from "./ProviderDisputes";
import { nextWords } from "./disputeWords";
import useDisputes from "./useDisputes";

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
let visitsAnswer;
let centerAnswer;
const center = (over = {}) => ({ data: { shared_horses: [{ id: "h1", name: "Bella" }], grants: [], entitlements: { capabilities: { recurring_invoices: "locked" } }, ...over } });
let invoices;
let disputePost;
function serve({ rows = [INV], items = [] } = {}) {
  invoices = rows;
  disputesAnswer = () => Promise.resolve({ data: { items, kinds: ["invoice_dispute", "service_complaint"] } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
    if (url === "/service-provider/operating-center") return centerAnswer();
    if (url === "/service-provider/invoices") return Promise.resolve({ data: invoices });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    if (url === "/disputes") return disputesAnswer();
    if (url === "/service-provider/visits") return visitsAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
  visitsAnswer = () => Promise.reject(refused(404, "Not found"));   // provider_visits is switched off
  centerAnswer = () => Promise.resolve(center());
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
  expect(await screen.findByTestId("provider-disputes-empty")).toHaveTextContent("No disputes about your invoices or visits.");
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
const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed

test("acknowledge, then start the review: no body", async () => {
  disputePost.mockReturnValueOnce(answered({ status: "received" })).mockReturnValueOnce(answered({ status: "under_review" }));
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/acknowledge", undefined, CONFIG));
  fireEvent.click(await screen.findByTestId("dispute-review-dsp-1"));
  await waitFor(() => expect(disputePost).toHaveBeenLastCalledWith("/disputes/dsp-1/review", undefined, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Review started.");
});

test("ask for information: {text}, and they see it when they open their disputes", async () => {
  disputePost.mockReturnValueOnce(answered({ status: "awaiting_information", information_requests: [{ question: "Which day?", answer: null }] }));
  await openCase(caseRow({ status: "received" }));
  fireEvent.click(screen.getByTestId("dispute-request-open-dsp-1"));
  expect(screen.getByTestId("dispute-request-dsp-1-text")).toHaveAttribute("maxLength", "1000");
  type("dispute-request-dsp-1-text", "Which day?");
  fireEvent.click(screen.getByTestId("dispute-request-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/request-information", { text: "Which day?" }, CONFIG));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("They see it when they open their disputes.");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the payer, to answer the provider's question.");
});

test("respond: {text, request_id}; no outcome can be proposed before a response", async () => {
  disputePost.mockReturnValueOnce(answered(RESPONDED));
  await openCase(caseRow({ status: "under_review" }));
  expect(screen.getByTestId("dispute-needs-response-dsp-1")).toHaveTextContent("Record a response before proposing an outcome.");
  expect(screen.queryByTestId("dispute-outcome-open-dsp-1")).toBeNull();
  fireEvent.click(screen.getByTestId("dispute-response-open-dsp-1"));
  expect(screen.getByTestId("dispute-response-dsp-1-text")).toHaveAttribute("maxLength", "4000");
  type("dispute-response-dsp-1-text", "Given on the 3rd");
  fireEvent.click(screen.getByTestId("dispute-response-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/response", { text: "Given on the 3rd", request_id: expect.any(String) }, CONFIG));
  expect(await screen.findByTestId("dispute-outcome-open-dsp-1")).toBeInTheDocument();
});

test("add evidence as the provider: {note, links, request_id}", async () => {
  disputePost.mockReturnValueOnce(answered({}));
  await openCase(caseRow({ status: "received" }));
  fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
  type("dispute-evidence-dsp-1-note", "Signed visit log");
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-links-add"));
  type("dispute-evidence-dsp-1-links-type-0", "provider_visit");
  type("dispute-evidence-dsp-1-links-id-0", "pvisit_9");
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  await waitFor(() => expect(disputePost).toHaveBeenCalledWith("/disputes/dsp-1/evidence", { note: "Signed visit log", links: [{ type: "provider_visit", id: "pvisit_9" }], request_id: expect.any(String) }, CONFIG));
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

test.each([
  ["an open invoice", INV],
  ["a paid invoice", { ...INV, status: "paid", stripe_payment_intent_id: "pi_1" }],
])("on %s neither a refund nor a void is offered as an outcome", async (_, invoice) => {
  await openCase(caseRow(RESPONDED), [invoice]);
  fireEvent.click(screen.getByTestId("dispute-outcome-open-dsp-1"));
  const options = within(screen.getByTestId("dispute-outcome-dsp-1-treatment")).getAllByRole("option").map((o) => o.value);
  expect(options).toEqual(["credit", "rework", "other"]);
  expect(screen.getByTestId("dispute-outcome-dsp-1")).toHaveTextContent("A refund or a void is not offered here: recording either needs its billing-action id, which no screen shows yet.");
  expect(screen.getByTestId("dispute-outcome-dsp-1")).toHaveTextContent("an appeal comes back to you");
});

test("a service complaint has no proposed outcome here, in the server's words", async () => {
  await openCase(caseRow({ ...RESPONDED, kind: "service_complaint", lines: [], protective_hold: false }));
  expect(screen.getByTestId("dispute-complaint-dsp-1")).toHaveTextContent("A service complaint is settled by remedies, each accepted separately.");
  expect(screen.getByTestId("dispute-complaint-dsp-1")).not.toHaveTextContent("not on this screen");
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

test("a refund due on a paid invoice cannot be recorded here, and the provider cannot reopen it", async () => {
  await openCase(DUE("refund", 15), [{ ...INV, status: "paid", stripe_payment_intent_id: "pi_1" }]);
  expect(screen.getByTestId("dispute-correction-unrecorded-dsp-1")).toHaveTextContent(
    "Recording a refund needs the refund's billing-action id, which no screen shows yet, so it can't be recorded here. The payer can reopen the accepted outcome or withdraw the case; you can reopen it only once the invoice can no longer take a refund.");
  expect(screen.queryByTestId("dispute-correction-open-dsp-1")).toBeNull();
  expect(screen.queryByTestId("dispute-reopen-open-dsp-1")).toBeNull();   // a paid invoice still takes a refund (core _feasible)
});

test("a correction refused shows the server's words", async () => {
  disputePost.mockImplementationOnce(() => Promise.reject(refused(409, "No correction is due on this case.")));
  // the server refuses because the correction was already recorded: the case read again shows it awaiting the payer
  caseAnswer = () => answered({ ...DUE("credit", 15), treatment: { state: "awaiting_confirmation", kind: "credit", note: "Credit given" } });
  await openCase(DUE("credit", 15));
  fireEvent.click(screen.getByTestId("dispute-correction-open-dsp-1"));
  type("dispute-correction-dsp-1-note", "Credit on the next invoice");
  fireEvent.click(screen.getByTestId("dispute-correction-dsp-1-send"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("No correction is due on this case.");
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
  expect(screen.getByTestId("dispute-correction-unrecorded-dsp-1")).toHaveTextContent(
    "Recording a void needs the void's billing-action id, which no screen shows yet, so it can't be recorded here. The payer can reopen the accepted outcome or withdraw the case; you can reopen it once the invoice can no longer be voided.");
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

// ---- review follow-ups ----

test("a reload that fails after a good load says so and keeps the list; trying again clears it", async () => {
  serve({ items: [caseRow()] });
  renderPage();
  expect(await screen.findByTestId("provider-dispute-dsp-1")).toBeInTheDocument();
  disputesAnswer = () => Promise.reject(refused(500, "Internal Server Error"));
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  expect(await screen.findByTestId("provider-disputes-failed")).toHaveTextContent("Your disputes could not be loaded again.");
  expect(screen.getByTestId("provider-dispute-dsp-1")).toBeInTheDocument();
  disputesAnswer = () => Promise.resolve({ data: { items: [caseRow({ status: "received" })], kinds: [] } });
  fireEvent.click(within(screen.getByTestId("provider-disputes-failed")).getByText("Try again"));
  await waitFor(() => expect(screen.queryByTestId("provider-disputes-failed")).toBeNull());
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: you, to start the review");
});

test("a visit complaint from a horse's owner is listed, and the words name the owner, not a payer", async () => {
  const visit = caseRow({ kind: "service_complaint", source: "provider_visit", invoice_id: null, visit_id: "pvisit_1",
    lines: [], protective_hold: false, status: "awaiting_information", links: [{ type: "provider_visit", id: "pvisit_1", verified: true }] });
  await openCase(visit);
  expect(screen.getByTestId("provider-dispute-dsp-1")).toHaveTextContent("Visit");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the horse's owner, to answer the provider's question.");
  expect(screen.getByTestId("provider-disputes")).toHaveTextContent("or by a horse's owner about a visit");
});

test("closing and reopening a case mid-step keeps the step in flight: no second send, and its answer shows", async () => {
  let finish;
  disputePost.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-1"));   // close
  fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-1"));   // reopen
  expect(screen.getByTestId("dispute-acknowledge-dsp-1")).toBeDisabled();
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  expect(disputePost).toHaveBeenCalledTimes(1);
  await act(async () => { finish({ data: caseRow({ status: "received" }) }); });
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent("Acknowledged.");
  expect(screen.getByTestId("dispute-review-dsp-1")).toBeEnabled();
});

// ---- remedies on a service complaint (FF-46-R010), as the provider who answers it ----

describe("remedies, as the provider", () => {
  // As core/dispute_cases stores them: offer_remedy, decide_remedy, fulfil_remedy, confirm_remedy.
  const APOLOGY = { id: "rmd_a", kind: "apology", detail: "I am sorry about the nail", state: "offered", offered_by: "prov-1", offered_at: "2026-12-02T10:00:00Z" };
  const REWORK = { ...APOLOGY, id: "rmd_w", kind: "rework", detail: "I will come back to re-shoe" };
  const CREDIT = { ...APOLOGY, id: "rmd_c", kind: "financial_correction", method: "credit", amount: 10, detail: "For the lost shoe" };
  const accepted = (remedy) => ({ ...remedy, state: "accepted", decided_at: "2026-12-03T10:00:00Z" });
  const recorded = (remedy, over = {}) => ({ ...accepted(remedy), state: "awaiting_confirmation", fulfilled_by: "prov-1",
    fulfilled_at: "2026-12-04T10:00:00Z", note: null, links: [], fulfil_request_id: null, ...over });
  const complaintRow = (remedies, over = {}) => caseRow({ kind: "service_complaint", status: "under_review", version: 5, lines: [],
    disputed_amount: 0, protective_hold: false, horse_id: "h1", summary: "The shoe came loose", remedies, ...over });
  // core/provider_visits.view: the fields the list read answers with.
  const visit = (over = {}) => ({ id: "pvis_new", provider_user_id: "prov-1", horse_ids: ["h1"], category: "farrier", service: "Re-shoeing",
    timing: { mode: "day", day: "2026-12-10" }, status: "planned", state: "planned", created_at: "2026-12-04T10:00:00Z", ...over });
  const visitsAre = (...items) => { visitsAnswer = () => Promise.resolve({ data: { items } }); };
  const at = (name) => screen.getByTestId(`dispute-remedy-${name}`);
  const offer = (name) => screen.getByTestId(`dispute-offer-dsp-1${name ? `-${name}` : ""}`);
  const kinds = () => within(offer("kind")).getAllByRole("option").map((o) => o.value);
  const openOffer = () => fireEvent.click(screen.getByTestId("dispute-offer-open-dsp-1"));
  const notice = () => screen.getByTestId("dispute-notice-dsp-1");
  const sends = (path, body) => waitFor(() => expect(disputePost).toHaveBeenLastCalledWith(`/disputes/dsp-1/${path}`, body, CONFIG));
  const visitReads = () => api.get.mock.calls.filter(([url]) => url === "/service-provider/visits").length;

  // A rework is recorded with a visit the provider planned (core fulfil_remedy). Where their visit list is not
  // available, one could be accepted here and never recorded, so it is not offered.
  test.each([
    ["404, visits are switched off", () => Promise.reject(refused(404, "Not found"))],
    ["403, no visit capability on the plan", () => Promise.reject(refused(403, { code: "premium_required", capability: "client_notes", state: "locked", message: "This is a Service Provider Premium capability." }))],
  ])("visits answer %s: rework is not offered, the form says why, and the rest is", async (_, answer) => {
    await openCaseWith(answer, complaintRow([]));
    openOffer();
    expect(kinds()).toEqual(["apology", "credit"]);
    expect(screen.getByTestId("dispute-offer-no-rework-dsp-1")).toHaveTextContent("Rework is not offered here: it is recorded with a visit you planned, and your visit list is not available.");
  });

  async function openCaseWith(answer, row, rows) {
    serve({ rows, items: [row] });
    visitsAnswer = answer;
    renderPage();
    fireEvent.click(await screen.findByTestId("provider-dispute-toggle-dsp-1"));
    await flush();
  }

  test("visits that could not be read: rework waits, and reading them again offers it", async () => {
    await openCaseWith(() => Promise.reject(new Error("Network Error")), complaintRow([]));
    openOffer();
    expect(kinds()).toEqual(["apology", "credit"]);
    visitsAre();
    fireEvent.click(screen.getByTestId("dispute-offer-read-visits-dsp-1"));
    await waitFor(() => expect(kinds()).toEqual(["apology", "rework", "credit"]));
    expect(screen.queryByTestId("dispute-offer-no-rework-dsp-1")).toBeNull();
  });

  test("an answer that is not the visit list counts as not read", async () => {
    await openCaseWith(() => Promise.resolve({ data: [] }), complaintRow([]));
    openOffer();
    expect(kinds()).toEqual(["apology", "credit"]);
  });

  test.each([
    ["apology", "I am sorry", {}, { kind: "apology", detail: "I am sorry" }],
    ["rework", "I will re-shoe", {}, { kind: "rework", detail: "I will re-shoe" }],
    ["credit", "For the lost shoe", { amount: "10.50" }, { kind: "financial_correction", method: "credit", amount: 10.5, detail: "For the lost shoe" }],
  ])("offer %s: the body its route takes, with a request id", async (kind, detail, extra, body) => {
    disputePost.mockReturnValueOnce(Promise.resolve({ data: complaintRow([APOLOGY], { version: 6 }) }));
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([]));
    openOffer();
    fireEvent.change(offer("kind"), { target: { value: kind } });
    expect(offer("send")).toBeDisabled();
    fireEvent.change(offer("detail"), { target: { value: detail } });
    if (kind === "credit") {
      for (const bad of ["", "0", "1.234", "-5"]) {
        fireEvent.change(offer("amount"), { target: { value: bad } });
        expect(offer("send")).toBeDisabled();
      }
      fireEvent.change(offer("amount"), { target: { value: extra.amount } });
    }
    fireEvent.click(offer("send"));
    await sends("remedies", { ...body, request_id: expect.any(String) });
    await waitFor(() => expect(notice()).toHaveTextContent("Remedy offered. The payer sees it when they open their disputes."));
    expect(screen.queryByTestId("dispute-offer-dsp-1")).toBeNull();
  });

  test("a refund is not offered, and the form says why", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([]));
    openOffer();
    expect(kinds()).not.toContain("refund");
    expect(offer()).toHaveTextContent("A refund is not offered here: recording it needs its billing-action id, which no screen shows yet.");
  });

  test.each([
    ["a visit complaint has no invoice to credit", complaintRow([], { source: "provider_visit", invoice_id: null, visit_id: "pvis_1" }), [INV], ["apology", "rework"]],
    ["a voided invoice can take no credit", complaintRow([]), [{ ...INV, status: "void" }], ["apology", "rework"]],
    ["a complaint that names no horse can have no rework", complaintRow([], { horse_id: null }), [INV], ["apology", "credit"]],
  ])("%s", async (_, row, rows, expected) => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), row, rows);
    openOffer();
    expect(kinds()).toEqual(expected);
  });

  test("an offer whose answer was lost, sent again: one request id, so the server adds it once", async () => {
    disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error"))).mockReturnValueOnce(Promise.resolve({ data: complaintRow([APOLOGY], { version: 6 }) }));
    await openCaseWith(visitsAnswer, complaintRow([]));
    caseAnswer = () => Promise.resolve({ data: complaintRow([]) });
    openOffer();
    fireEvent.change(offer("detail"), { target: { value: "I am sorry" } });
    fireEvent.click(offer("send"));
    await waitFor(() => expect(notice()).toHaveTextContent("The case was read again; check it before trying again."));
    fireEvent.click(offer("send"));
    await waitFor(() => expect(disputePost).toHaveBeenCalledTimes(2));
    const [first, second] = disputePost.mock.calls.map(([, body]) => body);
    expect(first).toEqual({ kind: "apology", detail: "I am sorry", request_id: expect.any(String) });
    expect(second).toEqual(first);
  });

  test("an offer whose answer was lost, sent again after it was declined: the case says where it stands, not that it was offered now", async () => {
    disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error")))
      .mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([{ ...APOLOGY, request_id: body.request_id, state: "declined" }], { version: 7 }) }));
    await openCaseWith(visitsAnswer, complaintRow([]));
    caseAnswer = () => Promise.resolve({ data: complaintRow([]) });
    openOffer();
    fireEvent.change(offer("detail"), { target: { value: "I am sorry" } });
    fireEvent.click(offer("send"));
    await waitFor(() => expect(notice()).toHaveTextContent("check it before trying again."));
    fireEvent.click(offer("send"));
    await waitFor(() => expect(notice().textContent).toBe("You had already offered this. Where it stands now: Declined."));
  });

  test("an offer whose answer was lost but which shows on the case: the same words offered again are a new offer", async () => {
    disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error")))
      .mockReturnValueOnce(Promise.resolve({ data: complaintRow([APOLOGY], { version: 8 }) }));
    await openCaseWith(visitsAnswer, complaintRow([]));
    caseAnswer = () => Promise.resolve({ data: complaintRow([{ ...APOLOGY, state: "declined", request_id: disputePost.mock.calls[0][1].request_id }], { version: 7 }) });
    const send = () => { openOffer(); fireEvent.change(offer("detail"), { target: { value: "I am sorry" } }); fireEvent.click(offer("send")); };
    send();
    await waitFor(() => expect(at("rmd_a")).toHaveTextContent("Apology: Declined"));
    send();
    await waitFor(() => expect(disputePost).toHaveBeenCalledTimes(2));
    const [first, second] = disputePost.mock.calls.map(([, body]) => body.request_id);
    expect(second).not.toBe(first);
  });

  test("each step keeps its own request id: a response sent between two sends of the same evidence does not renew the evidence's", async () => {
    const row = complaintRow([]);
    await openCaseWith(visitsAnswer, row);
    caseAnswer = () => Promise.resolve({ data: row });
    const addEvidence = () => {
      fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
      fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "Photo of the hoof" } });
      fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    };
    disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error")));
    addEvidence();
    await waitFor(() => expect(notice()).toHaveTextContent("check it before trying again."));
    const answeredRow = { ...row, version: 6, responses: [{ by: "prov-1", text: "I will look at it", at: "2026-12-05T10:00:00Z" }] };
    disputePost.mockReturnValueOnce(Promise.resolve({ data: answeredRow }));
    fireEvent.click(screen.getByTestId("dispute-response-open-dsp-1"));
    type("dispute-response-dsp-1-text", "I will look at it");
    fireEvent.click(screen.getByTestId("dispute-response-dsp-1-send"));
    await waitFor(() => expect(notice()).toHaveTextContent("Response recorded."));
    disputePost.mockReturnValueOnce(Promise.resolve({ data: { ...answeredRow, version: 7 } }));
    addEvidence();
    await waitFor(() => expect(disputePost).toHaveBeenCalledTimes(3));
    const [lost, response, again] = disputePost.mock.calls.map(([, body]) => body.request_id);
    expect(again).toBe(lost);
    expect(response).not.toBe(lost);
  });

  test("record a rework: only visits that can settle it are listed, and the chosen one is sent", async () => {
    const other = { ...accepted(REWORK), id: "rmd_x", state: "awaiting_confirmation", links: [{ type: "provider_visit", id: "pvis_used", verified: true }] };
    await openCaseWith(() => Promise.resolve({ data: { items: [
      visit(), visit({ id: "pvis_same_instant", service: null, created_at: "2026-12-03T10:00:00Z" }),
      visit({ id: "pvis_before", created_at: "2026-12-03T09:59:59Z" }), visit({ id: "pvis_other_horse", horse_ids: ["h2"] }),
      visit({ id: "pvis_cancelled", status: "cancelled" }), visit({ id: "pvis_used" }),
    ] } }), complaintRow([accepted(REWORK), other]));
    fireEvent.click(at("record-open-rmd_w"));
    const options = within(at("record-rmd_w-visit")).getAllByRole("option");
    expect(options.map((o) => o.value)).toEqual(["", "pvis_new", "pvis_same_instant"]);
    expect(options.map((o) => o.textContent)).toEqual(["Choose a visit", "Re-shoeing, Dec 10, 2026", "Farrier, Dec 10, 2026"]);
    expect(at("record-rmd_w-send")).toBeDisabled();
    fireEvent.change(at("record-rmd_w-visit"), { target: { value: "pvis_new" } });
    disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([recorded(REWORK, {
      links: [{ type: "provider_visit", id: "pvis_new", verified: true }], fulfil_request_id: body.request_id })], { version: 6 }) }));
    fireEvent.click(at("record-rmd_w-send"));
    await sends("remedies/rmd_w/fulfil", { note: null, links: [{ type: "provider_visit", id: "pvis_new" }], request_id: expect.any(String) });
    await waitFor(() => expect(notice()).toHaveTextContent("Recorded. The payer confirms it next."));
    expect(at("steps-rmd_w")).toHaveTextContent("You recorded this as done. The payer confirms it, or says it was not done and it comes back to you.");
  });

  test("no visit that can be used: the form says what one needs, links to Visits, and reads again", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    fireEvent.click(at("record-open-rmd_w"));
    expect(at("record-rmd_w-visits")).toHaveTextContent("No visit can be used yet: it must be one you planned for this horse after the rework was accepted, not cancelled, and not used for another remedy.");
    expect(at("record-rmd_w-visits")).toHaveTextContent("Plan a visit, and record the rework here once it is done.");
    expect(screen.queryByTestId("dispute-remedy-record-rmd_w-note")).toBeNull();   // nothing to lose by following the link
    expect(within(at("record-rmd_w-visits")).getByRole("link", { name: "Plan a visit" })).toHaveAttribute("href", "/service-provider/visits");
    expect(at("record-rmd_w-send")).toBeDisabled();
    visitsAre(visit());
    fireEvent.click(at("record-rmd_w-read"));
    expect(await screen.findByTestId("dispute-remedy-record-rmd_w-visit")).toBeInTheDocument();
  });

  test("an accepted rework whose visits are not available can't be recorded here, and the form says who can release it", async () => {
    await openCaseWith(() => Promise.reject(refused(404, "Not found")), complaintRow([accepted(REWORK)], { source: "provider_visit", invoice_id: null, visit_id: "pvis_1" }));
    expect(at("unrecorded-rmd_w")).toHaveTextContent("it can't be recorded here now. The horse's owner can release it.");
    expect(screen.getByTestId("dispute-next-dsp-1").textContent).toBe("An accepted remedy is still owed. Next: the horse's owner, to release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't.");
    expect(screen.queryByTestId("dispute-remedy-record-open-rmd_w")).toBeNull();
  });

  test("record a credit: say how it was given", async () => {
    disputePost.mockReturnValueOnce(Promise.resolve({ data: complaintRow([recorded(CREDIT, { note: "Taken off invoice 77" })], { version: 6 }) }));
    await openCaseWith(visitsAnswer, complaintRow([accepted(CREDIT)]));
    fireEvent.click(at("record-open-rmd_c"));
    expect(at("record-rmd_c-send")).toBeDisabled();
    type("dispute-remedy-record-rmd_c-text", "Taken off invoice 77");
    fireEvent.click(at("record-rmd_c-send"));
    await sends("remedies/rmd_c/fulfil", { note: "Taken off invoice 77", links: [], request_id: expect.any(String) });
  });

  // The payer can answer a record before the provider knows it landed (core fulfil_remedy, confirm_remedy).
  describe("a record whose answer was lost", () => {
    const NOTE = "Taken off invoice 77";
    const at4 = "2026-12-04T10:00:00Z";
    const landed = (id, over = {}) => ({ ...accepted(CREDIT), state: "awaiting_confirmation", note: NOTE, links: [], fulfilled_at: at4, fulfil_request_id: id, ...over });
    const refusedRound = (id) => landed(id, { state: "accepted", history: [{ note: NOTE, fulfilled_at: at4, fulfil_request_id: id, rejected_at: "2026-12-05T10:00:00Z", reason: "No credit shows" }] });
    const ids = () => disputePost.mock.calls.map(([, body]) => body.request_id);
    const record = () => {
      fireEvent.click(at("record-open-rmd_c"));
      type("dispute-remedy-record-rmd_c-text", NOTE);
      fireEvent.click(at("record-rmd_c-send"));
    };
    async function lose(after) {
      disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error")));
      await openCaseWith(visitsAnswer, complaintRow([accepted(CREDIT)]));
      caseAnswer = () => Promise.resolve({ data: after ? after(ids()[0]) : complaintRow([accepted(CREDIT)]) });
      record();
      await waitFor(() => expect(notice()).toHaveTextContent("The case was read again; check it before trying again."));
    }

    test("sent again before its landing shows: the same id, and the payer's answer is told instead of a new record", async () => {
      await lose();
      disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([refusedRound(body.request_id)], { version: 7 }) }));
      fireEvent.click(at("record-rmd_c-send"));   // the form is still open: the case read as before
      await waitFor(() => expect(notice().textContent).toBe("Nothing new was recorded. You had already recorded this, and the payer said it was not done: \"No credit shows\". Record it again only if it has been done since."));
      expect(ids()[1]).toBe(ids()[0]);
      disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([landed(body.request_id)], { version: 8 }) }));
      record();   // now deliberately, after reading that
      await waitFor(() => expect(notice()).toHaveTextContent("Recorded. The payer confirms it next."));
      expect(ids()[2]).not.toBe(ids()[0]);
    });

    test("seen on the case, and said not done there: the same words recorded again are a new record", async () => {
      await lose((id) => complaintRow([refusedRound(id)], { version: 7 }));
      disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([landed(body.request_id)], { version: 8 }) }));
      record();
      await waitFor(() => expect(notice()).toHaveTextContent("Recorded. The payer confirms it next."));
      expect(ids()[1]).not.toBe(ids()[0]);
    });

    test("sent again after the payer confirmed it: the case says where it stands", async () => {
      await lose();
      disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([landed(body.request_id, { state: "fulfilled" })], { version: 7 }) }));
      fireEvent.click(at("record-rmd_c-send"));
      await waitFor(() => expect(notice().textContent).toBe("You had already recorded this. Where it stands now: Confirmed as done."));
    });

    test("sent again after a later record was made from another device: it is not said to be recorded now", async () => {
      await lose();
      disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: complaintRow([{ ...refusedRound(body.request_id),
        state: "awaiting_confirmation", fulfilled_at: "2026-12-06T10:00:00Z", fulfil_request_id: "from-the-phone" }], { version: 8 }) }));
      fireEvent.click(at("record-rmd_c-send"));
      await waitFor(() => expect(notice().textContent).toBe("You had already recorded this. Where it stands now: Recorded as done, not confirmed yet."));
    });
  });

  test.each([
    ["a refund", { ...CREDIT, method: "refund" }, { ...INV, status: "paid" }, "A refund can't be recorded on these screens yet: it needs a billing-action id that no screen shows. The payer can release it."],
    ["a credit on an invoice voided since", CREDIT, { ...INV, status: "void" }, "This invoice was voided, so a credit on it can't be given. The payer can release it."],
  ])("%s that was accepted can't be recorded here, and the case says so", async (_, remedy, invoice, words) => {
    await openCaseWith(visitsAnswer, complaintRow([accepted(remedy)]), [invoice]);
    expect(at("unrecorded-rmd_c")).toHaveTextContent(words);
    expect(screen.queryByTestId("dispute-remedy-record-open-rmd_c")).toBeNull();
  });

  test("a credit offered on an invoice voided since is not said to wait for an acceptance the server refuses", async () => {
    await openCaseWith(visitsAnswer, complaintRow([{ ...CREDIT, state: "offered" }]), [{ ...INV, status: "void" }]);
    expect(at("unrecorded-rmd_c")).toHaveTextContent("This invoice was voided, so a credit on it can't be given. The payer can decline it.");
    expect(at("steps-rmd_c")).not.toHaveTextContent("accept or decline");
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the payer, to decline the remedy offered, which can't be accepted now.");
  });

  test("a recorded credit on an invoice voided since is not said to wait for a confirmation that can't be given", async () => {
    await openCaseWith(visitsAnswer, complaintRow([recorded(CREDIT)]), [{ ...INV, status: "void" }]);
    expect(at("unrecorded-rmd_c")).toHaveTextContent("This invoice was voided, so a credit on it can't be given. The payer can release it.");
    expect(at("steps-rmd_c")).not.toHaveTextContent("confirms it");
  });

  // The center says whether the plan has visits: without it the list is not asked for, since each refusal writes a
  // denied audit row (core require_provider_capability).
  test.each(["locked", "disabled_pending_verification"])("the plan's visits are %s: the list is never asked for, and rework is not offered or recorded", async (state) => {
    centerAnswer = () => Promise.resolve(center({ entitlements: { capabilities: { client_notes: state } } }));
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([accepted(REWORK)]));
    openOffer();
    expect(kinds()).toEqual(["apology", "credit"]);
    expect(at("unrecorded-rmd_w")).toHaveTextContent("your visit list is not available");
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the payer, to release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't.");
    expect(screen.getByTestId("dispute-next-dsp-1")).not.toHaveTextContent("do what was accepted and record it");
    expect(screen.getByTestId("dispute-response-open-dsp-1")).toBeInTheDocument();   // the step the headline names
    expect(visitReads()).toBe(0);
  });

  test("the plan's visits are locked: the headline says so before the case is opened", async () => {
    centerAnswer = () => Promise.resolve(center({ entitlements: { capabilities: { client_notes: "locked" } } }));
    serve({ items: [complaintRow([accepted(REWORK)])] });
    renderPage();
    await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("can't be recorded here now"));
    expect(visitReads()).toBe(0);
  });

  test("another case opened reads the visits again", async () => {
    centerAnswer = () => Promise.resolve(center({ entitlements: { capabilities: { client_notes: "granted" } } }));
    serve({ items: [complaintRow([accepted(REWORK)]), { ...complaintRow([accepted(REWORK)]), id: "dsp-2" }] });
    renderPage();
    const next = await screen.findByTestId("dispute-next-dsp-1");
    await flush();
    expect(visitReads()).toBe(0);   // nothing is open
    expect(next).toHaveTextContent("Next: you, to do what was accepted and record it.");
    fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-1"));
    await waitFor(() => expect(visitReads()).toBe(1));
    fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-2"));
    await waitFor(() => expect(visitReads()).toBe(2));
    await flush();
    expect(visitReads()).toBe(2);
  });

  test("the list waits for the center's answer, and is asked for once the plan has visits", async () => {
    let answerCenter;
    centerAnswer = () => new Promise((resolve) => { answerCenter = resolve; });
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([]));
    expect(visitReads()).toBe(0);
    await act(async () => { answerCenter(center({ entitlements: { capabilities: { client_notes: "granted" } } })); });
    await waitFor(() => expect(visitReads()).toBe(1));
    openOffer();
    expect(kinds()).toEqual(["apology", "rework", "credit"]);
  });

  test.each(["/service-provider/invoices", "/service-provider/payee-options"])("the center says the plan has no visits while %s fails: the list is still not asked for", async (failing) => {
    centerAnswer = () => Promise.resolve(center({ entitlements: { capabilities: { client_notes: "locked" } } }));
    serve({ items: [complaintRow([])] });
    const answer = api.get.getMockImplementation();
    api.get.mockImplementation((url, config) => (url === failing ? Promise.reject(new Error("Network Error")) : answer(url, config)));
    renderPage();
    fireEvent.click(await screen.findByTestId("provider-dispute-toggle-dsp-1"));
    await flush();
    openOffer();
    expect(kinds()).not.toContain("rework");
    expect(visitReads()).toBe(0);
  });

  test("a center read that fails after the plan was known to have no visits does not forget it", async () => {
    centerAnswer = () => Promise.resolve(center({ entitlements: { capabilities: { client_notes: "locked" } } }));
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([]));
    const centerReads = () => api.get.mock.calls.filter(([url]) => url === "/service-provider/operating-center").length;
    const before = centerReads();
    centerAnswer = () => Promise.reject(new Error("Network Error"));
    api.post.mockImplementation((url, body) => Promise.resolve({ data: { request_id: body.request_id, adapter: "provider_finance", action: "void", state: "completed", result: { id: "pinv-1" } } }));
    fireEvent.click(screen.getByTestId("provider-invoice-void-pinv-1"));   // voiding an invoice reads the page again
    fireEvent.change(screen.getByTestId("provider-invoice-action-reason"), { target: { value: "Entered twice" } });
    fireEvent.click(screen.getByTestId("provider-invoice-action-confirm"));
    await waitFor(() => expect(centerReads()).toBeGreaterThan(before));
    await flush();
    expect(visitReads()).toBe(0);
    openOffer();
    expect(kinds()).not.toContain("rework");
  });

  test("a center list that is full may leave a horse out, so it does not say the horse is not shared", async () => {
    centerAnswer = () => Promise.resolve(center({ shared_horses: Array.from({ length: 500 }, (_, index) => ({ id: `other_${index}`, name: `Horse ${index}` })) }));
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([]));
    openOffer();
    expect(kinds()).toContain("rework");
  });

  test("a center that could not be read says nothing about the plan or the horses: the server is asked", async () => {
    centerAnswer = () => Promise.reject(new Error("Network Error"));
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([], { source: "provider_visit", invoice_id: null, visit_id: "pvis_1" }));
    expect(visitReads()).toBe(1);
    openOffer();
    expect(kinds()).toEqual(["apology", "rework"]);
  });

  // core provider_visits.plan refuses a horse the provider holds no grant on now.
  test("a horse no longer shared with the provider: rework is not offered, and an accepted one has no button to record it, but says why", async () => {
    centerAnswer = () => Promise.resolve(center({ shared_horses: [{ id: "h2", name: "Duke" }] }));
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    openOffer();
    expect(kinds()).toEqual(["apology", "credit"]);
    expect(screen.getByTestId("dispute-offer-not-shared-dsp-1")).toHaveTextContent("this horse is not shared with you now");
    expect(screen.queryByTestId("dispute-remedy-record-open-rmd_w")).toBeNull();
    expect(at("unrecorded-rmd_w").textContent).toBe("No visit can be used yet: it must be one you planned for this horse after the rework was accepted, not cancelled, and not used for another remedy. This horse is not shared with you now, so a visit can't be planned for it. The payer can release the rework. Read your visits again");
    expect(within(at("unrecorded-rmd_w")).queryByRole("link")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(RELEASE_IT);
  });

  const RELEASE_IT = "Next: the payer, to release the accepted rework, which can't be recorded here now. Tell them in a response if you haven't.";
  const notShared = () => { centerAnswer = () => Promise.resolve(center({ shared_horses: [] })); };

  test("not shared: the headline and the reason stay as they are while the visits are read again, and after that read fails", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    let fail;
    visitsAnswer = () => new Promise((_, reject) => { fail = reject; });
    fireEvent.click(at("read-rmd_w"));
    expect(at("read-rmd_w")).toHaveTextContent("Reading your visits...");
    fireEvent.click(at("read-rmd_w"));   // still out
    expect(visitReads()).toBe(2);        // the one when the case was opened, and this one
    for (const failed of [false, true]) {
      if (failed) await act(async () => { fail(new Error("Network Error")); });
      expect(screen.queryByTestId("dispute-remedy-record-open-rmd_w")).toBeNull();
      expect(at("unrecorded-rmd_w")).toHaveTextContent("The payer can release the rework.");
      expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(RELEASE_IT);
    }
    expect(at("unrecorded-rmd_w")).toHaveTextContent("Your visits could not be read again. No visit can be used yet");
    expect(at("read-rmd_w")).toHaveTextContent("Read your visits again");
  });

  test("a record form already open when no visit fits any more stays open with what was typed, and Cancel leads to the reason", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([accepted(REWORK)]));
    fireEvent.click(at("record-open-rmd_w"));
    type("dispute-remedy-record-rmd_w-note", "Re-shod both fronts");
    visitsAre(visit({ status: "cancelled" }));
    fireEvent.click(at("record-rmd_w-read"));
    await waitFor(() => expect(at("record-rmd_w-visits")).toHaveTextContent("This horse is not shared with you now, so a visit can't be planned for it. The payer can release the rework."));
    expect(at("record-rmd_w-note")).toHaveValue("Re-shod both fronts");
    expect(screen.queryByTestId("dispute-remedy-unrecorded-rmd_w")).toBeNull();
    let fail;
    visitsAnswer = () => new Promise((_, reject) => { fail = reject; });
    fireEvent.click(at("record-rmd_w-read"));
    for (const failed of [false, true]) {   // the reason and the headline stay while they are read again, and after that fails
      if (failed) await act(async () => { fail(new Error("Network Error")); });
      expect(at("record-rmd_w-visits")).toHaveTextContent("The payer can release the rework.");
      expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(RELEASE_IT);
    }
    expect(at("record-rmd_w-visits")).toHaveTextContent("Your visits could not be read again. No visit can be used yet");
    expect(at("record-rmd_w-note")).toHaveValue("Re-shod both fronts");
    type("dispute-remedy-record-rmd_w-note", "");   // emptied, the field is still there to type in
    expect(at("record-rmd_w-note")).toHaveValue("");
    press(within(at("record-rmd_w")).getByRole("button", { name: "Cancel" }));
    expect(at("unrecorded-rmd_w")).toHaveFocus();
  });

  // ---- where focus goes: a pressed control that goes away, or is turned off, drops it to the page ----

  test.each([
    ["Offer a remedy", "dispute-offer-open-dsp-1", "dispute-offer-dsp-1", "dispute-offer-dsp-1-kind"],
    ["Record the credit", "dispute-remedy-record-open-rmd_c", "dispute-remedy-record-rmd_c", "dispute-remedy-record-rmd_c-text"],
    ["Record the rework, with no visit yet", "dispute-remedy-record-open-rmd_w", "dispute-remedy-record-rmd_w", "dispute-remedy-record-rmd_w-visits"],
    ["Respond", "dispute-response-open-dsp-1", "dispute-response-dsp-1", "dispute-response-dsp-1-text"],
  ])("%s: focus goes into the form, and Cancel puts it back on the button", async (_, opener, form, first) => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(CREDIT), accepted(REWORK)]));
    press(screen.getByTestId(opener));
    expect(screen.getByTestId(first)).toHaveFocus();
    press(within(screen.getByTestId(form)).getByRole("button", { name: "Cancel" }));
    expect(screen.getByTestId(opener)).toHaveFocus();
  });

  test("Read your visits again keeps focus while the read is out, and after it if it is still there", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    expect(at("read-rmd_w")).toHaveAttribute("aria-disabled", "true");
    expect(at("read-rmd_w")).toHaveFocus();
    expect(at("read-rmd_w")).toBeEnabled();   // a disabled button would lose it
    await act(async () => { answer({ data: { items: [] } }); });
    expect(at("read-rmd_w")).toHaveFocus();
    expect(at("read-rmd_w")).toHaveAttribute("aria-disabled", "false");
  });

  test("the visits read again bring one that fits: Record the rework takes the reason's place, with focus on it", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(CREDIT), accepted(REWORK)]));
    visitsAre(visit());
    press(at("read-rmd_w"));
    await waitFor(() => expect(at("record-open-rmd_w")).toHaveFocus());
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: you, to do what was accepted and record it.");
  });

  test("the visits read again are refused while the record form is open: focus goes to the reason", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    press(at("record-open-rmd_w"));
    visitsAnswer = () => Promise.reject(refused(403, "No visits on this plan"));
    press(at("record-rmd_w-read"));
    await waitFor(() => expect(at("unrecorded-rmd_w")).toHaveFocus());
    expect(at("unrecorded-rmd_w")).toHaveTextContent("your visit list is not available");
  });

  test("the visits read again are refused after the reader went on to the note: focus goes to the reason in the form's place", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([accepted(REWORK)]));
    press(at("record-open-rmd_w"));
    let fail;
    visitsAnswer = () => new Promise((_, reject) => { fail = reject; });
    press(at("record-rmd_w-read"));
    at("record-rmd_w-note").focus();
    type("dispute-remedy-record-rmd_w-note", "Re-shod both fronts");
    await act(async () => { fail(refused(403, "No visits on this plan")); });
    expect(screen.queryByTestId("dispute-remedy-record-rmd_w")).toBeNull();
    expect(at("unrecorded-rmd_w")).toHaveTextContent("your visit list is not available");
    expect(at("unrecorded-rmd_w")).toHaveFocus();
  });

  test("the visits read again bring one that fits after the reader went on to the reason's words: focus goes to Record the rework in their place", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    at("unrecorded-rmd_w").focus();
    await act(async () => { answer({ data: { items: [visit()] } }); });
    expect(screen.queryByTestId("dispute-remedy-unrecorded-rmd_w")).toBeNull();
    expect(at("record-open-rmd_w")).toHaveFocus();
  });

  test("Read your visits again activated with focus on the visit to choose, which is cancelled since: focus goes to the form's words", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([accepted(REWORK)]));
    press(at("record-open-rmd_w"));
    expect(at("record-rmd_w-visit")).toHaveFocus();
    visitsAre();
    fireEvent.click(at("record-rmd_w-read"));   // not pressed with the keyboard: focus stays where it was
    await waitFor(() => expect(screen.queryByTestId("dispute-remedy-record-rmd_w-visit")).toBeNull());
    expect(at("record-rmd_w-visits")).toHaveFocus();
  });

  test("the visits read again after the reader went on to something else: focus stays where they put it", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    const elsewhere = screen.getByTestId("dispute-response-open-dsp-1");
    elsewhere.focus();
    await act(async () => { answer({ data: { items: [visit()] } }); });
    expect(at("record-open-rmd_w")).toBeEnabled();
    expect(elsewhere).toHaveFocus();
  });

  test("the visits read again after the reader put focus on nothing: it is not taken back to the button", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    at("read-rmd_w").blur();   // a press on an empty part of the page
    await act(async () => { answer({ data: { items: [] } }); });
    expect(at("read-rmd_w")).toHaveTextContent("Read your visits again");
    expect(document.body).toHaveFocus();
  });

  test("the visits read again take away the link the reader went on to: focus goes to the visit to choose", async () => {
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    press(at("record-open-rmd_w"));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("record-rmd_w-read"));
    within(at("record-rmd_w")).getByRole("link", { name: "Plan a visit" }).focus();
    await act(async () => { answer({ data: { items: [visit()] } }); });
    expect(within(at("record-rmd_w")).queryByRole("link", { name: "Plan a visit" })).toBeNull();
    expect(at("record-rmd_w-visit")).toHaveFocus();
  });

  test("a list read closes the form the reader went on to while the visits are read again: focus goes to who acts next", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    screen.getByTestId("dispute-response-dsp-1-text").focus();
    await reread(complaintRow([accepted(REWORK)], { version: 6 }));
    expect(screen.queryByTestId("dispute-response-dsp-1")).toBeNull();
    expect(document.body).toHaveFocus();   // the press's own answer comes first: where focus goes can turn on it
    await act(async () => { answer({ data: { items: [] } }); });
    expect(at("read-rmd_w")).toBeEnabled();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveFocus();
  });

  test("a list read closes the form the reader went on to, and they come back to Read your visits again: focus stays on it when the visits land", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    let answer;
    visitsAnswer = () => new Promise((resolve) => { answer = resolve; });
    press(at("read-rmd_w"));
    screen.getByTestId("dispute-response-dsp-1-text").focus();
    await reread(complaintRow([accepted(REWORK)], { version: 6 }));
    expect(screen.queryByTestId("dispute-response-dsp-1")).toBeNull();
    at("read-rmd_w").focus();
    await act(async () => { answer({ data: { items: [] } }); });
    expect(at("read-rmd_w")).toHaveTextContent("Read your visits again");
    expect(at("read-rmd_w")).toHaveFocus();
  });

  test("the visits read again with focus still on the button: it is not focused a second time, which could scroll the page back to it", async () => {
    notShared();
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    const button = at("read-rmd_w");
    press(button);
    const focused = jest.spyOn(button, "focus");
    await waitFor(() => expect(button).toHaveTextContent("Read your visits again"));
    expect(at("read-rmd_w")).toBe(button);
    expect(button).toHaveFocus();
    expect(focused).not.toHaveBeenCalled();
  });

  test("the first visits read lands while focus is on the offer form's words about it: focus goes to the remedy to choose, not out of the form", async () => {
    let answer;
    await openCaseWith(() => new Promise((resolve) => { answer = resolve; }), complaintRow([]));
    openOffer();
    fireEvent.change(offer("detail"), { target: { value: "I am sorry" } });
    screen.getByTestId("dispute-offer-read-visits-dsp-1").focus();
    await act(async () => { answer({ data: { items: [] } }); });
    expect(screen.queryByTestId("dispute-offer-read-visits-dsp-1")).toBeNull();
    expect(offer("kind")).toHaveFocus();
    expect(offer("detail")).toHaveValue("I am sorry");
  });

  test("the first visits read lands while focus is on Record the rework, and none fits: the button goes, and focus goes to who acts next", async () => {
    notShared();
    let answer;
    await openCaseWith(() => new Promise((resolve) => { answer = resolve; }), complaintRow([accepted(REWORK)]));
    at("record-open-rmd_w").focus();
    await act(async () => { answer({ data: { items: [] } }); });
    expect(screen.queryByTestId("dispute-remedy-record-open-rmd_w")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveFocus();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(RELEASE_IT);
  });

  test("the first visits read lands while focus is on the record form's words: they can still hold it once there is a visit to choose", async () => {
    let answer;
    await openCaseWith(() => new Promise((resolve) => { answer = resolve; }), complaintRow([accepted(REWORK)]));
    press(at("record-open-rmd_w"));
    expect(at("record-rmd_w-visits")).toHaveFocus();
    await act(async () => { answer({ data: { items: [visit()] } }); });
    expect(at("record-rmd_w-visit")).toBeEnabled();
    expect(at("record-rmd_w-visits")).toHaveAttribute("tabindex", "-1");   // a browser drops focus from words that lose it
    expect(at("record-rmd_w-visits")).toHaveFocus();
  });

  test("the offer form's Try again goes once the visits are read: focus goes to the remedy to choose", async () => {
    await openCaseWith(() => Promise.reject(new Error("Network Error")), complaintRow([]));
    openOffer();
    visitsAre();
    press(screen.getByTestId("dispute-offer-read-visits-dsp-1"));
    await waitFor(() => expect(screen.queryByTestId("dispute-offer-read-visits-dsp-1")).toBeNull());
    expect(offer("kind")).toHaveFocus();
  });

  test("an offer refused: focus goes to the server's words, and what was typed stays", async () => {
    disputePost.mockImplementationOnce(() => Promise.reject(refused(422, "Financial remedies together would exceed the invoice total.")));
    await openCaseWith(visitsAnswer, complaintRow([]));
    openOffer();
    fireEvent.change(offer("kind"), { target: { value: "credit" } });
    fireEvent.change(screen.getByLabelText("Amount in dollars and cents, above 0, such as 75.50"), { target: { value: "999999" } });
    fireEvent.change(offer("detail"), { target: { value: "For the lost shoe" } });
    press(offer("send"));
    await waitFor(() => expect(notice()).toHaveFocus());
    expect(notice()).toHaveTextContent("Financial remedies together would exceed the invoice total.");
    expect(offer("amount")).toHaveValue("999999");
  });

  test("the first visits read takes away what the reader went on to while an offer is out, then the offer is refused: focus goes to the server's words", async () => {
    let answer, refuse;
    disputePost.mockImplementationOnce(() => new Promise((_, reject) => { refuse = reject; }));
    await openCaseWith(() => new Promise((resolve) => { answer = resolve; }), complaintRow([]));
    openOffer();
    fireEvent.change(offer("detail"), { target: { value: "I am sorry" } });
    press(offer("send"));
    screen.getByTestId("dispute-offer-read-visits-dsp-1").focus();
    await act(async () => { answer({ data: { items: [] } }); });
    expect(screen.queryByTestId("dispute-offer-read-visits-dsp-1")).toBeNull();
    await act(async () => { refuse(refused(422, "Say more about what you offer.")); });
    expect(notice()).toHaveTextContent("Say more about what you offer.");
    expect(notice()).toHaveFocus();
    expect(offer("detail")).toHaveValue("I am sorry");
  });

  // ---- what was said of a step goes once the case has moved on from it ----

  const reread = async (row) => {
    disputesAnswer = () => Promise.resolve({ data: { items: [row], kinds: ["service_complaint"] } });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
    await flush();
  };

  test("a record said not done since: \"The payer confirms it next\" goes when the list is read again, and not before", async () => {
    const landed = complaintRow([recorded(CREDIT)], { version: 6 });
    disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: { ...landed, remedies: [{ ...landed.remedies[0], fulfil_request_id: body.request_id }] } }));
    await openCaseWith(visitsAnswer, complaintRow([accepted(CREDIT)]));
    fireEvent.click(at("record-open-rmd_c"));
    type("dispute-remedy-record-rmd_c-text", "Taken off invoice 77");
    press(at("record-rmd_c-send"));
    await waitFor(() => expect(notice()).toHaveTextContent("Recorded. The payer confirms it next."));
    expect(notice()).toHaveFocus();
    await reread(landed);
    expect(notice()).toHaveTextContent("Recorded. The payer confirms it next.");
    await reread(complaintRow([accepted(CREDIT)], { version: 7 }));
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: you, to do what was accepted and record it.");
  });

  // ---- what has focus goes away with no press: a read shows the case has moved ----

  test("a list read out since before the step lands after its answer, and shows more: focus goes from its words to who acts next", async () => {
    let list;
    const landed = complaintRow([recorded(CREDIT)], { version: 6 });
    disputePost.mockImplementationOnce((_, body) => Promise.resolve({ data: { ...landed, remedies: [{ ...landed.remedies[0], fulfil_request_id: body.request_id }] } }));
    await openCaseWith(visitsAnswer, complaintRow([accepted(CREDIT)]));
    disputesAnswer = () => new Promise((resolve) => { list = resolve; });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
    press(at("record-open-rmd_c"));
    type("dispute-remedy-record-rmd_c-text", "Taken off invoice 77");
    press(at("record-rmd_c-send"));
    await waitFor(() => expect(notice()).toHaveFocus());
    await act(async () => { list({ data: { items: [complaintRow([accepted(CREDIT)], { version: 7 })], kinds: ["service_complaint"] } }); });
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveFocus();
  });

  test("a read closes the form being filled in: focus goes to who acts next, or to the words about what was typed", async () => {
    await openCaseWith(visitsAnswer, complaintRow([]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    expect(screen.getByTestId("dispute-response-dsp-1-text")).toHaveFocus();
    await reread(complaintRow([], { version: 6 }));
    expect(screen.queryByTestId("dispute-response-dsp-1")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveFocus();
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    type("dispute-response-dsp-1-text", "I came on the 3rd");
    await reread(complaintRow([], { version: 7 }));
    expect(notice()).toHaveTextContent("what was typed in it was not recorded");
    expect(notice()).toHaveFocus();
  });

  test("a read takes away what has focus while a step is out: focus waits for the step's answer, and goes to it", async () => {
    let answer;
    notShared();
    disputePost.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    await openCaseWith(() => Promise.resolve({ data: { items: [] } }), complaintRow([accepted(REWORK)]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    type("dispute-response-dsp-1-text", "I came on the 3rd");
    press(screen.getByTestId("dispute-response-dsp-1-send"));
    const toggle = screen.getByTestId("provider-dispute-toggle-dsp-1");
    press(toggle);   // closed and opened again: the step is still out, and this view was not the one that sent it
    press(toggle);
    at("read-rmd_w").focus();
    const released = [{ ...accepted(REWORK), state: "released" }];
    await reread(complaintRow(released, { version: 6 }));
    expect(screen.queryByTestId("dispute-remedy-read-rmd_w")).toBeNull();
    expect(document.body).toHaveFocus();
    await act(async () => { answer({ data: complaintRow(released, { version: 7 }) }); });
    expect(notice()).toHaveTextContent("Response recorded.");
    expect(notice()).toHaveFocus();
  });

  test("a list read lifts the hold while focus is on Read the case again: focus goes to the words that take its place", async () => {
    disputePost.mockImplementationOnce(() => Promise.reject(new Error("Network Error")));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCaseWith(visitsAnswer, complaintRow([]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    type("dispute-response-dsp-1-text", "I came on the 3rd");
    press(screen.getByTestId("dispute-response-dsp-1-send"));
    await waitFor(() => expect(screen.getByTestId("dispute-reread-dsp-1")).toBeEnabled());
    screen.getByTestId("dispute-reread-dsp-1").focus();
    await reread(complaintRow([]));
    expect(screen.queryByTestId("dispute-reread-dsp-1")).toBeNull();
    expect(notice()).toHaveTextContent("The case was read again; check it before trying again.");
    expect(notice()).toHaveFocus();
  });

  test.each([403, 422])("a step refused %s: its words stay when the case is read at a higher version", async (status) => {
    disputePost.mockImplementationOnce(() => Promise.reject(refused(status, "That step was refused.")));
    await openCaseWith(visitsAnswer, complaintRow([], { status: "submitted" }));
    press(screen.getByTestId("dispute-acknowledge-dsp-1"));
    await waitFor(() => expect(notice()).toHaveTextContent("That step was refused."));
    await reread(complaintRow([], { status: "received", version: 6 }));
    expect(screen.getByTestId("dispute-review-dsp-1")).toBeEnabled();
    expect(notice()).toHaveTextContent("That step was refused.");
    expect(notice()).toHaveFocus();
  });

  test("a read shows the case has moved while focus is on something that stays: it is left there", async () => {
    await openCaseWith(visitsAnswer, complaintRow([]));
    press(screen.getByTestId("dispute-response-open-dsp-1"));
    const elsewhere = screen.getByTestId("provider-dispute-toggle-dsp-1");
    elsewhere.focus();
    await reread(complaintRow([], { version: 6 }));
    expect(screen.queryByTestId("dispute-response-dsp-1")).toBeNull();
    expect(elsewhere).toHaveFocus();
  });

  test("a step answered after a list read that already shows more: its words are still said, until the case moves again", async () => {
    let answer;
    disputePost.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
    await openCaseWith(visitsAnswer, complaintRow([]));
    openOffer();
    fireEvent.change(offer("detail"), { target: { value: "I am sorry" } });
    fireEvent.click(offer("send"));
    await reread(complaintRow([{ ...APOLOGY, state: "done" }], { version: 7 }));
    await act(async () => { answer({ data: complaintRow([APOLOGY], { version: 6 }) }); });
    expect(notice()).toHaveTextContent("Remedy offered.");
    await reread(complaintRow([{ ...APOLOGY, state: "done" }], { version: 8, status: "resolved" }));
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  });

  test("a visit planned while the horse was still shared can still be recorded after it is not", async () => {
    centerAnswer = () => Promise.resolve(center({ shared_horses: [] }));
    await openCaseWith(() => Promise.resolve({ data: { items: [visit()] } }), complaintRow([accepted(REWORK)]));
    fireEvent.click(at("record-open-rmd_w"));
    fireEvent.change(at("record-rmd_w-visit"), { target: { value: "pvis_new" } });
    expect(at("record-rmd_w-send")).toBeEnabled();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: you, to do what was accepted and record it.");
  });

  test("a horse no longer shared: the headline names the provider until the visits are read, and while one of two reworks can be recorded", async () => {
    const later = { ...accepted(REWORK), id: "rmd_l", decided_at: "2026-12-05T10:00:00Z" };   // after the visit was planned
    centerAnswer = () => Promise.resolve(center({ shared_horses: [] }));
    serve({ items: [complaintRow([accepted(REWORK), later])] });
    visitsAre(visit());
    renderPage();
    const next = await screen.findByTestId("dispute-next-dsp-1");
    await flush();
    expect(visitReads()).toBe(0);
    expect(next).toHaveTextContent("Next: you, to do what was accepted and record it.");
    fireEvent.click(screen.getByTestId("provider-dispute-toggle-dsp-1"));
    await waitFor(() => expect(visitReads()).toBe(1));
    await flush();
    expect(next).toHaveTextContent("Next: you, to do what was accepted and record it.");
  });

  test("the record form says nothing about visits it has not read: while the first read is out, and after it fails", async () => {
    let fail;
    await openCaseWith(() => new Promise((_, reject) => { fail = reject; }), complaintRow([accepted(REWORK)]));
    fireEvent.click(at("record-open-rmd_w"));
    expect(at("record-rmd_w-visits").textContent).toBe("Reading your visits...");
    await act(async () => { fail(new Error("Network Error")); });
    expect(at("record-rmd_w-visits").textContent).toBe("Your visits could not be read. Read your visits again");
  });

  test("an older visits answer that lands after a newer one is not shown", async () => {
    const answers = [];
    const row = complaintRow([accepted(REWORK)]);
    await openCaseWith(() => new Promise((resolve) => { answers.push(resolve); }), row);
    const listed = async (next) => {   // the list is read again, with the case at another status
      disputesAnswer = () => Promise.resolve({ data: { items: [next], kinds: ["service_complaint"] } });
      fireEvent.click(screen.getByTestId("provider-disputes-reload"));
      await flush();
    };
    await listed({ ...row, version: 6, status: "awaiting_information", information_requests: [{ question: "Which hoof?", answer: null }] });
    await listed({ ...row, version: 7, information_requests: [{ question: "Which hoof?", answer: "Left fore" }] });
    expect(answers).toHaveLength(2);
    await act(async () => { answers[1]({ data: { items: [visit()] } }); });
    await act(async () => { answers[0]({ data: { items: [visit({ id: "pvis_old" })] } }); });
    fireEvent.click(at("record-open-rmd_w"));
    expect(within(at("record-rmd_w-visit")).getAllByRole("option").map((o) => o.value)).toEqual(["", "pvis_new"]);
  });

  test("a credit being typed when the invoice is voided is not turned into another remedy", async () => {
    serve({ items: [complaintRow([])] });
    const Host = ({ rows }) => <ProviderDisputesSection disputes={useDisputes()} invoices={rows} />;   // the page passes its invoices
    const page = (rows) => <MemoryRouter><Host rows={rows} /></MemoryRouter>;
    const { rerender } = render(page([INV]));
    fireEvent.click(await screen.findByTestId("provider-dispute-toggle-dsp-1"));
    await flush();
    openOffer();
    fireEvent.change(offer("kind"), { target: { value: "credit" } });
    fireEvent.change(offer("amount"), { target: { value: "10" } });
    fireEvent.change(offer("detail"), { target: { value: "For the lost shoe" } });
    expect(offer("send")).toBeEnabled();
    rerender(page([{ ...INV, status: "void" }]));
    expect(offer("kind")).toHaveValue("credit");
    expect(offer("detail")).toHaveValue("For the lost shoe");
    expect(offer("gone")).toHaveTextContent("Credit can't be offered now. Choose another remedy.");
    expect(offer("send")).toBeDisabled();
  });

  test("a case that holds ten remedies offers no more, and says why", async () => {
    const ten = Array.from({ length: 10 }, (_, index) => ({ ...APOLOGY, id: `rmd_${index}`, state: "declined" }));
    await openCaseWith(visitsAnswer, complaintRow(ten));
    expect(screen.getByTestId("dispute-offer-full-dsp-1")).toHaveTextContent("This case has 10 remedies, the most it can hold");
    expect(screen.queryByTestId("dispute-offer-open-dsp-1")).toBeNull();
  });

  test("while an offer is undecided the provider waits for it, and may offer another", async () => {
    await openCaseWith(visitsAnswer, complaintRow([APOLOGY]));
    expect(at("steps-rmd_a")).toHaveTextContent("Waiting for the payer to accept or decline it.");
    expect(screen.getByTestId("dispute-offer-open-dsp-1")).toBeEnabled();
  });

  test("while the provider's question is unanswered no remedy can be offered or recorded, and the case says why", async () => {
    await openCaseWith(visitsAnswer, complaintRow([accepted(CREDIT)], { status: "awaiting_information", information_requests: [{ question: "Which hoof?", answer: null }] }));
    expect(screen.getByTestId("dispute-remedies-wait-dsp-1")).toHaveTextContent("Remedies wait until the payer answers your question.");
    expect(screen.queryByTestId("dispute-offer-open-dsp-1")).toBeNull();
    expect(screen.queryByTestId("dispute-remedy-record-open-rmd_c")).toBeNull();
  });

  test.each([["submitted", "submitted"], ["resolved", "resolved"], ["withdrawn", "withdrawn"]])("a %s complaint offers no remedy and reads no visits", async (_, status) => {
    await openCaseWith(visitsAnswer, complaintRow([], { status }));
    expect(screen.queryByTestId("dispute-offer-open-dsp-1")).toBeNull();
    expect(visitReads()).toBe(0);
  });

  test("a case that is not a complaint reads no visits and offers no remedy", async () => {
    await openCaseWith(visitsAnswer, caseRow({ ...RESPONDED, horse_id: "h1" }));
    expect(visitReads()).toBe(0);
    expect(screen.queryByTestId("dispute-offer-open-dsp-1")).toBeNull();
  });

  test("evidence on a visit complaint names the horse's owner, not a payer", async () => {
    await openCaseWith(visitsAnswer, complaintRow([], { source: "provider_visit", invoice_id: null, visit_id: "pvis_1",
      evidence: [{ by: "owner-1", party: "opener", note: "Photo of the hoof", links: [], at: "2026-12-02T10:00:00Z" }] }));
    expect(screen.getByTestId("dispute-details-dsp-1")).toHaveTextContent("Horse's owner, Dec 2, 2026: Photo of the hoof");
    expect(screen.getByTestId("dispute-details-dsp-1")).not.toHaveTextContent("Payer");
  });
});
