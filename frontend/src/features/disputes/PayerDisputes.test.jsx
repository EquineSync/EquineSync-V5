// FF-27-R008, payer side: disputes on OwnerProviderInvoicesCard, against the shapes and
// refusals of backend/routes/dispute_cases.py and backend/core/dispute_cases.py.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { api } from "../../lib/api";
import OwnerProviderInvoicesCard from "../../components/OwnerProviderInvoicesCard";
import { nextWords } from "./disputeWords";

jest.mock("../../lib/api", () => {
  const actual = jest.requireActual("../../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockConfig = { _expectedUser: "payer-1", _expectedBarn: "barn-1" };
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;   // stable across renders, as the real hook's is
const mockUser = { id: "payer-1" };
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig, locked: false, user: mockUser }),
}));

const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];
const INV = {
  id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open",
  items: [{ description: "Vaccine", amount: 30 }, { description: "Farm call", amount: 270 }],
};
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "payer-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [{ step: "intake", at: "2026-12-01T10:00:00Z" }],
  created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});

let disputesAnswer;
let caseAnswer;
function serve({ invoices = [INV], items = [], kinds = KINDS } = {}) {
  disputesAnswer = () => Promise.resolve({ data: { items, kinds } });
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: invoices });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return disputesAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
}
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const deferred = () => { let resolve; let reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const id = (name) => screen.getByTestId(`dispute-intake-${name}-pinv-1`);

beforeEach(() => {
  jest.clearAllMocks();
  mockCurrent = true;
  api.post.mockReset();
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
  serve();
});

// ---- switched off first: nothing renders and no write goes out until GET /disputes answers 200 ----

test.each([
  ["404, the switch is off", () => Promise.reject(refused(404, "Not found"))],
  ["403, no facility", () => Promise.reject(refused(403, "Facility unavailable"))],
  ["402, the paywall", () => Promise.reject(refused(402, { code: "payment_required", message: "Add a payment method to start using EquineSync." }))],
  ["401", () => Promise.reject(refused(401, "Not authenticated"))],
  ["500", () => Promise.reject(refused(500, "Internal Server Error"))],
  ["a network failure", () => Promise.reject(new Error("Network Error"))],
  ["a 200 that is not the list", () => Promise.resolve({ data: [] })],
])("%s: the card shows its invoices and nothing about disputes", async (_, answer) => {
  disputesAnswer = answer;
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("owner-provider-invoice-pinv-1")).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes", { ...mockConfig, params: { limit: 200 } }));
  await flush();
  expect(screen.queryByText(/dispute/i)).toBeNull();
  expect(screen.queryByTestId("payer-disputes")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("switched off with no invoices: the card stays away entirely", async () => {
  serve({ invoices: [] });
  disputesAnswer = () => Promise.reject(refused(404, "Not found"));
  const { container } = render(<OwnerProviderInvoicesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes", expect.anything()));
  await flush();
  expect(container).toBeEmptyDOMElement();
});

test("switched on with no invoices but a case: the card shows the case", async () => {
  serve({ invoices: [], items: [caseRow({ invoice_id: "pinv-gone" })] });
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toHaveTextContent("Sent to the provider");
});

test("a chargeback or another writer's row is never listed", async () => {
  serve({ items: [caseRow({ id: "dsp-cb", kind: "chargeback" }), caseRow({ id: "dsp-proc", source: "processor" }), caseRow()] });
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("payer-dispute-dsp-cb")).toBeNull();
  expect(screen.queryByTestId("payer-dispute-dsp-proc")).toBeNull();
});

test("a reload that fails after a good load says so and keeps the list", async () => {
  serve({ items: [caseRow()] });
  api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(screen.getByTestId("dispute-intake-line-0-pinv-1"));
  fireEvent.change(screen.getByTestId("dispute-intake-summary-pinv-1"), { target: { value: "Wrong charge" } });
  disputesAnswer = () => Promise.reject(refused(500, "Internal Server Error"));
  fireEvent.click(screen.getByTestId("dispute-intake-send-pinv-1"));
  expect(await screen.findByTestId("payer-disputes-failed")).toHaveTextContent("Your disputes could not be loaded again.");
  expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
});

// ---- who may raise one ----

test("Raise a dispute: on the reader's own invoices and those they pay; never on a voided one or one they only view", async () => {
  serve({ invoices: [
    INV,
    { ...INV, id: "pinv-paid", status: "paid" },
    { ...INV, id: "pinv-void", status: "void" },
    { ...INV, id: "pinv-pays", payer_access: { access: "payer" } },
    { ...INV, id: "pinv-views", payer_access: { access: "owner_view" } },
  ] });
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("owner-provider-invoice-raise-pinv-1")).toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-invoice-raise-pinv-paid")).toBeInTheDocument();
  expect(screen.getByTestId("owner-provider-invoice-raise-pinv-pays")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-void")).toBeNull();
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-views")).toBeNull();
});

// ---- intake, per kind, with the body POST /disputes takes (OpenIn) ----

async function openIntake() {
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId("owner-provider-invoice-raise-pinv-1"));
  return screen.getByTestId("dispute-intake-form-pinv-1");
}
const summary = (text) => fireEvent.change(id("summary"), { target: { value: text } });

test("the form offers the five kinds the server opens here, never a chargeback, and says who decides", async () => {
  const form = await openIntake();
  for (const kind of ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "service_complaint", "contractual_dispute"]) {
    expect(id(`kind-${kind}`)).toBeInTheDocument();
  }
  expect(within(form).queryByText(/chargeback/i)).toBeNull();
  expect(form).toHaveTextContent("it does not decide it");
  expect(form).toHaveTextContent("an appeal goes back to the same provider");
  expect(form).toHaveTextContent("No one is notified: the provider sees it when they open their disputes.");
  expect(form).toHaveTextContent("A case does not stop payment: the invoice can still be paid.");
});

test("kinds the server does not list are not offered", async () => {
  serve({ kinds: ["invoice_dispute", "service_complaint"] });
  await openIntake();
  expect(id("kind-invoice_dispute")).toBeInTheDocument();
  expect(id("kind-service_complaint")).toBeInTheDocument();
  expect(screen.queryByTestId("dispute-intake-kind-payment_dispute-pinv-1")).toBeNull();
});

const SENT = (kind) => caseRow({ id: "dsp-new", kind, status: "submitted" });
test.each([
  ["invoice_dispute", () => {
    fireEvent.click(id("line-0"));
    fireEvent.change(id("amount-0"), { target: { value: "30" } });
    fireEvent.click(id("line-1"));
  }, { lines: [{ index: 0, amount: 30 }, { index: 1 }], links: [] }],
  ["payment_dispute", () => { fireEvent.click(id("line-1")); }, { lines: [{ index: 1 }], links: [] }],
  ["unauthorized_payment_report", () => {
    fireEvent.click(screen.getByTestId("dispute-intake-links-pinv-1-add"));
    fireEvent.change(screen.getByTestId("dispute-intake-links-pinv-1-type-0"), { target: { value: "charge" } });
    fireEvent.change(screen.getByTestId("dispute-intake-links-pinv-1-id-0"), { target: { value: " ch_123 " } });
  }, { lines: [], links: [{ type: "charge", id: "ch_123" }] }],
  ["service_complaint", () => { expect(screen.queryByTestId("dispute-intake-lines-pinv-1")).toBeNull(); }, { lines: [], links: [] }],
  ["contractual_dispute", () => { expect(screen.queryByTestId("dispute-intake-lines-pinv-1")).toBeNull(); }, { lines: [], links: [] }],
])("intake %s: sends the server's own body and shows the new case", async (kind, fill, expected) => {
  api.post.mockResolvedValueOnce({ data: SENT(kind) });
  await openIntake();
  fireEvent.click(id(`kind-${kind}`));
  fill();
  summary("  The vaccine was not given  ");
  fireEvent.click(id("send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith("/disputes", {
    kind, invoice_id: "pinv-1", summary: "The vaccine was not given", draft: false,
    operation_id: expect.stringMatching(/^dsp-op-.{1,113}$/), ...expected,
  }, mockConfig);
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
  expect(screen.getByTestId("payer-dispute-dsp-new")).toHaveTextContent("Next: the provider, to acknowledge that the case was received.");
  expect(screen.getByTestId("owner-provider-invoice-open-disputes-pinv-1")).toHaveTextContent("A dispute on this invoice is open: sent to the provider.");
});

test("an invoice dispute names at least one line before it can be sent", async () => {
  await openIntake();
  summary("Wrong charge");
  expect(id("send")).toBeDisabled();
  expect(id("draft")).toBeDisabled();
  fireEvent.click(id("line-0"));
  expect(id("send")).toBeEnabled();
});

test.each(["45", "0", "abc"])("a disputed amount of %s is refused before sending, in the server's own words", async (typed) => {
  await openIntake();
  fireEvent.click(id("line-0"));
  fireEvent.change(id("amount-0"), { target: { value: typed } });
  summary("Wrong charge");
  fireEvent.click(id("send"));
  expect(id("notice")).toHaveTextContent("A disputed amount is a number above zero and at most the line's amount.");
  expect(api.post).not.toHaveBeenCalled();
});

test("Save as draft sends draft: true and says only the author sees it", async () => {
  api.post.mockResolvedValueOnce({ data: caseRow({ id: "dsp-draft", status: "draft", protective_hold: false }) });
  await openIntake();
  fireEvent.click(id("kind-contractual_dispute"));
  summary("Board was agreed at $500");
  fireEvent.click(id("draft"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes", expect.objectContaining({ draft: true, kind: "contractual_dispute" }), mockConfig));
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Saved as a draft. Only you see it");
  expect(screen.getByTestId("payer-dispute-dsp-draft")).toHaveTextContent("Draft, not sent");
});

// What came of a raise is said only while it is so (as on a visit, VisitComplaints.test.jsx).
test("a draft saved here is not still said to be the reader's alone once it is sent from Disputes below", async () => {
  api.post.mockResolvedValueOnce({ data: caseRow({ id: "dsp-draft", status: "draft", protective_hold: false }) });
  await openIntake();
  fireEvent.click(id("kind-contractual_dispute"));
  summary("Board was agreed at $500");
  fireEvent.click(id("draft"));
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Saved as a draft. Only you see it");
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-draft"));
  api.post.mockResolvedValueOnce({ data: caseRow({ id: "dsp-draft", status: "submitted", version: 3, protective_hold: false }) });
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-draft"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-draft/submit", undefined, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-draft")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
  expect(screen.queryByTestId("owner-provider-invoice-dispute-done-pinv-1")).toBeNull();
});

test("a dispute sent here and then withdrawn below is not still said to be with the provider", async () => {
  api.post.mockResolvedValueOnce({ data: SENT("service_complaint") });
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Sent.");
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-new"));
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-new"));
  api.post.mockResolvedValueOnce({ data: caseRow({ id: "dsp-new", kind: "service_complaint", status: "withdrawn", version: 3,
    closed_at: "2026-12-03T10:00:00Z", protective_hold: false }) });
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-new-confirm"));
  await waitFor(() => expect(screen.getByTestId("payer-dispute-dsp-new")).toHaveTextContent("Withdrawn"));
  expect(screen.queryByTestId("owner-provider-invoice-dispute-done-pinv-1")).toBeNull();
});

test("a dispute sent here is still said to be with the provider once evidence is added below: a newer version, still sent", async () => {
  api.post.mockResolvedValueOnce({ data: SENT("service_complaint") });
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Sent.");
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-new"));
  fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-new"));
  fireEvent.change(screen.getByTestId("dispute-evidence-dsp-new-note"), { target: { value: "Photo of the gate" } });
  api.post.mockResolvedValueOnce({ data: caseRow({ id: "dsp-new", kind: "service_complaint", status: "submitted", version: 3 }) });
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-new-send"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-new/evidence",
    { note: "Photo of the gate", links: [], request_id: expect.any(String) }, mockConfig));
  await waitFor(() => expect(screen.getByTestId("dispute-evidence-open-dsp-new")).toBeInTheDocument());
  await act(async () => {});
  expect(screen.getByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
});

test("a draft whose answer was lost, withdrawn below, is not said to be sent when the form is sent again", async () => {
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  const draft = caseRow({ id: "dsp-new", kind: "service_complaint", status: "draft", lines: [], disputed_amount: 0, protective_hold: false });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  disputesAnswer = () => Promise.resolve({ data: { items: [draft], kinds: KINDS } });
  fireEvent.click(id("draft"));
  fireEvent.click(await screen.findByTestId("payer-dispute-toggle-dsp-new"));
  const gone = { ...draft, status: "withdrawn", version: 3, closed_at: "2026-12-03T10:00:00Z" };
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-new"));
  api.post.mockResolvedValueOnce({ data: gone });
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-new-confirm"));
  await waitFor(() => expect(screen.getByTestId("payer-dispute-dsp-new")).toHaveTextContent("Withdrawn"));
  // the server answers the same attempt with the case it made, as it stands now (core _replay_if_party)
  api.post.mockResolvedValueOnce({ data: gone });
  await waitFor(() => expect(id("send")).toBeEnabled());
  fireEvent.click(id("send"));
  const said = await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1");
  expect(said).toHaveTextContent("This dispute was already withdrawn, so nothing changed. Raise another if you still need to.");
  expect(said).not.toHaveTextContent("The provider sees it");
});

test("Remove on a linked record leaves focus in the form: on the row before it, then on Link a record", async () => {
  await openIntake();
  fireEvent.click(id("kind-unauthorized_payment_report"));
  press(screen.getByTestId("dispute-intake-links-pinv-1-add"));
  press(screen.getByTestId("dispute-intake-links-pinv-1-add"));
  const removes = () => within(screen.getByTestId("dispute-intake-links-pinv-1")).getAllByRole("button", { name: "Remove" });
  press(removes()[1]);
  expect(screen.getByTestId("dispute-intake-links-pinv-1-type-0")).toHaveFocus();
  press(removes()[0]);
  expect(screen.queryByTestId("dispute-intake-links-pinv-1-type-0")).toBeNull();
  expect(screen.getByTestId("dispute-intake-links-pinv-1-add")).toHaveFocus();
});

test("operation_id: the same attempt keeps its key across retries; a changed form gets a new one", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce(new Error("Network Error"));
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("it is not known whether the case was saved");
  fireEvent.click(id("send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  summary("The farrier left early, before the hind feet");
  await waitFor(() => expect(id("send")).toBeEnabled());
  fireEvent.click(id("send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  const keys = api.post.mock.calls.map((call) => call[1].operation_id);
  expect(keys[0]).toBe(keys[1]);
  expect(keys[2]).not.toBe(keys[0]);
  // each lost answer reads the list again, so a case that was saved after all shows
  expect(api.get.mock.calls.filter(([url]) => url === "/disputes")).toHaveLength(4);
});

test("a second press while the first is in flight sends nothing more", async () => {
  const pending = deferred();
  api.post.mockReturnValueOnce(pending.promise);
  const form = await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.submit(form);
  fireEvent.submit(form);
  fireEvent.click(id("draft"));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { pending.resolve({ data: SENT("service_complaint") }); });
});

test("an answer that arrives after the reader's context changed is ignored", async () => {
  const pending = deferred();
  api.post.mockReturnValueOnce(pending.promise);
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  mockCurrent = false;
  await act(async () => { pending.resolve({ data: SENT("service_complaint") }); });
  expect(screen.queryByTestId("owner-provider-invoice-dispute-done-pinv-1")).toBeNull();
  expect(screen.queryByTestId("payer-dispute-dsp-new")).toBeNull();
});

test.each([
  [refused(403, "Someone else pays this invoice; they raise a dispute about it."), "Someone else pays this invoice; they raise a dispute about it."],
  [refused(409, "This invoice was voided; nothing on it is owed."), "This invoice was voided; nothing on it is owed."],
  [refused(422, "This invoice has no other party to answer a dispute."), "This invoice has no other party to answer a dispute."],
  [refused(403, "A dispute can't be raised from an account for someone under 18. Ask your guardian or the barn."), "A dispute can't be raised from an account for someone under 18. Ask your guardian or the barn."],
  [refused(422, [{ type: "string_too_long", loc: ["body", "summary"], msg: "String should have at most 2000 characters", input: "x", ctx: { max_length: 2000 } }]),
    "summary: String should have at most 2000 characters"],
  [refused(402, { code: "payment_required", message: "Add a payment method to start using EquineSync." }), "Add a payment method to start using EquineSync."],
])("a refused intake shows the server's words (%#)", async (error, words) => {
  api.post.mockRejectedValueOnce(error);
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent(words);
});

test("a 409 on lines already held reads the list again, so the open case shows", async () => {
  api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
  await openIntake();
  fireEvent.click(id("line-0"));
  summary("Wrong charge");
  disputesAnswer = () => Promise.resolve({ data: { items: [caseRow({ id: "dsp-other" })], kinds: KINDS } });
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("An open dispute already covers one of these invoice lines.");
  expect(await screen.findByTestId("payer-dispute-dsp-other")).toBeInTheDocument();
});

// ---- the list: every status in words, with who acts next ----

test.each([
  caseRow({ status: "draft" }),
  caseRow({ status: "submitted" }),
  caseRow({ status: "received" }),
  caseRow({ status: "awaiting_information" }),
  caseRow({ status: "under_review" }),
  caseRow({ status: "under_review", outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15 } }),
  caseRow({ status: "under_review", outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } }),
  caseRow({ status: "under_review", outcome: { state: "accepted" }, treatment: { state: "awaiting_confirmation", kind: "rework" } }),
  caseRow({ status: "resolved", closed_at: "2026-12-03T10:00:00Z" }),
  caseRow({ status: "partially_resolved", closed_at: "2026-12-03T10:00:00Z" }),
  caseRow({ status: "withdrawn", closed_at: "2026-12-03T10:00:00Z" }),
])("the list says the status in words and who acts next (%#)", async (row) => {
  serve({ items: [row] });
  render(<OwnerProviderInvoicesCard />);
  const next = await screen.findByTestId("dispute-next-dsp-1");
  expect(next).toHaveTextContent(nextWords(row, "payer"));
});

// ---- the payer's steps, each with the body its route takes ----

async function openCase(row, invoices = [INV]) {
  serve({ invoices, items: [row] });
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId(`payer-dispute-toggle-${row.id}`));
  return screen.getByTestId(`dispute-case-${row.id}`);
}
const answered = (over) => ({ data: caseRow(over) });
const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed

test("a draft: send it (no body), or withdraw it after a second press", async () => {
  api.post.mockResolvedValueOnce(answered({ status: "submitted" }));
  await openCase(caseRow({ status: "draft", protective_hold: false }));
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/submit", undefined, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
  api.post.mockResolvedValueOnce(answered({ status: "withdrawn", closed_at: "2026-12-02T10:00:00Z", protective_hold: false }));
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("dispute-withdraw-dsp-1-ask")).toHaveTextContent("It closes the case and releases any hold on the invoice.");
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-1/withdraw", undefined, mockConfig));
  expect(await screen.findByTestId("dispute-next-dsp-1")).toHaveTextContent("Closed. No one acts on it now.");
});

test("a held case says reminders pause and payment does not stop", async () => {
  const view = await openCase(caseRow());
  expect(view).toHaveTextContent("While this case is open, the provider's automatic payment reminders skip this invoice. It can still be paid.");
});

test("answer the provider's question: {text}", async () => {
  api.post.mockResolvedValueOnce(answered({ status: "under_review" }));
  await openCase(caseRow({ status: "awaiting_information", information_requests: [{ question: "Which day?", answer: null }] }));
  expect(screen.getByTestId("dispute-case-dsp-1")).toHaveTextContent("Q: Which day?");
  fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-information-dsp-1-text"), { target: { value: " The 3rd " } });
  fireEvent.click(screen.getByTestId("dispute-information-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/information", { text: "The 3rd" }, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("The provider sees it when they open their disputes.");
});

test("add evidence: {note, links, request_id}, a note alone sends links: [], links alone send note: null", async () => {
  api.post.mockResolvedValue(answered({}));
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "Photo of the sealed vial" } });
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/evidence", { note: "Photo of the sealed vial", links: [], request_id: expect.any(String) }, mockConfig));
  fireEvent.click(await screen.findByTestId("dispute-evidence-open-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-links-add"));
  fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-links-type-0"), { target: { value: "refund_receipt" } });
  fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-links-id-0"), { target: { value: "rr_1" } });
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-1/evidence", { note: null, links: [{ type: "refund_receipt", id: "rr_1" }], request_id: expect.any(String) }, mockConfig));
});

const PROPOSED = caseRow({ status: "under_review", responses: [{ text: "Given on the 3rd", at: "2026-12-02T10:00:00Z" }],
  outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine",
    by: "prov-1", at: "2026-12-02T11:00:00.123456+00:00" } });

test("a proposed outcome: accept, naming the proposal shown, after a second press; it waits for the correction", async () => {
  api.post.mockResolvedValueOnce(answered({ status: "under_review", outcome: { ...PROPOSED.outcome, state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } }));
  const view = await openCase(PROPOSED);
  expect(view).toHaveTextContent("Resolved in part · Credit · $15.00");
  expect(view).toHaveTextContent("EquineSync does not decide it.");
  fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("dispute-accept-dsp-1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/outcome/accept", { proposal_at: "2026-12-02T11:00:00.123456+00:00" }, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Accepted. The provider records the correction next.");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to record the credit that was accepted.");
});

test("a proposed outcome: appeal with {text}; it goes back to the same provider", async () => {
  api.post.mockResolvedValueOnce(answered({ status: "under_review", outcome: null, outcome_history: [{ ...PROPOSED.outcome, state: "appealed", appeal: "Half is not enough" }] }));
  await openCase(PROPOSED);
  fireEvent.click(screen.getByTestId("dispute-appeal-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-appeal-dsp-1-text"), { target: { value: "Half is not enough" } });
  fireEvent.click(screen.getByTestId("dispute-appeal-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/outcome/appeal", { text: "Half is not enough" }, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Appealed. The case goes back to the provider.");
  expect(screen.getByTestId("dispute-case-dsp-1")).toHaveTextContent("Appeal: Half is not enough");
});

const RECORDED = caseRow({ status: "under_review", outcome: { state: "accepted", resolution: "full", obligation_treatment: "rework", amount: null },
  treatment: { state: "awaiting_confirmation", kind: "rework", note: "Re-vaccinated on the 5th", links: [], recorded_by: "prov-1",
    recorded_at: "2026-12-05T12:00:00.654321+00:00" } });

test("a recorded correction: confirm it, naming the correction shown, which closes the case", async () => {
  api.post.mockResolvedValueOnce(answered({ ...RECORDED, status: "resolved", closed_at: "2026-12-06T10:00:00Z", treatment: { ...RECORDED.treatment, state: "confirmed" } }));
  await openCase(RECORDED);
  fireEvent.click(screen.getByTestId("dispute-confirm-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-confirm-dsp-1-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/correction/confirm", { correction_at: "2026-12-05T12:00:00.654321+00:00" }, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Confirmed. The case is closed.");
});

test("a recorded correction: say it was not done with {text}", async () => {
  api.post.mockResolvedValueOnce(answered({ ...RECORDED, treatment: { state: "awaiting_correction", kind: "rework", history: [{ note: "Re-vaccinated on the 5th", reason: "No one came" }] } }));
  await openCase(RECORDED);
  fireEvent.click(screen.getByTestId("dispute-reject-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-reject-dsp-1-text"), { target: { value: "No one came" } });
  fireEvent.click(screen.getByTestId("dispute-reject-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/correction/reject", { text: "No one came" }, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Recorded. The correction goes back to the provider.");
});

test("an accepted outcome still due: the payer may reopen it with {text}", async () => {
  api.post.mockResolvedValueOnce(answered({ status: "under_review", outcome: null, treatment: null }));
  await openCase(caseRow({ status: "under_review", outcome: { state: "accepted", obligation_treatment: "refund", amount: 15 }, treatment: { state: "awaiting_correction", kind: "refund" } }));
  fireEvent.click(screen.getByTestId("dispute-reopen-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-reopen-dsp-1-text"), { target: { value: "The invoice was never paid" } });
  fireEvent.click(screen.getByTestId("dispute-reopen-dsp-1-send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/outcome/reopen", { text: "The invoice was never paid" }, mockConfig));
});

test("a 409 reads the case again and says so", async () => {
  api.post.mockRejectedValueOnce(refused(409, "The case changed. Reload it and try again."));
  caseAnswer = (url) => (url === "/disputes/dsp-1"
    ? Promise.resolve(answered({ status: "under_review", outcome: { ...PROPOSED.outcome, state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } }))
    : Promise.reject(refused(404, "Case not found")));
  await openCase(PROPOSED);
  fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-accept-dsp-1-confirm"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("The case changed. Reload it and try again. The case was read again; this is where it stands now.");
  expect(api.get).toHaveBeenCalledWith("/disputes/dsp-1", mockConfig);
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to record the credit that was accepted.");
});

test("a lost answer reads the case again and does not claim the step happened", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  caseAnswer = () => Promise.resolve(answered({ status: "submitted" }));
  await openCase(caseRow({ status: "draft" }));
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("it is not known whether this step was recorded");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to acknowledge");
});

test.each([
  [refused(403, "Only the payer can do that."), "Only the payer can do that."],
  [refused(409, "The case is resolved; that step does not apply now."), "The case is resolved; that step does not apply now."],
  [refused(422, "Say what was not done."), "Say what was not done."],
])("a refused step shows the server's words (%#)", async (error, words) => {
  api.post.mockRejectedValueOnce(error);
  caseAnswer = () => Promise.resolve(answered(RECORDED));
  await openCase(RECORDED);
  fireEvent.click(screen.getByTestId("dispute-reject-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-reject-dsp-1-text"), { target: { value: "x" } });
  fireEvent.click(screen.getByTestId("dispute-reject-dsp-1-send"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(words);
});

test("a step in flight blocks a second press; a late answer after a context change is ignored", async () => {
  const pending = deferred();
  api.post.mockReturnValueOnce(pending.promise);
  await openCase(caseRow({ status: "draft" }));
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  expect(api.post).toHaveBeenCalledTimes(1);
  mockCurrent = false;
  await act(async () => { pending.resolve(answered({ status: "submitted" })); });
  expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: you, to send it to the provider");
});

// ---- readers who only read ----

test("the horse owner of an invoice someone else pays reads the case and sees no steps", async () => {
  const view = await openCase(caseRow({ opened_by: "designee-1" }), [{ ...INV, payer_access: { access: "owner_view" } }]);
  expect(screen.getByTestId("dispute-reader-dsp-1")).toHaveTextContent("You can read this case. The payer acts on it.");
  expect(screen.queryByTestId("dispute-steps-dsp-1")).toBeNull();
  expect(within(view).queryAllByRole("button")).toHaveLength(0);
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to acknowledge");
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-1")).toBeNull();
});

test("a co-owner's shared view says details are withheld and offers no steps", async () => {
  const shared = { id: "dsp-1", kind: "invoice_dispute", status: "under_review", version: 4, source: "provider_invoice", invoice_id: "pinv-1",
    respondent_name: "Dr. Vet", disputed_amount: 30, protective_hold: true, created_at: "2026-12-01T10:00:00Z", closed_at: null,
    lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], outcome: null, treatment: null, details_withheld: true };
  const view = await openCase(shared, [{ ...INV, payer_access: { access: "owner_view" } }]);
  expect(screen.getByTestId("dispute-withheld-dsp-1")).toHaveTextContent("Some details are withheld from this view");
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent("Next: the provider, to continue the review.");
  expect(within(view).queryAllByRole("button")).toHaveLength(0);
});

// ---- review follow-ups ----

test("a draft invoice offers no Raise a dispute", async () => {
  serve({ invoices: [{ ...INV, status: "draft" }] });
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("owner-provider-invoice-pinv-1")).toBeInTheDocument();
  await flush();
  expect(screen.queryByTestId("owner-provider-invoice-raise-pinv-1")).toBeNull();
});

test("links stop at the server's cap of 20", async () => {
  await openIntake();
  for (let n = 0; n < 20; n += 1) fireEvent.click(screen.getByTestId("dispute-intake-links-pinv-1-add"));
  expect(screen.getByTestId("dispute-intake-links-pinv-1-id-19")).toBeInTheDocument();
  expect(screen.queryByTestId("dispute-intake-links-pinv-1-add")).toBeNull();
});

test("a lost draft followed by Send is the same attempt, and the list is read again before another send", async () => {
  const reread = deferred();
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: caseRow({ id: "dsp-draft", status: "draft" }) });
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  disputesAnswer = () => reread.promise;
  fireEvent.click(id("draft"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("Reading your disputes again");
  expect(id("send")).toBeDisabled();
  expect(id("draft")).toBeDisabled();
  // a saved draft is always listed to its author, so the list read again shows it
  await act(async () => { reread.resolve({ data: { items: [caseRow({ id: "dsp-draft", status: "draft" })], kinds: KINDS } }); });
  expect(id("notice")).toHaveTextContent("Your disputes were read again: if it was saved, it is listed under Disputes below.");
  fireEvent.click(id("send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((call) => call[1]);
  expect(first.draft).toBe(true);
  expect(second.draft).toBe(false);
  expect(second.operation_id).toBe(first.operation_id);
  // the server answers a replay with the case that key made, as it stands: here, the draft
  expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveTextContent("Saved as a draft.");
});

test("a lost answer whose list could not be read again says so, and claims no read", async () => {
  const reread = deferred();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  disputesAnswer = () => reread.promise;
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("Reading your disputes again");
  await act(async () => { reread.reject({ response: { status: 500, data: { detail: "boom" } } }); });
  expect(id("notice")).toHaveTextContent("your disputes could not be read again to check");
  expect(id("notice")).not.toHaveTextContent("were read again");
  expect(id("send")).not.toBeDisabled();
});

// core _replay_if_party: a resend after a lost answer, from someone who stopped being a party to the case the first
// send made (a payer designation that ended meanwhile), is answered 404 "Invoice not found", so it never shows them the
// case as it stands now (a party's replay gets that case). The form shows those words alone: it does not say the
// case could not be saved, nor that nothing was sent, since the first send may have made a case they can no longer see.
test("a resend after a lost answer, refused 404 because the sender no longer pays the invoice: the server's words alone", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(refused(404, "Invoice not found"));
  await openIntake();
  fireEvent.click(id("kind-service_complaint"));
  summary("The farrier left early");
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("Your disputes were read again");
  const reads = api.get.mock.calls.filter(([url]) => url === "/disputes").length;
  fireEvent.click(id("send"));
  await waitFor(() => expect(id("notice").textContent).toBe("Invoice not found"));
  const [first, second] = api.post.mock.calls.map((call) => call[1]);
  expect(second.operation_id).toBe(first.operation_id);
  expect(api.get.mock.calls.filter(([url]) => url === "/disputes")).toHaveLength(reads);
  expect(id("summary")).toHaveValue("The farrier left early");
  expect(id("send")).toBeEnabled();
});

test("an invoice case whose invoice is not on the reader's card is read only, even for its opener", async () => {
  const view = await openCase(caseRow({ invoice_id: "pinv-elsewhere" }));
  expect(screen.getByTestId("dispute-reader-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("dispute-steps-dsp-1")).toBeNull();
  expect(within(view).queryAllByRole("button")).toHaveLength(0);
});

test("a visit complaint the reader raised is theirs to act on", async () => {
  await openCase(caseRow({ kind: "service_complaint", source: "provider_visit", invoice_id: null, visit_id: "pvisit_1", lines: [], protective_hold: false }));
  expect(screen.getByTestId("dispute-steps-dsp-1")).toBeInTheDocument();
  expect(screen.getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Visit with Dr. Vet");
  expect(screen.getByTestId("payer-disputes")).toHaveTextContent("linked to the invoice or the visit it is about");
});

test("Not now takes back a step that asks twice, and sends nothing", async () => {
  await openCase(caseRow());
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
  fireEvent.click(within(screen.getByTestId("dispute-withdraw-dsp-1-ask")).getByText("Not now"));
  expect(screen.queryByTestId("dispute-withdraw-dsp-1-ask")).toBeNull();
  expect(screen.getByTestId("dispute-withdraw-dsp-1")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("earlier outcomes and earlier correction rounds are shown", async () => {
  const view = await openCase(caseRow({ status: "under_review",
    outcome: { state: "accepted", resolution: "full", obligation_treatment: "rework", amount: null },
    outcome_history: [
      { state: "appealed", resolution: "partial", obligation_treatment: "credit", amount: 10, appeal: "Ten dollars is not enough" },
      { state: "reopened", resolution: "full", obligation_treatment: "credit", amount: 30, reason: "The credit was never applied" },
    ],
    treatment: { state: "awaiting_correction", kind: "rework", history: [{ note: "Re-vaccinated on the 5th", reason: "No one came" }] } }));
  expect(view).toHaveTextContent("Appealed: Resolved in part · Credit · $10.00");
  expect(view).toHaveTextContent("Appeal: Ten dollars is not enough");
  expect(view).toHaveTextContent("Reopened: Resolved in full · Credit · $30.00");
  expect(view).toHaveTextContent("Reason for reopening: The credit was never applied");
  expect(view).toHaveTextContent("Earlier correction (Re-vaccinated on the 5th) was said not done: No one came");
});

test.each(["refund", "void"])("an accepted %s the provider cannot record here: the payer is told what they can still do", async (kind) => {
  await openCase(caseRow({ status: "under_review", outcome: { state: "accepted", obligation_treatment: kind, amount: kind === "refund" ? 15 : null },
    treatment: { state: "awaiting_correction", kind } }));
  expect(screen.getByTestId("dispute-correction-unrecorded-dsp-1")).toHaveTextContent(
    `The provider can't record this ${kind} on these screens yet: it needs a billing-action id that no screen shows. You can reopen the accepted outcome, or withdraw the case.`);
  expect(screen.getByTestId("dispute-reopen-open-dsp-1")).toBeInTheDocument();
  expect(screen.getByTestId("dispute-withdraw-dsp-1")).toBeInTheDocument();
});

test("closing and reopening a case mid-step keeps the step in flight", async () => {
  const pending = deferred();
  api.post.mockReturnValueOnce(pending.promise);
  await openCase(caseRow({ status: "draft" }));
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));
  expect(screen.getByTestId("dispute-submit-dsp-1")).toBeDisabled();
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { pending.resolve(answered({ status: "submitted" })); });
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
});

test("two presses before the screen updates send the step once", async () => {
  const pending = deferred();
  api.post.mockReturnValueOnce(pending.promise);
  await openCase(caseRow({ status: "draft" }));
  const button = screen.getByTestId("dispute-submit-dsp-1");
  act(() => { button.click(); button.click(); });   // both land before React re-renders the button disabled
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { pending.resolve(answered({ status: "submitted" })); });
});

// ---- remedies on a service complaint (FF-46-R010), as whoever raised it ----

describe("remedies, as whoever raised the complaint", () => {
  // As core/dispute_cases stores them: offer_remedy, decide_remedy, fulfil_remedy, confirm_remedy.
  const APOLOGY = { id: "rmd_a", kind: "apology", detail: "I am sorry about the nail", state: "offered", offered_by: "prov-1", offered_at: "2026-12-02T10:00:00Z" };
  const REWORK = { ...APOLOGY, id: "rmd_w", kind: "rework", detail: "I will come back to re-shoe" };
  const CREDIT = { ...APOLOGY, id: "rmd_c", kind: "financial_correction", method: "credit", amount: 10, detail: "For the lost shoe" };
  const accepted = (remedy) => ({ ...remedy, state: "accepted", decided_at: "2026-12-03T10:00:00Z" });
  const recorded = (remedy, at = "2026-12-04T10:00:00Z", over = {}) => ({ ...accepted(remedy), state: "awaiting_confirmation",
    fulfilled_by: "prov-1", fulfilled_at: at, note: "Credit on the next invoice", links: [], ...over });
  const complaintRow = (remedies, over = {}) => caseRow({ kind: "service_complaint", status: "under_review", version: 5, lines: [],
    disputed_amount: 0, protective_hold: false, horse_id: "h1", summary: "The shoe came loose", remedies, ...over });
  const at = (name) => screen.getByTestId(`dispute-remedy-${name}`);
  const gone = (name) => expect(screen.queryByTestId(`dispute-remedy-${name}`)).toBeNull();
  const notice = () => screen.getByTestId("dispute-notice-dsp-1");
  const sends = (path, body) => waitFor(() => expect(api.post).toHaveBeenLastCalledWith(`/disputes/dsp-1/${path}`, body, mockConfig));

  test("each remedy shows what it is, where it stands and what was said", async () => {
    const round = { fulfilled_by: "prov-1", fulfilled_at: "2026-12-04T10:00:00Z", note: "Credit on the next invoice", rejected_at: "2026-12-05T10:00:00Z", reason: "No credit shows" };
    await openCase(complaintRow([
      { ...APOLOGY, state: "done", decided_at: "2026-12-03T10:00:00Z" },
      { ...REWORK, state: "declined", decided_at: "2026-12-03T10:00:00Z", reason: "I found another farrier" },
      { ...recorded(CREDIT), state: "accepted", history: [round] },
    ]));
    expect(at("rmd_a")).toHaveTextContent("Apology: Accepted");
    expect(at("rmd_a")).toHaveTextContent("I am sorry about the nail");
    expect(at("rmd_w")).toHaveTextContent("Rework: Declined");
    expect(at("rmd_w")).toHaveTextContent("Why it was declined: I found another farrier");
    expect(at("rmd_c")).toHaveTextContent("Credit · $10.00: Accepted, not recorded as done yet");
    expect(at("rmd_c")).toHaveTextContent("An earlier record (Credit on the next invoice) was said not done: No credit shows");
    expect(at("rmd_c")).not.toHaveTextContent("The provider's record");   // the note still on it belongs to the round they refused
  });

  test("accept asks once more, then sends the decision; nothing is sent by the first press", async () => {
    api.post.mockResolvedValueOnce({ data: complaintRow([accepted(REWORK)], { version: 6 }) });
    await openCase(complaintRow([REWORK]));
    fireEvent.click(at("accept-rmd_w"));
    expect(at("accept-rmd_w-ask")).toHaveTextContent("Accept this remedy? The provider then owes it to you.");
    expect(api.post).not.toHaveBeenCalled();
    fireEvent.click(at("accept-rmd_w-confirm"));
    await sends("remedies/rmd_w/decision", { decision: "accept" });
    await waitFor(() => expect(notice()).toHaveTextContent("Accepted."));
    expect(at("rmd_w")).toHaveTextContent("Rework: Accepted, not recorded as done yet");
    gone("accept-rmd_w");
  });

  test("an apology is settled by accepting it, and the question says so", async () => {
    await openCase(complaintRow([APOLOGY]));
    fireEvent.click(at("accept-rmd_a"));
    expect(at("accept-rmd_a-ask")).toHaveTextContent("Accept this apology? That settles this remedy.");
  });

  test.each([["blank", "", null], ["with a reason", "Not sincere", "Not sincere"]])("decline, %s", async (_, typed, reason) => {
    api.post.mockResolvedValueOnce({ data: complaintRow([{ ...APOLOGY, state: "declined", reason }], { version: 6 }) });
    await openCase(complaintRow([APOLOGY]));
    fireEvent.click(at("decline-open-rmd_a"));
    fireEvent.change(at("decline-rmd_a-text"), { target: { value: typed } });
    fireEvent.click(at("decline-rmd_a-send"));
    await sends("remedies/rmd_a/decision", { decision: "decline", reason });
    await waitFor(() => expect(notice()).toHaveTextContent("Declined."));
  });

  test("confirm names the record shown, so the server can refuse one replaced since", async () => {
    const REPLACED = "A newer record of this remedy replaced the one you read; nothing was confirmed.";
    const newer = recorded(CREDIT, "2026-12-06T10:00:00Z", { note: "Credit applied today" });
    api.post.mockRejectedValueOnce(refused(409, REPLACED));
    caseAnswer = () => Promise.resolve({ data: complaintRow([newer], { version: 7 }) });
    await openCase(complaintRow([recorded(CREDIT)]));
    expect(at("rmd_c")).toHaveTextContent("The provider's record: Credit on the next invoice");
    fireEvent.click(at("confirm-rmd_c"));
    fireEvent.click(at("confirm-rmd_c-confirm"));
    await sends("remedies/rmd_c/confirm", { confirmed: true, fulfilled_at: "2026-12-04T10:00:00Z" });
    await waitFor(() => expect(notice().textContent).toBe(`${REPLACED} The case was read again; this is where it stands now.`));
    expect(at("rmd_c")).toHaveTextContent("The provider's record: Credit applied today");
    api.post.mockResolvedValueOnce({ data: complaintRow([{ ...newer, state: "fulfilled" }], { version: 8 }) });
    fireEvent.click(at("confirm-rmd_c"));
    fireEvent.click(at("confirm-rmd_c-confirm"));
    await sends("remedies/rmd_c/confirm", { confirmed: true, fulfilled_at: "2026-12-06T10:00:00Z" });
    await waitFor(() => expect(notice()).toHaveTextContent("Confirmed."));
  });

  test("it was not done: the reason and the record read are sent, and it goes back to the provider", async () => {
    const said = { ...recorded(CREDIT), state: "accepted", history: [{ fulfilled_by: "prov-1", fulfilled_at: "2026-12-04T10:00:00Z",
      note: "Credit on the next invoice", rejected_at: "2026-12-05T10:00:00Z", reason: "No credit shows" }] };
    api.post.mockResolvedValueOnce({ data: complaintRow([said], { version: 6 }) });
    await openCase(complaintRow([recorded(CREDIT)]));
    fireEvent.click(at("undone-open-rmd_c"));
    expect(at("undone-rmd_c-send")).toBeDisabled();   // the server needs to know what was not done
    fireEvent.change(at("undone-rmd_c-text"), { target: { value: "No credit shows" } });
    fireEvent.click(at("undone-rmd_c-send"));
    await sends("remedies/rmd_c/confirm", { confirmed: false, reason: "No credit shows", fulfilled_at: "2026-12-04T10:00:00Z" });
    await waitFor(() => expect(notice()).toHaveTextContent("Recorded. The remedy goes back to the provider."));
  });

  test.each([
    ["with nothing recorded", accepted(REWORK), null],
    ["with a record waiting for confirmation", recorded(REWORK), "2026-12-04T10:00:00Z"],
    ["with a record said not done", { ...recorded(REWORK), state: "accepted", history: [{ fulfilled_at: "2026-12-04T10:00:00Z", reason: "No visit" }] }, "2026-12-04T10:00:00Z"],
  ])(
    "release an owed remedy %s: a reason is needed, and the record read is sent", async (_, remedy, read) => {
      api.post.mockResolvedValueOnce({ data: complaintRow([{ ...remedy, state: "released", reason: "The farrier retired" }], { version: 6 }) });
      await openCase(complaintRow([remedy]));
      fireEvent.click(at("release-open-rmd_w"));
      expect(at("release-rmd_w-send")).toBeDisabled();
      fireEvent.change(at("release-rmd_w-text"), { target: { value: "The farrier retired" } });
      fireEvent.click(at("release-rmd_w-send"));
      await sends("remedies/rmd_w/decision", { decision: "release", reason: "The farrier retired", fulfilled_at: read });
      await waitFor(() => expect(notice()).toHaveTextContent("Released. The provider no longer owes it."));
      expect(at("rmd_w")).toHaveTextContent("Why it was released: The farrier retired");
    });

  test("a release refused because the provider recorded it since: the record is shown, and it can be confirmed instead", async () => {
    const RECORDED = "The provider recorded this remedy as done since you read it; nothing was released.";
    api.post.mockRejectedValueOnce(refused(409, RECORDED));
    caseAnswer = () => Promise.resolve({ data: complaintRow([recorded(REWORK, "2026-12-04T10:00:00Z", { note: "Re-shod on the 4th" })], { version: 6 }) });
    await openCase(complaintRow([accepted(REWORK)]));
    fireEvent.click(at("release-open-rmd_w"));
    fireEvent.change(at("release-rmd_w-text"), { target: { value: "Never came" } });
    fireEvent.click(at("release-rmd_w-send"));
    await waitFor(() => expect(notice()).toHaveTextContent(`${RECORDED} The case was read again; this is where it stands now.`));
    expect(at("rmd_w")).toHaveTextContent("The provider's record: Re-shod on the 4th");
    expect(at("confirm-rmd_w")).toBeEnabled();
  });

  // A decision or a close carries no request id: its repeat is refused, and what is on record is read and shown.
  test.each([
    ["accept", [APOLOGY], "accept-rmd_a", "This remedy has already been decided.", { remedies: [{ ...APOLOGY, state: "done" }] }, "Apology: Accepted"],
    ["close", [], null, "The case is resolved; that step does not apply now.", { status: "resolved", remedies: [], closed_at: "2026-12-06T10:00:00Z" }, null],
  ])("%s: the answer is lost and the case reads as before, so it is sent again; refused, the case shows the first one on record", async (_, remedies, id, detail, landed, shown) => {
    const testid = id ? `dispute-remedy-${id}` : "dispute-close-dsp-1";
    const before = complaintRow(remedies);
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.resolve({ data: before });
    await openCase(before);
    fireEvent.click(screen.getByTestId(testid));
    fireEvent.click(screen.getByTestId(`${testid}-confirm`));
    await waitFor(() => expect(notice()).toHaveTextContent("The case was read again; check it before trying again."));
    api.post.mockRejectedValueOnce(refused(409, detail));
    caseAnswer = () => Promise.resolve({ data: complaintRow(remedies, { version: 6, ...landed }) });
    fireEvent.click(screen.getByTestId(testid));
    fireEvent.click(screen.getByTestId(`${testid}-confirm`));
    await waitFor(() => expect(notice()).toHaveTextContent(`${detail} The case was read again; this is where it stands now.`));
    expect(api.post).toHaveBeenCalledTimes(2);
    if (shown) expect(at("rmd_a")).toHaveTextContent(shown);
    else expect(screen.getByTestId("dispute-case-dsp-1").parentElement).toHaveTextContent("Resolved");
    expect(screen.queryByTestId(testid)).toBeNull();
  });

  test("a step is offered only for the state it applies to", async () => {
    await openCase(complaintRow([APOLOGY, accepted(REWORK), recorded(CREDIT)]));
    for (const name of ["accept-rmd_a", "decline-open-rmd_a", "release-open-rmd_w", "confirm-rmd_c", "undone-open-rmd_c", "release-open-rmd_c"]) expect(at(name)).toBeEnabled();
    for (const name of ["release-open-rmd_a", "confirm-rmd_a", "accept-rmd_w", "confirm-rmd_w", "undone-open-rmd_w", "accept-rmd_c"]) gone(name);
    expect(within(at("steps-rmd_w")).getByRole("button", { name: "Release it" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Credit · $10.00, remedy 3 of 3" })).toBe(at("steps-rmd_c"));
  });

  test("close is not offered while a remedy is open, and the case says what it waits for", async () => {
    await openCase(complaintRow([APOLOGY]));
    expect(screen.getByTestId("dispute-close-wait-dsp-1")).toHaveTextContent("once every offered remedy is accepted or declined and nothing accepted is still owed");
    expect(screen.queryByTestId("dispute-close-dsp-1")).toBeNull();
  });

  test.each([
    ["once every remedy is settled", "under_review", [{ ...APOLOGY, state: "done" }], "Close this complaint? It closes the case as resolved. No other service complaint can be raised about this invoice after that."],
    ["before any remedy was offered", "received", undefined, "No remedy has been offered yet. Close this complaint as resolved? No other service complaint can be raised about this invoice after that."],
  ])("close, %s", async (_, status, remedies, question) => {
    api.post.mockResolvedValueOnce({ data: complaintRow(remedies, { status: "resolved", version: 6, closed_at: "2026-12-06T10:00:00Z" }) });
    await openCase(complaintRow(remedies, { status }));
    fireEvent.click(screen.getByTestId("dispute-close-dsp-1"));
    expect(screen.getByTestId("dispute-close-dsp-1-ask")).toHaveTextContent(question);
    fireEvent.click(screen.getByTestId("dispute-close-dsp-1-confirm"));
    await sends("close", undefined);
    await waitFor(() => expect(notice()).toHaveTextContent("Closed. The complaint is resolved."));
    expect(screen.queryByTestId("dispute-close-dsp-1")).toBeNull();
  });

  test("a visit complaint holds no invoice, so closing it says nothing about one", async () => {
    await openCase(complaintRow([], { source: "provider_visit", invoice_id: null, visit_id: "pvis_1" }));
    fireEvent.click(screen.getByTestId("dispute-close-dsp-1"));
    expect(screen.getByTestId("dispute-close-dsp-1-ask")).toHaveTextContent("Close this complaint as resolved?");
    expect(screen.getByTestId("dispute-close-dsp-1-ask")).not.toHaveTextContent("invoice");
  });

  // core decide_remedy and _refuse_void_credit: accepting or confirming a credit on a voided invoice is refused;
  // declining, "not done" and releasing are not.
  test.each([
    ["offered", CREDIT, "You can decline it.", ["decline-open"], ["accept", "release-open"], "Next: you, to decline the remedy offered, which can't be accepted now."],
    ["accepted", accepted(CREDIT), "You can release it.", ["release-open"], ["confirm", "undone-open"], "Next: you, to release the accepted remedy, which can't be recorded on these screens."],
    ["recorded", recorded(CREDIT), "You can release it, or say it was not done.", ["undone-open", "release-open"], ["confirm"], "Next: you, to release the remedy, which can't be confirmed now, or say it was not done."],
  ])("a credit %s on an invoice voided since: only the steps the server takes are offered, and the case says why", async (_, remedy, words, offered, withheld, next) => {
    await openCase(complaintRow([remedy]), [{ ...INV, status: "void" }]);
    expect(at("blocked-rmd_c")).toHaveTextContent(`This invoice was voided, so a credit on it can't be given. ${words}`);
    for (const name of offered) expect(at(`${name}-rmd_c`)).toBeEnabled();
    for (const name of withheld) gone(`${name}-rmd_c`);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(next);
  });

  test("two remedies with one name are told apart by their place", async () => {
    await openCase(complaintRow([APOLOGY, { ...APOLOGY, id: "rmd_b", detail: "And for the late start" }]));
    expect(screen.getByRole("group", { name: "Apology, remedy 1 of 2" })).toBe(at("steps-rmd_a"));
    expect(screen.getByRole("group", { name: "Apology, remedy 2 of 2" })).toBe(at("steps-rmd_b"));
  });

  test("while the provider's question is unanswered no remedy step or close is offered, and the case says why", async () => {
    await openCase(complaintRow([APOLOGY], { status: "awaiting_information", information_requests: [{ question: "Which hoof?", answer: null }] }));
    expect(screen.getByTestId("dispute-remedies-wait-dsp-1")).toHaveTextContent("Answer the provider's question first.");
    gone("accept-rmd_a");
    expect(screen.queryByTestId("dispute-close-dsp-1")).toBeNull();
  });

  test("a refund remedy can't be recorded on these screens: whoever raised it is told before accepting, and can release it", async () => {
    const refund = { ...CREDIT, id: "rmd_r", method: "refund", amount: 20 };
    await openCase(complaintRow([refund, accepted({ ...refund, id: "rmd_s" })]), [{ ...INV, status: "paid" }]);
    expect(at("unrecorded-rmd_r")).toHaveTextContent("A refund can't be recorded on these screens yet");
    expect(at("unrecorded-rmd_r")).toHaveTextContent("If you accept it, you can only release it here.");
    expect(at("unrecorded-rmd_s")).toHaveTextContent("You can release it.");
    expect(at("release-open-rmd_s")).toBeEnabled();
  });

  test("withdrawing says the open remedies end", async () => {
    await openCase(complaintRow([accepted(REWORK)]));
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
    expect(screen.getByTestId("dispute-withdraw-dsp-1-ask")).toHaveTextContent("Withdraw this case? It closes the case, and the remedies still open on it end.");
  });

  test("an owner who reads a shared view is told the remedies are withheld, and is offered no step", async () => {
    const shared = caseRow({ kind: "service_complaint", status: "under_review", lines: [], details_withheld: true, opened_by: undefined, summary: undefined });
    await openCase(shared, [{ ...INV, payer_access: { access: "owner_view" } }]);
    expect(screen.getByTestId("dispute-withheld-dsp-1")).toHaveTextContent("what was said, the evidence and the notes, and the remedies.");
    expect(screen.queryByTestId("dispute-steps-dsp-1")).toBeNull();
    expect(screen.queryByTestId("dispute-close-dsp-1")).toBeNull();
  });

  test("the steps of a remedy do not show on a case that is not a complaint", async () => {
    await openCase(caseRow({ status: "under_review" }));
    expect(screen.queryByTestId("dispute-close-dsp-1")).toBeNull();
    expect(screen.queryByTestId("dispute-remedies-dsp-1")).toBeNull();
  });

  test("accepting one remedy while typing about another: the case moved, so that form closes and the case says what went with it", async () => {
    api.post.mockResolvedValueOnce({ data: complaintRow([accepted(REWORK), { ...APOLOGY, state: "done" }], { version: 6 }) });
    await openCase(complaintRow([accepted(REWORK), APOLOGY]));
    fireEvent.click(at("release-open-rmd_w"));
    fireEvent.change(at("release-rmd_w-text"), { target: { value: "The farrier retired" } });
    fireEvent.click(at("accept-rmd_a"));
    fireEvent.click(at("accept-rmd_a-confirm"));
    await waitFor(() => expect(notice()).toHaveTextContent("Accepted. This case changed while your reason for releasing it was open, so it was closed and what was typed in it was not recorded."));
  });

  // ---- where focus goes: a pressed control that goes away, or is turned off, drops it to the page ----

  test("Decline: focus goes into its own form, and Cancel puts it back on that remedy's button", async () => {
    await openCase(complaintRow([REWORK, APOLOGY]));
    press(at("decline-open-rmd_a"));
    expect(at("decline-rmd_a-text")).toHaveFocus();
    press(within(at("decline-rmd_a")).getByRole("button", { name: "Cancel" }));
    expect(at("decline-open-rmd_a")).toHaveFocus();
  });

  test("a step that asks once more: focus goes to the question, not to the button that answers it, and Not now puts it back", async () => {
    await openCase(complaintRow([REWORK]));
    press(at("accept-rmd_w"));
    expect(screen.getByText("Accept this remedy? The provider then owes it to you.")).toHaveFocus();
    press(within(at("accept-rmd_w-ask")).getByRole("button", { name: "Not now" }));
    expect(at("accept-rmd_w")).toHaveFocus();
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a step answered: focus goes to what came of it, once the answer is in", async () => {
    const answer = deferred();
    api.post.mockReturnValueOnce(answer.promise);
    await openCase(complaintRow([REWORK, APOLOGY]));
    press(at("accept-rmd_w"));
    press(at("accept-rmd_w-confirm"));
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
    await act(async () => { answer.resolve({ data: complaintRow([accepted(REWORK), APOLOGY], { version: 6 }) }); });
    expect(notice()).toHaveTextContent("Accepted.");
    expect(notice()).toHaveFocus();
  });

  test("a step answered after the reader went on to something else: focus stays where they put it", async () => {
    const answer = deferred();
    api.post.mockReturnValueOnce(answer.promise);
    await openCase(complaintRow([REWORK]));
    press(at("accept-rmd_w"));
    press(at("accept-rmd_w-confirm"));
    const elsewhere = screen.getByTestId("payer-dispute-toggle-dsp-1");
    elsewhere.focus();
    await act(async () => { answer.resolve({ data: complaintRow([accepted(REWORK)], { version: 6 }) }); });
    expect(notice()).toHaveTextContent("Accepted.");
    expect(elsewhere).toHaveFocus();
  });

  test("Not now on a case that can't be acted on until it is read again: focus goes to the words that say so", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(complaintRow([accepted(REWORK), APOLOGY]));
    press(at("accept-rmd_a"));
    press(at("release-open-rmd_w"));
    fireEvent.change(at("release-rmd_w-text"), { target: { value: "Never came" } });
    press(at("release-rmd_w-send"));
    await waitFor(() => expect(screen.getByTestId("dispute-reread-dsp-1")).toBeEnabled());
    press(within(at("accept-rmd_a-ask")).getByRole("button", { name: "Not now" }));
    expect(at("accept-rmd_a")).toBeDisabled();
    expect(notice()).toHaveFocus();
  });

  test("opening a case again moves no focus to what was said before", async () => {
    api.post.mockResolvedValueOnce({ data: complaintRow([accepted(REWORK)], { version: 6 }) });
    await openCase(complaintRow([REWORK]));
    press(at("accept-rmd_w"));
    press(at("accept-rmd_w-confirm"));
    await waitFor(() => expect(notice()).toHaveFocus());
    const toggle = screen.getByTestId("payer-dispute-toggle-dsp-1");
    press(toggle);
    press(toggle);
    expect(notice()).toHaveTextContent("Accepted.");
    expect(toggle).toHaveFocus();
  });

  test("Read the case again: focus is back on it if the read fails, and goes to the notice once it has been read", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(complaintRow([accepted(REWORK)]));
    press(at("release-open-rmd_w"));
    fireEvent.change(at("release-rmd_w-text"), { target: { value: "Never came" } });
    press(at("release-rmd_w-send"));
    await waitFor(() => expect(notice()).toHaveFocus());
    const again = () => screen.getByTestId("dispute-reread-dsp-1");
    const read = deferred();
    caseAnswer = () => read.promise;
    press(again());
    expect(again()).toBeDisabled();
    await act(async () => { read.reject(new Error("Network Error")); });
    expect(again()).toHaveFocus();
    caseAnswer = () => Promise.resolve({ data: complaintRow([accepted(REWORK)]) });
    press(again());
    await waitFor(() => expect(notice()).toHaveFocus());
    expect(screen.queryByTestId("dispute-reread-dsp-1")).toBeNull();
    expect(at("release-rmd_w-text")).toHaveValue("Never came");
  });
});

test("Raise a dispute: focus goes into the form, back to the button on Cancel, to a refusal, and to what came of it", async () => {
  render(<OwnerProviderInvoicesCard />);
  const raise = () => screen.getByTestId("owner-provider-invoice-raise-pinv-1");
  await screen.findByTestId("owner-provider-invoice-raise-pinv-1");
  press(raise());
  expect(id("kind-invoice_dispute")).toHaveFocus();
  press(within(id("form")).getByRole("button", { name: "Cancel" }));
  expect(raise()).toHaveFocus();
  press(raise());
  fireEvent.click(id("kind-service_complaint"));
  summary("The shoe came loose");
  api.post.mockRejectedValueOnce(refused(422, "Say more about what happened."));
  press(id("send"));
  await waitFor(() => expect(id("notice")).toHaveFocus());
  expect(id("notice")).toHaveTextContent("Say more about what happened.");
  api.post.mockResolvedValueOnce({ data: SENT("service_complaint") });
  press(id("send"));
  await waitFor(() => expect(screen.getByTestId("owner-provider-invoice-dispute-done-pinv-1")).toHaveFocus());
});

test.each([
  ["sent", () => Promise.resolve({ data: SENT("service_complaint") }), "owner-provider-invoice-dispute-done-pinv-1"],
  ["refused", () => Promise.reject(refused(422, "Say more about what happened.")), "dispute-intake-notice-pinv-1"],
])("a dispute %s after the reader went on to something else: focus stays where they put it", async (_, answer, said) => {
  const sending = deferred();
  serve({ items: [caseRow({ status: "under_review" })] });
  render(<OwnerProviderInvoicesCard />);
  press(await screen.findByTestId("payer-dispute-toggle-dsp-1"));
  press(screen.getByTestId("dispute-evidence-open-dsp-1"));
  press(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("kind-service_complaint"));
  summary("The shoe came loose");
  api.post.mockReturnValueOnce(sending.promise.then(answer));
  press(id("send"));
  const elsewhere = screen.getByTestId("dispute-evidence-dsp-1-note");
  elsewhere.focus();
  await act(async () => { sending.resolve(); });
  expect(await screen.findByTestId(said)).toBeInTheDocument();
  expect(elsewhere).toHaveFocus();
});

test("a list read shows the case has moved while a step asks once more: the question goes, and focus goes to who acts next", async () => {
  const list = deferred();
  await openCase(PROPOSED);
  press(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("kind-service_complaint"));
  summary("The shoe came loose");
  api.post.mockRejectedValueOnce(refused(409, "A case about this is already open."));
  const reads = api.get.getMockImplementation();
  api.get.mockImplementation((url, config) => (url === "/disputes" ? list.promise : reads(url, config)));
  press(id("send"));
  await waitFor(() => expect(id("notice")).toHaveFocus());
  press(screen.getByTestId("dispute-accept-dsp-1"));
  expect(screen.getByText("Accept this outcome as it stands now?")).toHaveFocus();
  await act(async () => { list.resolve({ data: { items: [{ ...PROPOSED, version: PROPOSED.version + 1 }], kinds: KINDS } }); });
  expect(screen.queryByTestId("dispute-accept-dsp-1-ask")).toBeNull();
  expect(screen.getByTestId("dispute-accept-dsp-1")).toBeEnabled();
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveFocus();
});
