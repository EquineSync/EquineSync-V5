// FF-27-R008, provider side: what the provider typed into a step's form.
//  - An answer that did not arrive does not say whether the step was recorded. The case is read again. Every write
//    raises the case's version (core/dispute_cases._act), so the same version means the step had not been recorded
//    when the case was read: the form stays open with what was typed. A higher version means the case moved (this
//    step, or someone else's): the form closes.
//  - A form left open does not come back by itself. Once a read brings the case at a higher version than the one the
//    form was opened on, the form is closed, so a later read that returns the case to the same status shows the
//    step's button again, not an empty form for a case that has moved on.
//  - When the case could not be read again after a lost answer, Send is off until it has been: a later list read
//    ("Read the list again") counts, as the notice's own words do.
// On the real page (ProviderInvoices) with the real context hook, set up as ProviderDisputes.reread.test.jsx is.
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

const INV = { id: "pinv-1", horse_id: "h1", horse_name: "Bella", total: 300, status: "open", created_at: "2026-11-20T10:00:00Z",
  items: [{ description: "Vaccine", amount: 30 }, { description: "Farm call", amount: 270 }] };
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "owner-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [], created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];   // core KINDS

let listAnswer;
let caseAnswer;
beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockReset();
  listAnswer = () => Promise.resolve({ data: { items: [RECEIVED], kinds: KINDS } });
  api.get.mockImplementation((url) => {
    if (url.startsWith("/editor-sources/")) return Promise.resolve({ data: { source_version: "source-v1" } });
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: { shared_horses: [{ id: "h1", name: "Bella" }], grants: [], entitlements: { capabilities: { recurring_invoices: "locked" } } } });
    if (url === "/service-provider/invoices") return Promise.resolve({ data: [INV] });
    if (url === "/service-provider/payee-options") return Promise.resolve({ data: { default: { kind: "individual" }, individual: { name: "Dr. Vet", status: "eligible" } } });
    if (url === "/disputes") return listAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
});

async function openCase() {
  render(<MemoryRouter><ProviderInvoices /></MemoryRouter>);
  fireEvent.click(await screen.findByTestId("provider-dispute-toggle-dsp-1"));
}

// Acknowledged by the provider (version 3), so it can respond or ask for information.
const RECEIVED = caseRow({ status: "received", version: 3 });
const RESPONDED = caseRow({ status: "received", version: 4,
  responses: [{ by: "prov-1", text: "The vaccine is in the visit log.", at: "2026-12-04T09:00:00Z" }] });
// The provider asked a question from another tab (version 4); the payer answered it (version 5): back under review.
const ASKED = caseRow({ status: "awaiting_information", version: 4,
  information_requests: [{ question: "Which day was the visit?", asked_by: "prov-1", asked_at: "2026-12-04T09:00:00Z", answer: null }] });
const ANSWERED = caseRow({ ...ASKED, status: "under_review", version: 5,
  information_requests: [{ ...ASKED.information_requests[0], answer: "On the 3rd", answered_at: "2026-12-05T09:00:00Z" }] });
const UNKNOWN = "The answer did not arrive, so it is not known whether this step was recorded.";
const READ_CHECK = "The case was read again; check it before trying again.";
const NOT_READ = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";
// What the case says when a read that is not a step's own answer closes a form with typed text in it: what was typed
// was not recorded (never sent, or sent and refused); or a send from the form got no answer, so it may have been.
const CLOSED = (what) => `This case changed while your ${what} was open, so it was closed and what was typed in it was not recorded. Check the case before writing it again.`;
const CLOSED_AFTER_SEND = (what) => `This case changed while your ${what} was open, so it was closed. What you sent from it may have been recorded: check the case before writing it again.`;
const responseSend = () => screen.getByTestId("dispute-response-dsp-1-send");
const responseBox = () => screen.getByTestId("dispute-response-dsp-1-text");
async function typeAResponse() {
  await openCase();
  fireEvent.click(screen.getByTestId("dispute-response-open-dsp-1"));
  fireEvent.change(responseBox(), { target: { value: "The vaccine is in the visit log." } });
}

test("a response whose answer did not arrive, on a case that had not moved: the form stays open with what was typed", async () => {
  caseAnswer = () => Promise.resolve({ data: RECEIVED });
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId("dispute-response-dsp-1-send"));
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice.textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
  expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a response whose answer did not arrive, but which had been recorded: the case shows it and the form is gone", async () => {
  caseAnswer = () => Promise.resolve({ data: RESPONDED });
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByTestId("dispute-response-dsp-1-send"));
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice.textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
  expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  expect(screen.getByTestId("dispute-response-open-dsp-1")).toBeEnabled();
});

test("a form left open does not come back by itself when a later read returns the case to a status that offers it", async () => {
  await typeAResponse();
  listAnswer = () => Promise.resolve({ data: { items: [ASKED], kinds: KINDS } });
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(ASKED, "provider")));
  expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();   // no response is offered while it waits
  listAnswer = () => Promise.resolve({ data: { items: [ANSWERED], kinds: KINDS } });
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(ANSWERED, "provider")));
  expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  expect(screen.getByTestId("dispute-response-open-dsp-1")).toBeEnabled();
  expect(api.post).not.toHaveBeenCalled();
});

test("a later read that brings the case at a higher version closes a form still open on the old one", async () => {
  await typeAResponse();
  listAnswer = () => Promise.resolve({ data: { items: [RESPONDED], kinds: KINDS } });   // responded from another tab
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull());
  expect(screen.getByTestId("dispute-response-open-dsp-1")).toBeEnabled();
});

test("a response whose answer did not arrive, on a case that cannot be read again: Send is off until a later list read has read it", async () => {
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());
  expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
  expect(responseSend()).toBeDisabled();
  expect(within(screen.getByTestId("dispute-response-dsp-1")).getByRole("button", { name: "Cancel" })).toBeEnabled();
  fireEvent.click(responseSend());
  expect(api.post).toHaveBeenCalledTimes(1);
  // Read the list again: the case is at the same version, so the response had not been recorded.
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
  expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
  expect(responseSend()).toBeEnabled();
  expect(screen.queryByTestId("dispute-reread-dsp-1")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

// Only a read sent after a notice's stamp has read the case after the refusal that notice is about. "Read the case
// again" still out when a later list read has lifted the hold cannot say whether a step sent after that was recorded,
// so it does not lift that step's hold when it lands.
test("a case read sent before a later lost answer does not lift the hold that answer put on the case", async () => {
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());
  expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  let answerEarly;
  caseAnswer = () => new Promise((resolve) => { answerEarly = resolve; });
  fireEvent.click(screen.getByTestId("dispute-reread-dsp-1"));   // still out
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));   // the list read lands first and lifts the hold
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
  expect(responseSend()).toBeEnabled();
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());   // lost again, and the case not read again: held again
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`));
  await act(async () => { answerEarly({ data: RECEIVED }); await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  expect(responseSend()).toBeDisabled();
  expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
  expect(api.post).toHaveBeenCalledTimes(2);
});

// A step's stamp is the number of the last read sent when its refusal arrived. A case read pressed just before the
// step is that read: sent before the step, it cannot say whether the step was recorded, so even it lifts nothing.
test("a case read whose number is a later lost answer's stamp does not lift that answer's hold", async () => {
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());
  expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  let answerList;
  listAnswer = () => new Promise((resolve) => { answerList = resolve; });
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));   // a list read, still out
  let answerCase;
  caseAnswer = () => new Promise((resolve) => { answerCase = resolve; });
  fireEvent.click(screen.getByTestId("dispute-reread-dsp-1"));   // a case read sent after it, still out: the last read sent
  await act(async () => { answerList({ data: { items: [RECEIVED], kinds: KINDS } }); });
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());   // no read sent since the case read: its number is this answer's stamp
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`));
  await act(async () => { answerCase({ data: RECEIVED }); await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  expect(responseSend()).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(2);
});

// "Read the case again" is busy only for the hold it was pressed for. A later hold has a later stamp, which the read
// still out cannot lift, so the later hold offers its own read; the earlier read landing first leaves it busy.
test("while a case read pressed for an earlier hold is out, a later hold offers its own read, and that read lifts it", async () => {
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await typeAResponse();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());
  expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  let answerEarly;
  caseAnswer = () => new Promise((resolve) => { answerEarly = resolve; });
  fireEvent.click(screen.getByTestId("dispute-reread-dsp-1"));   // still out
  expect(screen.getByTestId("dispute-reread-dsp-1")).toHaveTextContent("Reading the case...");
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));   // the list read lands first and lifts the hold
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(responseSend());   // lost again, and the case not read again: held again
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`));
  const reread = () => screen.getByTestId("dispute-reread-dsp-1");
  expect(reread()).toBeEnabled();
  expect(reread()).toHaveTextContent("Read the case again");
  let answerLater;
  caseAnswer = () => new Promise((resolve) => { answerLater = resolve; });
  fireEvent.click(reread());
  expect(reread()).toBeDisabled();
  await act(async () => { answerEarly({ data: RECEIVED }); await new Promise((resolve) => setTimeout(resolve, 0)); });
  expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
  expect(reread()).toBeDisabled();   // the earlier read landed; the later one is still out
  expect(reread()).toHaveTextContent("Reading the case...");
  await act(async () => { answerLater({ data: RECEIVED }); });
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
  expect(responseSend()).toBeEnabled();
  expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
  expect(api.post).toHaveBeenCalledTimes(2);
});

// Every provider step is held the same way, whichever one's answer was lost. Each row: the case as the server has it
// when that step is offered, how the step is sent, and the control that must then be off.
describe("every provider step is held after its own lost answer, with the case not readable again", () => {
  const RESPONDED_UNDER_REVIEW = caseRow({ status: "under_review", version: 5,
    responses: [{ by: "prov-1", text: "The vaccine is in the visit log.", at: "2026-12-04T09:00:00Z" }] });
  const CORRECTING = caseRow({ ...RESPONDED_UNDER_REVIEW, version: 7, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } });
  // A refund on an invoice that is not paid (INV is open) cannot be carried out (disputeWords.treatmentBlocked): it can be reopened.
  const BLOCKED = caseRow({ ...RESPONDED_UNDER_REVIEW, version: 7, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "refund" } });
  const fill = (testid, value) => fireEvent.change(screen.getByTestId(testid), { target: { value } });
  const typed = (name, field = "text") => () => {
    fireEvent.click(screen.getByTestId(`dispute-${name}-open-dsp-1`));
    if (name === "outcome") fill("dispute-outcome-dsp-1-amount", "15");
    fill(`dispute-${name}-dsp-1-${field}`, "Typed words");
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-send`));
  };
  const pressed = (testid) => () => fireEvent.click(screen.getByTestId(testid));
  test.each([
    ["acknowledging", caseRow(), pressed("dispute-acknowledge-dsp-1"), "dispute-acknowledge-dsp-1"],
    ["starting the review", RECEIVED, pressed("dispute-review-dsp-1"), "dispute-review-dsp-1"],
    ["a response", RECEIVED, typed("response"), "dispute-response-dsp-1-send"],
    ["asking for information", RECEIVED, typed("request"), "dispute-request-dsp-1-send"],
    ["adding evidence", RECEIVED, typed("evidence", "note"), "dispute-evidence-dsp-1-send"],
    ["proposing an outcome", RESPONDED_UNDER_REVIEW, typed("outcome", "summary"), "dispute-outcome-dsp-1-send"],
    ["recording the correction", CORRECTING, typed("correction", "note"), "dispute-correction-dsp-1-send"],
    ["reopening an accepted outcome", BLOCKED, typed("reopen"), "dispute-reopen-dsp-1-send"],
  ])("%s", async (_, row, send, control) => {
    listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase();
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    send();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId(control)).toBeDisabled();
    expect(screen.getByTestId("dispute-reread-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

// A read that is not a step's own answer (here "Read the list again") and brings the case at a higher version closes
// the open form, and what was typed goes with it: the case says so, naming the form. Nothing is said for a form with
// nothing typed in it, or for a read at the same version, which keeps the form.
describe("a read that closes a form with typed text in it says so", () => {
  const RESPONDED_UNDER_REVIEW = caseRow({ status: "under_review", version: 5,
    responses: [{ by: "prov-1", text: "The vaccine is in the visit log.", at: "2026-12-04T09:00:00Z" }] });
  const CORRECTING = caseRow({ ...RESPONDED_UNDER_REVIEW, version: 7, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } });
  const BLOCKED = caseRow({ ...RESPONDED_UNDER_REVIEW, version: 7, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "refund" } });
  const higher = (row) => ({ ...row, version: row.version + 1 });
  const notice = () => screen.getByTestId("dispute-notice-dsp-1");
  const fill = (testid, value) => fireEvent.change(screen.getByTestId(testid), { target: { value } });
  const open = (name) => fireEvent.click(screen.getByTestId(`dispute-${name}-open-dsp-1`));
  const link = (name) => { fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-links-add`)); fill(`dispute-${name}-dsp-1-links-id-0`, "visit-7"); };
  const readList = (row) => {
    listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  };
  const listReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
  const tick = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

  test.each([
    ["a response", "response", RECEIVED, () => { open("response"); fill("dispute-response-dsp-1-text", "Typed words"); }],
    ["a request for information", "request for information", RECEIVED, () => { open("request"); fill("dispute-request-dsp-1-text", "Typed words"); }],
    ["an outcome's amount alone", "proposed outcome", RESPONDED_UNDER_REVIEW, () => { open("outcome"); fill("dispute-outcome-dsp-1-amount", "15"); }],
    ["an outcome's explanation alone", "proposed outcome", RESPONDED_UNDER_REVIEW, () => { open("outcome"); fill("dispute-outcome-dsp-1-summary", "Typed words"); }],
    ["a correction's note alone", "correction", CORRECTING, () => { open("correction"); fill("dispute-correction-dsp-1-note", "Typed words"); }],
    ["a correction's link alone", "correction", CORRECTING, () => { open("correction"); link("correction"); }],
    ["a reason for reopening", "reason for reopening", BLOCKED, () => { open("reopen"); fill("dispute-reopen-dsp-1-text", "Typed words"); }],
    ["evidence, a link alone", "evidence", RECEIVED, () => { open("evidence"); link("evidence"); }],
  ])("%s typed and never sent, closed by a list read at a higher version: the case says it was not recorded", async (_, what, row, type) => {
    listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
    await openCase();
    type();
    readList(higher(row));
    await waitFor(() => expect(notice().textContent).toBe(CLOSED(what)));
    expect(notice()).toHaveClass("text-equine-clay");
    expect(api.post).not.toHaveBeenCalled();
  });

  test("a form typed in and then cleared, closed by a list read at a higher version: nothing is said", async () => {
    await typeAResponse();
    fireEvent.change(responseBox(), { target: { value: "" } });
    readList(RESPONDED);
    await waitFor(() => expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull());
    await tick();
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  });

  test("a list read at the same version keeps the form and what was typed, and says nothing", async () => {
    await typeAResponse();
    const before = listReads();
    readList(RECEIVED);
    await waitFor(() => expect(listReads()).toBe(before + 1));
    await tick();
    expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  });

  test("a response whose own send got no answer, closed later by a list read at a higher version: what was sent may have been recorded", async () => {
    caseAnswer = () => Promise.resolve({ data: RECEIVED });   // read again at the same version: the form stays open
    await typeAResponse();
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    fireEvent.click(responseSend());
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
    readList(RESPONDED);
    await waitFor(() => expect(notice().textContent).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED_AFTER_SEND("response")}`));
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // What was said of a step goes once a read shows the case has moved on from it, so the words stand alone, in the
  // warning colour (they join a step's own notice below); they are said once, and the next step's own notice takes
  // their place, even though that step raises the version again.
  test("the words take the place of what was said of an earlier step, once, and the next step's notice takes theirs", async () => {
    const WITH_EVIDENCE = caseRow({ ...RECEIVED, version: 4, evidence: [{ by: "prov-1", party: "respondent", note: "Visit log", links: [], at: "2026-12-04T09:00:00Z" }] });
    await openCase();
    open("evidence");
    fill("dispute-evidence-dsp-1-note", "Visit log");
    api.post.mockResolvedValueOnce({ data: WITH_EVIDENCE });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    await waitFor(() => expect(notice().textContent).toBe("Evidence added."));
    expect(notice()).toHaveClass("text-equine-ink");
    open("response");
    fill("dispute-response-dsp-1-text", "Typed words");
    readList(higher(WITH_EVIDENCE));
    await waitFor(() => expect(notice().textContent).toBe(CLOSED("response")));
    expect(notice()).toHaveClass("text-equine-clay");
    api.post.mockResolvedValueOnce({ data: caseRow({ ...WITH_EVIDENCE, status: "under_review", version: 6 }) });
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await waitFor(() => expect(notice().textContent).toBe("Review started."));
    await tick();
    expect(notice().textContent).toBe("Review started.");
    expect(notice()).toHaveClass("text-equine-ink");
  });
});

// A form's own step closes it itself when it answers, or when its lost or errored answer is read again at a higher
// version; nothing more is then said than that step's notice. Its refused answer (409, 404) records nothing and is
// left to the version rule. Any other step's answer that moves the case (a step with no form), and a read that lands
// while a step on the case is out, close it through its version: the case says so after that step's answer, once the
// answer is known, unless the form's own step has closed it by then.
describe("a form closed while a step is out, or by a step that is not its own", () => {
  const refused = (status, detail) => ({ response: { status, data: { detail } } });
  const UNDER_REVIEW = caseRow({ status: "under_review", version: 4 });
  const notice = () => screen.queryByTestId("dispute-notice-dsp-1");
  const readList = (row) => {
    listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  };
  const tick = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  const deferred = () => {
    const out = {};
    out.promise = new Promise((resolve, reject) => { out.resolve = resolve; out.reject = reject; });
    return out;
  };
  async function sendWhileTheListMoves() {
    await typeAResponse();
    const answer = deferred();
    api.post.mockReturnValueOnce(answer.promise);
    fireEvent.click(responseSend());
    readList(RESPONDED);
    await waitFor(() => expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull());
    await tick();
    return answer;
  }

  test("a list read closes a typed response while its send is out: nothing is said until the answer; a refused send then says what was typed was not recorded", async () => {
    const answer = await sendWhileTheListMoves();
    expect(notice()).toBeNull();
    await act(async () => { answer.reject(refused(422, "The response is too long.")); });
    await waitFor(() => expect(notice().textContent).toBe(`The response is too long. ${CLOSED("response")}`));
    expect(notice()).toHaveClass("text-equine-clay");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a list read closes a typed response while its send is out, and the send is then recorded: only its answer is said", async () => {
    const answer = await sendWhileTheListMoves();
    await act(async () => { answer.resolve({ data: RESPONDED }); });
    await waitFor(() => expect(notice().textContent).toBe("Response recorded."));
    await tick();
    expect(notice().textContent).toBe("Response recorded.");
    expect(notice()).toHaveClass("text-equine-ink");
  });

  test("a list read closes a typed response while its send is out, and the send's answer is lost with the case not readable again: what was sent may have been recorded", async () => {
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    const answer = await sendWhileTheListMoves();
    await act(async () => { answer.reject(new Error("Network Error")); });
    await waitFor(() => expect(notice().textContent).toBe(`${UNKNOWN} ${NOT_READ} ${CLOSED_AFTER_SEND("response")}`));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a list read closes a typed response while its send is out, and the send's answer is lost with the case read again at a higher version: only the lost answer's notice is said", async () => {
    caseAnswer = () => Promise.resolve({ data: RESPONDED });
    const answer = await sendWhileTheListMoves();
    await act(async () => { answer.reject(new Error("Network Error")); });
    await waitFor(() => expect(notice().textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
    await tick();
    expect(notice().textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  });

  test("a list read lands while Start the review is out and closes a typed response: nothing is said until the review answers, then the words follow its notice", async () => {
    await typeAResponse();
    const answer = deferred();
    api.post.mockReturnValueOnce(answer.promise);
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    readList(RESPONDED);
    await waitFor(() => expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull());
    await tick();
    expect(notice()).toBeNull();
    await act(async () => { answer.resolve({ data: { ...UNDER_REVIEW, version: 5 } }); });
    await waitFor(() => expect(notice().textContent).toBe(`Review started. ${CLOSED("response")}`));
  });

  test("a typed response, then Start the review whose answer is lost, read again at a higher version: the lost answer's notice, and the case says the response was closed", async () => {
    caseAnswer = () => Promise.resolve({ data: UNDER_REVIEW });
    await typeAResponse();
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await waitFor(() => expect(notice().textContent).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED("response")}`));
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  });

  test("the words go as soon as the next step on the case is sent", async () => {
    await typeAResponse();
    readList(RESPONDED);
    await waitFor(() => expect(notice().textContent).toBe(CLOSED("response")));
    const answer = deferred();
    api.post.mockReturnValueOnce(answer.promise);
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await tick();
    expect(notice()).toBeNull();
    await act(async () => { answer.resolve({ data: { ...UNDER_REVIEW, version: 5 } }); });
    await waitFor(() => expect(notice().textContent).toBe("Review started."));
    await tick();
    expect(notice().textContent).toBe("Review started.");
  });

  test("a typed response, then Start the review: the review's notice, and the case says the response was closed", async () => {
    await typeAResponse();
    api.post.mockResolvedValueOnce({ data: UNDER_REVIEW });
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await waitFor(() => expect(notice().textContent).toBe(`Review started. ${CLOSED("response")}`));
    expect(notice()).toHaveClass("text-equine-clay");
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a typed response, then Start the review answered 409 and read again at a higher version: the 409's notice, and the case says the response was closed", async () => {
    caseAnswer = () => Promise.resolve({ data: UNDER_REVIEW });
    await typeAResponse();
    api.post.mockRejectedValueOnce(refused(409, "The case has moved on."));
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await waitFor(() => expect(notice().textContent)
      .toBe(`The case has moved on. The case was read again; this is where it stands now. ${CLOSED("response")}`));
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  });

  test("a typed response, then Start the review answered 409 with the case not readable again: the response stays open, held until the case is read", async () => {
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAResponse();
    api.post.mockRejectedValueOnce(refused(409, "The case has moved on."));
    fireEvent.click(screen.getByTestId("dispute-review-dsp-1"));
    await waitFor(() => expect(notice().textContent).toBe(`The case has moved on. ${NOT_READ}`));
    expect(responseBox()).toHaveValue("The vaccine is in the visit log.");
    expect(responseSend()).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(1);
    caseAnswer = () => Promise.resolve({ data: UNDER_REVIEW });
    fireEvent.click(screen.getByTestId("dispute-reread-dsp-1"));
    await waitFor(() => expect(notice().textContent)
      .toBe(`The case has moved on. The case was read again; this is where it stands now. ${CLOSED("response")}`));
    expect(screen.queryByTestId("dispute-response-dsp-1-text")).toBeNull();
  });
});

// The server refuses some steps with a 409 for a rule of its own, at an unchanged version: a cap on a case's requests,
// or a reopening while the invoice can still take the accepted outcome. It records nothing, and the read after it
// shows the case did not move, so the form keeps what was typed, with Send on, and the notice gives the server's words.
describe("a form's own step refused 409 at an unchanged version", () => {
  const refused = (status, detail) => ({ response: { status, data: { detail } } });
  const BLOCKED = caseRow({ status: "under_review", version: 7, responses: [{ by: "prov-1", text: "The vaccine is in the visit log.", at: "2026-12-04T09:00:00Z" }],
    outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "refund" } });
  const STANDS = "The case was read again; this is where it stands now.";
  test.each([
    ["a request for information, at the case's cap", RECEIVED, "request", "A case holds at most 25 information requests."],
    ["a reopening, while the invoice can still take the accepted outcome", BLOCKED, "reopen",
      "The invoice can still take the accepted outcome; carry it out, or the payer may reopen it."],
  ])("%s: the form keeps what was typed, with Send on, and the server's words", async (_, row, name, detail) => {
    listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
    caseAnswer = () => Promise.resolve({ data: row });
    await openCase();
    fireEvent.click(screen.getByTestId(`dispute-${name}-open-dsp-1`));
    fireEvent.change(screen.getByTestId(`dispute-${name}-dsp-1-text`), { target: { value: "Typed words" } });
    api.post.mockRejectedValueOnce(refused(409, detail));
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-send`));
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${detail} ${STANDS}`));
    expect(screen.getByTestId(`dispute-${name}-dsp-1-text`)).toHaveValue("Typed words");
    expect(screen.getByTestId(`dispute-${name}-dsp-1-send`)).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});
