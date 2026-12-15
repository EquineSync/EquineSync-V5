// FF-27-R008: what a person typed into a step's form, a step the server answers 404, and the intake form's notice
// after a later read.
//  - An answer that did not arrive, or an error in its place, does not say whether the step was recorded. The case
//    is read again. Every write raises the case's version (core/dispute_cases._act), so the same version means the
//    step had not been recorded when the case was read: the form stays open with what was typed. A higher version
//    means the case moved (this step, or someone else's): the form closes. A 409 records nothing, and the read after
//    it decides the same way.
//  - A step answered 404: the case is read again. If that read is answered 404 too, this reader is no longer a party
//    and the case leaves the list, and the list is read again: if disputes were switched off meanwhile, that read is
//    answered 404 as well and the section goes. Otherwise the server's sentence is shown with how the read went. A 404
//    records nothing, so what was typed follows the read as after a 409: at a higher version the form closes and the
//    case says it was not recorded (or that it may have been, when an earlier send from that form went unanswered);
//    at the same version it stays open.
//  - The intake form says whether the list was read again after a lost answer. If it was not, and Try again reads it
//    later, the form says so.
//  - When the case could not be read again either, nothing typed into any of its forms can be sent until it has been:
//    the notice offers "Read the case again", and a later list read counts too (useDisputes.load). The notice and
//    Send go by the same fact, so they never disagree. Cancel stays available throughout.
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
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
const mockUser = { id: "payer-1" };
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => ({ capture: mockCapture, requestConfig: mockConfig, locked: false, user: mockUser }),
}));

const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];
// payer_access as core/provider_payer_designation.visible_provider_invoices attaches it to a row its horse's owner pays.
const INV = {
  id: "pinv-1", provider_name: "Dr. Vet", horse_name: "Bella", total: 300, status: "open",
  items: [{ description: "Vaccine", amount: 30 }, { description: "Farm call", amount: 270 }],
  payer_access: { basis: "default_owner", payer_kind: "user", payer_id: "payer-1", payer_name: null, basis_ref: "default_owner", access: "payer", can_pay: true },
};
// An event as core/dispute_cases._event stores it: the step, who did it, when, then that step's own detail.
const event = (step, by, at, detail = {}) => ({ step, by, at, ...detail });
const SENT_EVENTS = [event("intake", "payer-1", "2026-12-01T10:00:00Z", { kind: "invoice_dispute" }),
  event("classify", "payer-1", "2026-12-01T10:00:00Z", { kind: "invoice_dispute" }), event("protective_hold", "payer-1", "2026-12-01T10:00:00Z", { amount: 30 })];
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 1, invoice_id: "pinv-1",
  opened_by: "payer-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: SENT_EVENTS, created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
// Sent in one go (version 1), acknowledged by the provider (2), who then asked a question (3): core acknowledge,
// request_information.
const ASKED = caseRow({ status: "awaiting_information", version: 3,
  information_requests: [{ question: "Which day was the visit?", asked_by: "prov-1", asked_at: "2026-12-03T09:00:00Z", answer: null }],
  events: [...SENT_EVENTS, event("received", "prov-1", "2026-12-02T09:00:00Z"), event("information_requested", "prov-1", "2026-12-03T09:00:00Z")] });
// The same case once the payer's answer is recorded (core provide_information): back under review.
const ANSWERED = caseRow({ ...ASKED, status: "under_review", version: 4,
  information_requests: [{ ...ASKED.information_requests[0], answer: "On the 3rd", answered_at: "2026-12-04T09:00:00Z" }],
  events: [...ASKED.events, event("information_provided", "payer-1", "2026-12-04T09:00:00Z")] });
// Acknowledged and nothing else (version 2); and the same case once the payer's evidence is recorded (core add_evidence).
const RECEIVED = caseRow({ status: "received", version: 2, events: [...SENT_EVENTS, event("received", "prov-1", "2026-12-02T09:00:00Z")] });
const WITH_EVIDENCE = caseRow({ ...RECEIVED, version: 3,
  evidence: [{ by: "payer-1", party: "opener", note: "The visit log shows no vaccine", links: [], at: "2026-12-04T09:00:00Z" }],
  events: [...RECEIVED.events, event("evidence", "payer-1", "2026-12-04T09:00:00Z")] });

const refused = (status, detail) => ({ response: { status, data: { detail } } });
const page = (title) => `<html>\r\n<head><title>${title}</title></head>\r\n<body>\r\n<center><h1>${title}</h1></center>\r\n</body>\r\n</html>\r\n`;
const UNKNOWN = "The answer did not arrive, so it is not known whether this step was recorded.";
const ERRORED = "An error came back, so it is not known whether this step was recorded.";
// The answers a write can get that do not say whether it was recorded, and the screen's first sentence for each.
const LOST = [
  ["no answer at all", () => new Error("Network Error"), UNKNOWN],
  ["the server's own failure (500, plain text)", () => ({ response: { status: 500, data: "Internal Server Error" } }), ERRORED],
  ["a gateway's 502 page", () => ({ response: { status: 502, data: page("502 Bad Gateway") } }), ERRORED],
];
const READ_CHECK = "The case was read again; check it before trying again.";
const NOT_READ = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";
// What the case says when a read that is not a step's own answer closes a form with typed text in it: what was typed
// was not recorded (never sent, or sent and refused); or a send from the form got no answer, so it may have been.
const CLOSED = (what) => `This case changed while your ${what} was open, so it was closed and what was typed in it was not recorded. Check the case before writing it again.`;
const CLOSED_AFTER_SEND = (what) => `This case changed while your ${what} was open, so it was closed. What you sent from it may have been recorded: check the case before writing it again.`;

let caseAnswer;
let listAnswer;
function serve(items) {
  listAnswer = () => Promise.resolve({ data: { items, kinds: KINDS } });
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: [INV] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return listAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
}
async function openCase(row) {
  serve([row]);
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId(`payer-dispute-toggle-${row.id}`));
}
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
const listReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
const answerBox = () => screen.getByTestId("dispute-information-dsp-1-text");
const sendButton = () => screen.getByTestId("dispute-information-dsp-1-send");
const readAgain = () => screen.getByTestId("dispute-reread-dsp-1");
const cancel = (testid) => within(screen.getByTestId(testid)).getByRole("button", { name: "Cancel" });
async function typeAnAnswer() {
  await openCase(ASKED);
  fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
  fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
  fireEvent.click(screen.getByTestId("dispute-information-dsp-1-send"));
}

beforeEach(() => {
  jest.clearAllMocks(); api.post.mockReset();
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
});

describe("what was typed into a step, when the step's answer did not arrive or was an error", () => {
  test.each(LOST)("%s, and the case had not moved: the form stays open with what was typed", async (_, error, first) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.resolve({ data: ASKED });   // the same version: the answer was not recorded
    await typeAnAnswer();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${first} ${READ_CHECK}`);
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(screen.getByTestId("dispute-information-dsp-1-send")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);   // never sent again on its own
  });

  test.each(LOST)("%s, and the case cannot be read again either: the form keeps what was typed, and Send is off until the case is read", async (_, error, first) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAnAnswer();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${first} ${NOT_READ}`);
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(sendButton()).toBeDisabled();
    expect(readAgain()).toBeEnabled();
    expect(cancel("dispute-information-dsp-1")).toBeEnabled();
    fireEvent.click(sendButton());
    fireEvent.submit(screen.getByTestId("dispute-information-dsp-1"));   // Enter in a field submits the form too
    await flush();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test.each(LOST)("%s, and the answer had been recorded: the case shows it and the form is gone", async (_, error, first) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    await typeAnAnswer();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${first} ${READ_CHECK}`);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(ANSWERED, "payer"));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(screen.queryByTestId("dispute-information-open-dsp-1")).toBeNull();   // no question is waiting now
  });

  // Evidence can be added again at the same status, so its form is the one that could send the same words twice.
  test.each(LOST)("%s, and the case had moved while the same step still applies: the form closes, so nothing typed is sent twice unseen", async (_, error, first) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.resolve({ data: WITH_EVIDENCE });   // the evidence had been recorded
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${first} ${READ_CHECK}`);
    expect(screen.queryByTestId("dispute-evidence-dsp-1-note")).toBeNull();
    expect(screen.getByTestId("dispute-evidence-open-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test.each(LOST)("%s, evidence, and the case had not moved: the evidence form stays open with what was typed", async (_, error) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.resolve({ data: RECEIVED });
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    await screen.findByTestId("dispute-notice-dsp-1");
    expect(screen.getByTestId("dispute-evidence-dsp-1-note")).toHaveValue("The visit log shows no vaccine");
  });
});

describe("Read the case again, after a lost answer whose re-read failed too", () => {
  async function lostAndNotRead() {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAnAnswer();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(sendButton()).toBeDisabled();
  }

  test("at the same version: Send comes back on with what was typed, and nothing is sent by itself", async () => {
    await lostAndNotRead();
    const caseReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes/dsp-1").length;
    const before = caseReads();
    caseAnswer = () => Promise.resolve({ data: ASKED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(sendButton()).toBeEnabled();
    expect(screen.queryByTestId("dispute-reread-dsp-1")).toBeNull();
    expect(caseReads()).toBe(before + 1);   // the button's own read of the case
    expect(api.get).toHaveBeenLastCalledWith("/disputes/dsp-1", mockConfig);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("at a higher version: the form closes, and the notice says the case was read again and what was sent may have been recorded", async () => {
    await lostAndNotRead();
    caseAnswer = () => Promise.resolve({ data: ANSWERED });   // the answer had been recorded
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED_AFTER_SEND("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(ANSWERED, "payer"));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("when that read fails too: Send stays off and the notice is unchanged", async () => {
    await lostAndNotRead();
    let fail;
    caseAnswer = () => new Promise((_, reject) => { fail = reject; });
    expect(readAgain()).toHaveTextContent("Read the case again");
    fireEvent.click(readAgain());
    expect(readAgain()).toBeDisabled();   // one read at a time
    expect(readAgain()).toHaveTextContent("Reading the case...");
    await act(async () => { fail(new Error("Network Error")); });
    await flush();
    expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(sendButton()).toBeDisabled();
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(readAgain()).toBeEnabled();
    expect(readAgain()).toHaveTextContent("Read the case again");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // The gate is the case's, not one form's: a form opened again, or another form, cannot send either.
  test("a form cancelled and opened again cannot send either until the case is read", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-evidence-dsp-1-send")).toBeDisabled();
    fireEvent.click(cancel("dispute-evidence-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    expect(screen.getByTestId("dispute-evidence-dsp-1-send")).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A step with no form is held too. Otherwise its refusal (a 403, say) would replace the notice, and Send would come
  // back on with the case still unread.
  test("a step with no form is off too until the case is read", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-withdraw-dsp-1")).toBeDisabled();
    caseAnswer = () => Promise.resolve({ data: RECEIVED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-withdraw-dsp-1")).toBeEnabled());
    expect(screen.getByTestId("dispute-evidence-dsp-1-send")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A step that asks once more may already be asking when another step's answer is lost: its second press is off too.
  test("a step already asking once more cannot be confirmed until the case is read", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
    expect(screen.getByTestId("dispute-withdraw-dsp-1-confirm")).toBeEnabled();
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-withdraw-dsp-1-confirm")).toBeDisabled();
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A 409 records nothing: the server refuses before any write, for a version conflict or a rule of its own (a cap,
  // a check on the invoice). Whether the case moved is for a read to say, so with no read the form keeps what was typed
  // and nothing is sent until the case is read. A read at a higher version then closes the form, saying what was typed
  // was not recorded; a read at the same version leaves it open with Send on.
  const refused409 = async () => {
    api.post.mockRejectedValueOnce(refused(409, "The case changed. Reload it and try again."));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(ASKED);
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(sendButton());
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`The case changed. Reload it and try again. ${NOT_READ}`);
  };
  const STANDS = "The case changed. Reload it and try again. The case was read again; this is where it stands now.";

  test("a step refused 409 whose re-read fails: its form keeps what was typed, and nothing is sent until the case is read", async () => {
    await refused409();
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(sendButton()).toBeDisabled();
    expect(screen.getByTestId("dispute-withdraw-dsp-1")).toBeDisabled();
    expect(readAgain()).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a step refused 409 whose re-read fails, then read again at a higher version: the form closes, and the case says what was typed was not recorded", async () => {
    await refused409();
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${STANDS} ${CLOSED("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a step refused 409 whose re-read fails, then read again at the same version: the form keeps what was typed, with Send on", async () => {
    await refused409();
    caseAnswer = () => Promise.resolve({ data: ASKED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(STANDS));
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(sendButton()).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // The first send's answer was lost and the case read at the same version, so it may still be recorded: when a second
  // send is refused 409 and the case is read at a higher version, the first may be the write that moved it.
  test("a send whose answer was lost, read at the same version, then sent again and refused 409 and read at a higher version: what was sent may have been recorded", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.resolve({ data: ASKED });
    await openCase(ASKED);
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(sendButton());
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
    expect(answerBox()).toHaveValue("On the 3rd");
    api.post.mockRejectedValueOnce(refused(409, "The case changed. Reload it and try again."));
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${STANDS} ${CLOSED_AFTER_SEND("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  test("a step refused 409 and read again at once at a higher version: the form closes, and the case says what was typed was not recorded", async () => {
    api.post.mockRejectedValueOnce(refused(409, "The case changed. Reload it and try again."));
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    await openCase(ASKED);
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(sendButton());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${STANDS} ${CLOSED("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
  });

  // Only a read sent after a notice's stamp has read the case after the refusal that notice is about. A case read still
  // out from an earlier hold (the view was closed and opened again, so its button could be pressed once more) cannot
  // say whether a later step was recorded, so it does not lift that step's hold when it lands.
  test("a case read sent before a later lost answer does not lift the hold that answer put on the case", async () => {
    const sendEvidence = () => {
      fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
      fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The visit log shows no vaccine" } });
      fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    };
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    sendEvidence();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    let answerEarly;
    caseAnswer = () => new Promise((resolve) => { answerEarly = resolve; });
    fireEvent.click(readAgain());   // still out
    fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));   // the case closed and opened again
    fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));
    caseAnswer = () => Promise.resolve({ data: RECEIVED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${READ_CHECK}`));
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    sendEvidence();   // lost too, and the case not read again: held again
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`));
    await act(async () => { answerEarly({ data: RECEIVED }); });
    await flush();
    expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-evidence-dsp-1-send")).toBeDisabled();
    expect(api.post).toHaveBeenCalledTimes(2);
  });
});

// Every payer step is held the same way, whichever one's answer was lost. Each row: the case as the server has it
// when that step is offered, how the step is sent, and the control that must then be off.
describe("every payer step is held after its own lost answer, with the case not readable again", () => {
  const PROPOSED = caseRow({ status: "under_review", version: 5,
    outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine",
      by: "prov-1", at: "2026-12-05T10:00:00.111111+00:00" } });
  const CONFIRMING = caseRow({ status: "under_review", version: 7, outcome: { state: "accepted" },
    treatment: { state: "awaiting_confirmation", kind: "rework", note: "Re-vaccinated on the 5th", links: [],
      recorded_by: "prov-1", recorded_at: "2026-12-05T12:00:00.654321+00:00" } });
  const CORRECTING = caseRow({ status: "under_review", version: 6, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } });
  const DRAFT = caseRow({ status: "draft", version: 1 });
  const typed = (name, field = "text") => () => {
    fireEvent.click(screen.getByTestId(`dispute-${name}-open-dsp-1`));
    fireEvent.change(screen.getByTestId(`dispute-${name}-dsp-1-${field}`), { target: { value: "Typed words" } });
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-send`));
  };
  const confirmed = (name) => () => {
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1`));
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-confirm`));
  };
  test.each([
    ["the answer to a question", ASKED, typed("information"), "dispute-information-dsp-1-send"],
    ["an appeal", PROPOSED, typed("appeal"), "dispute-appeal-dsp-1-send"],
    ["saying a correction was not done", CONFIRMING, typed("reject"), "dispute-reject-dsp-1-send"],
    ["reopening an accepted outcome", CORRECTING, typed("reopen"), "dispute-reopen-dsp-1-send"],
    ["adding evidence", RECEIVED, typed("evidence", "note"), "dispute-evidence-dsp-1-send"],
    ["sending a draft", DRAFT, () => fireEvent.click(screen.getByTestId("dispute-submit-dsp-1")), "dispute-submit-dsp-1"],
    ["accepting an outcome", PROPOSED, confirmed("accept"), "dispute-accept-dsp-1"],
    ["confirming a correction", CONFIRMING, confirmed("confirm"), "dispute-confirm-dsp-1"],
    ["withdrawing", RECEIVED, confirmed("withdraw"), "dispute-withdraw-dsp-1"],
  ])("%s", async (_, row, send, control) => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(row);
    send();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId(control)).toBeDisabled();
    expect(readAgain()).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

// A read that is not a step's own answer (on the payer card, "Read the case again") and brings the case at a higher
// version closes the open form, and what was typed goes with it: the case says so, naming the form. A form with
// nothing typed in it closes without words. A step's own answer that closes its form says only what the step's
// answer was (the tests above).
describe("a read that closes a form with typed text in it says so", () => {
  const PROPOSED = caseRow({ status: "under_review", version: 5,
    outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine",
      by: "prov-1", at: "2026-12-05T10:00:00.111111+00:00" } });
  const CONFIRMING = caseRow({ status: "under_review", version: 7, outcome: { state: "accepted" },
    treatment: { state: "awaiting_confirmation", kind: "rework", note: "Re-vaccinated on the 5th", links: [],
      recorded_by: "prov-1", recorded_at: "2026-12-05T12:00:00.654321+00:00" } });
  const CORRECTING = caseRow({ status: "under_review", version: 6, outcome: { state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } });
  const higher = (row) => ({ ...row, version: row.version + 1 });
  const notice = () => screen.getByTestId("dispute-notice-dsp-1").textContent;
  const evidenceNote = () => screen.getByTestId("dispute-evidence-dsp-1-note");
  // Held by a Withdraw whose answer was lost and whose re-read failed; then the evidence form is opened.
  async function heldByWithdraw() {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
  }

  test("evidence typed and never sent, closed by a read at a higher version: the case says it was not recorded", async () => {
    await heldByWithdraw();
    fireEvent.change(evidenceNote(), { target: { value: "The visit log shows no vaccine" } });
    caseAnswer = () => Promise.resolve({ data: WITH_EVIDENCE });   // evidence added from another tab
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED("evidence")}`));
    expect(screen.queryByTestId("dispute-evidence-dsp-1-note")).toBeNull();
    expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveClass("text-equine-clay");
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A step with no form sends no body: its lost answer says nothing about the evidence typed while it was out.
  test("evidence typed, then a Withdraw whose answer was lost: the evidence was never sent, so the words say it was not recorded", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(evidenceNote(), { target: { value: "The visit log shows no vaccine" } });
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(evidenceNote()).toHaveValue("The visit log shows no vaccine");
    caseAnswer = () => Promise.resolve({ data: WITH_EVIDENCE });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED("evidence")}`));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a form typed in and then cleared, closed by the same read: nothing more is said", async () => {
    await heldByWithdraw();
    fireEvent.change(evidenceNote(), { target: { value: "Draft" } });
    fireEvent.change(evidenceNote(), { target: { value: "  " } });
    caseAnswer = () => Promise.resolve({ data: WITH_EVIDENCE });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK}`));
    expect(screen.queryByTestId("dispute-evidence-dsp-1-note")).toBeNull();
    await flush();
    expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK}`);
  });

  test.each(LOST)("an answer sent with %s, whose re-read failed, closed by a read at a higher version: what was sent may have been recorded", async (_, error, first) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAnAnswer();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${first} ${NOT_READ}`);
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${first} ${READ_CHECK} ${CLOSED_AFTER_SEND("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("an answer refused 404, whose re-read failed, closed by a read at a higher version: what was typed was not recorded", async () => {
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAnAnswer();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`Case not found. ${NOT_READ}`);
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`Case not found. The case was read again; this is where it stands now. ${CLOSED("answer")}`));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // Each payer form is named in the words; its send's answer was lost, so what was sent may have been recorded.
  test.each([
    ["appeal", PROPOSED, "appeal"],
    ["note on what was not done", CONFIRMING, "reject"],
    ["reason for reopening", CORRECTING, "reopen"],
    ["evidence", RECEIVED, "evidence"],
  ])("your %s", async (what, row, name) => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(row);
    const field = name === "evidence" ? "note" : "text";
    fireEvent.click(screen.getByTestId(`dispute-${name}-open-dsp-1`));
    fireEvent.change(screen.getByTestId(`dispute-${name}-dsp-1-${field}`), { target: { value: "Typed words" } });
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1-send`));
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    caseAnswer = () => Promise.resolve({ data: higher(row) });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED_AFTER_SEND(what)}`));
    expect(screen.queryByTestId(`dispute-${name}-dsp-1-${field}`)).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A refused send records nothing, and the read after it decides. Here the case is read at a higher version with the
  // same status, where evidence can still be added: only the version closes the form, not the status.
  test.each([
    [409, "The case changed. Reload it and try again.", "The case changed. Reload it and try again."],
    [404, "Case not found", "Case not found."],
  ])("evidence refused %s and read again at a higher version, at a status that still takes evidence: the form closes, and the case says it was not recorded", async (status, detail, first) => {
    api.post.mockRejectedValueOnce(refused(status, detail));
    caseAnswer = () => Promise.resolve({ data: higher(RECEIVED) });
    await openCase(RECEIVED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "Typed words" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
    await waitFor(() => expect(notice()).toBe(`${first} The case was read again; this is where it stands now. ${CLOSED("evidence")}`));
    expect(screen.queryByTestId("dispute-evidence-dsp-1-note")).toBeNull();
    expect(screen.getByTestId("dispute-evidence-open-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

// A step with no form (Accept here) whose answer moves the case closes an open form through its version: the case says
// so after the step's own notice. Only the form's own step closes it without words.
describe("a step that is not the form's own, answering while a form holds typed text", () => {
  const PROPOSED = caseRow({ status: "under_review", version: 5,
    outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine",
      by: "prov-1", at: "2026-12-05T10:00:00.111111+00:00" } });
  const ACCEPTED = { ...PROPOSED, version: 6, outcome: { ...PROPOSED.outcome, state: "accepted" }, treatment: { state: "awaiting_correction", kind: "credit" } };

  test("evidence typed, then the outcome accepted: the acceptance's notice, and the case says the evidence was closed", async () => {
    await openCase(PROPOSED);
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "Visit log" } });
    api.post.mockResolvedValueOnce({ data: ACCEPTED });
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1-confirm"));
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent)
      .toBe(`Accepted. The provider records the correction next. ${CLOSED("evidence")}`));
    expect(screen.queryByTestId("dispute-evidence-dsp-1-note")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

// A step left asking once more ("Accept this outcome as it stands now?") goes back to its button once a read brings
// the case at a higher version, as an open form closes: it is then asked again about the case as it now stands. A
// read at the same version leaves it asking. (A tab with no read since that confirms against a later case is refused:
// Accept names the proposal it was shown, and the server checks it; see the last describe below.)
describe("a step left asking once more, when a read brings the case at a higher version", () => {
  const PROPOSED = caseRow({ status: "under_review", version: 5,
    outcome: { state: "proposed", resolution: "partial", obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine",
      by: "prov-1", at: "2026-12-05T10:00:00.111111+00:00" } });
  const CONFIRMING = caseRow({ status: "under_review", version: 7, outcome: { state: "accepted" },
    treatment: { state: "awaiting_confirmation", kind: "rework", note: "Re-vaccinated on the 5th", links: [],
      recorded_by: "prov-1", recorded_at: "2026-12-05T12:00:00.654321+00:00" } });
  const higher = (row) => ({ ...row, version: row.version + 1 });
  const notice = () => screen.getByTestId("dispute-notice-dsp-1").textContent;
  const addEvidence = () => {
    fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "Visit log" } });
    fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  };

  test.each([
    ["accepting an outcome", PROPOSED, "accept"],
    ["confirming a correction", CONFIRMING, "confirm"],
    ["withdrawing", RECEIVED, "withdraw"],
  ])("%s: another step's answer at a higher version puts it back to its button", async (_, row, name) => {
    await openCase(row);
    fireEvent.click(screen.getByTestId(`dispute-${name}-dsp-1`));
    expect(screen.getByTestId(`dispute-${name}-dsp-1-ask`)).toBeInTheDocument();
    api.post.mockResolvedValueOnce({ data: higher(row) });
    addEvidence();
    await waitFor(() => expect(notice()).toBe("Evidence added."));
    expect(screen.queryByTestId(`dispute-${name}-dsp-1-ask`)).toBeNull();
    expect(screen.getByTestId(`dispute-${name}-dsp-1`)).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("accepting an outcome: \u201cRead the case again\u201d at a higher version puts it back to its button", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(PROPOSED);
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
    addEvidence();   // lost, and the case cannot be read again: held, with Accept still asking
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-accept-dsp-1-confirm")).toBeDisabled();
    caseAnswer = () => Promise.resolve({ data: higher(PROPOSED) });
    fireEvent.click(readAgain());
    await waitFor(() => expect(notice()).toBe(`${UNKNOWN} ${READ_CHECK} ${CLOSED_AFTER_SEND("evidence")}`));
    expect(screen.queryByTestId("dispute-accept-dsp-1-ask")).toBeNull();
    expect(screen.getByTestId("dispute-accept-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("accepting an outcome: a read at the same version leaves it asking", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = () => Promise.resolve({ data: PROPOSED });   // the same version: the evidence was not recorded
    await openCase(PROPOSED);
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
    addEvidence();
    expect((await screen.findByTestId("dispute-notice-dsp-1")).textContent).toBe(`${UNKNOWN} ${READ_CHECK}`);
    expect(screen.getByTestId("dispute-accept-dsp-1-confirm")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});

describe("a step the server answers 404", () => {
  // core/dispute_cases.get answers 404 "Case not found" to anyone who is not a party to the case now.
  test("when the case's own read is answered 404 too, the reader is no longer a party: the case leaves the list and nothing is said", async () => {
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    await openCase(ASKED);
    listAnswer = () => Promise.resolve({ data: { items: [], kinds: KINDS } });   // nor does the list hold it now
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(screen.getByTestId("dispute-information-dsp-1-send"));
    await waitFor(() => expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull());
    await flush();
    expect(api.get).toHaveBeenCalledWith("/disputes/dsp-1", mockConfig);
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  });

  test("when the case cannot be read again, it stays listed under the server's sentence, and the notice says it could not be read again", async () => {
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await typeAnAnswer();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`Case not found. ${NOT_READ}`);
    expect(notice).toHaveClass("text-equine-clay");
    expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
    expect(answerBox()).toHaveValue("On the 3rd");   // as before this change: a 404 never emptied the form
    expect(sendButton()).toBeDisabled();   // the notice says to read the case first, and Send goes by the same fact
    expect(readAgain()).toBeEnabled();
    expect(cancel("dispute-information-dsp-1")).toBeEnabled();
    fireEvent.click(sendButton());
    fireEvent.submit(screen.getByTestId("dispute-information-dsp-1"));
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("when the case's own read answers it at the same version, it stays listed under the server's sentence and the read, with what was typed", async () => {
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    caseAnswer = () => Promise.resolve({ data: ASKED });
    await typeAnAnswer();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe("Case not found. The case was read again; this is where it stands now.");
    expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
    expect(answerBox()).toHaveValue("On the 3rd");
    expect(sendButton()).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  // A 404 records nothing (the server refuses before any write), so when the case's own read shows it moved, the form
  // closes and the case says what was typed was not recorded, as after a 409.
  test("when the case's own read answers it at a higher version, the form closes and the case says what was typed was not recorded", async () => {
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    caseAnswer = () => Promise.resolve({ data: ANSWERED });
    await typeAnAnswer();
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent)
      .toBe(`Case not found. The case was read again; this is where it stands now. ${CLOSED("answer")}`));
    expect(screen.queryByTestId("dispute-information-dsp-1-text")).toBeNull();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("when the case's own read is answered 404 too, the list is read again: the reader's other cases stay listed", async () => {
    const OTHER = caseRow({ id: "dsp-2", summary: "The farm call was charged twice", version: 1 });
    serve([ASKED, OTHER]);
    render(<OwnerProviderInvoicesCard />);
    fireEvent.click(await screen.findByTestId("payer-dispute-toggle-dsp-1"));
    expect(listReads()).toBe(1);
    listAnswer = () => Promise.resolve({ data: { items: [OTHER], kinds: KINDS } });
    api.post.mockRejectedValueOnce(refused(404, "Case not found"));
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(screen.getByTestId("dispute-information-dsp-1-send"));
    await waitFor(() => expect(listReads()).toBe(2));
    await flush();
    expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull();
    expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  });

  // A second case is listed, so dropping the one stepped on does not empty the section by itself: only the list read's
  // 404 hides it.
  test("when disputes were switched off meanwhile, the step, the case read and the list read are all answered 404: the section goes", async () => {
    const OTHER = caseRow({ id: "dsp-2", summary: "The farm call was charged twice", version: 1 });
    serve([ASKED, OTHER]);
    render(<OwnerProviderInvoicesCard />);
    fireEvent.click(await screen.findByTestId("payer-dispute-toggle-dsp-1"));
    expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
    listAnswer = () => Promise.reject(refused(404, "Not Found"));   // every /disputes route answers 404 while the switch is off
    api.post.mockRejectedValueOnce(refused(404, "Not Found"));
    fireEvent.click(screen.getByTestId("dispute-information-open-dsp-1"));
    fireEvent.change(answerBox(), { target: { value: "On the 3rd" } });
    fireEvent.click(screen.getByTestId("dispute-information-dsp-1-send"));
    await waitFor(() => expect(listReads()).toBe(2));
    await waitFor(() => expect(screen.queryByTestId("payer-disputes")).toBeNull());
    expect(screen.queryByTestId("payer-dispute-dsp-2")).toBeNull();
  });
});

describe("the intake form's notice after a later read", () => {
  const id = (name) => screen.getByTestId(`dispute-intake-${name}-pinv-1`);
  const FIRST = "An error came back, so it is not known whether the case was saved";
  const TAIL = "Sending or saving this form again unchanged never makes a second case.";
  const NOT_CHECKED = `${FIRST}, and your disputes could not be read again to check. ${TAIL}`;
  const CHECKED = `${FIRST}. Your disputes were read again: if it was saved, it is listed under Disputes below. ${TAIL}`;
  const COMPLAINT = caseRow({ id: "dsp-new", kind: "service_complaint", lines: [], disputed_amount: 0, protective_hold: false,
    summary: "The farrier left early", created_at: "2026-12-06T10:00:00Z",
    // sent in one go, with no lines to hold: the intake and the one event a send then adds
    events: [event("intake", "payer-1", "2026-12-06T10:00:00Z", { kind: "service_complaint" }), event("classify", "payer-1", "2026-12-06T10:00:00Z", { kind: "service_complaint" })] });
  async function sendComplaintIntoAnError() {
    api.post.mockRejectedValueOnce({ response: { status: 502, data: page("502 Bad Gateway") } });
    serve([]);
    render(<OwnerProviderInvoicesCard />);
    fireEvent.click(await screen.findByTestId("owner-provider-invoice-raise-pinv-1"));
    fireEvent.click(id("kind-service_complaint"));
    fireEvent.change(id("summary"), { target: { value: "The farrier left early" } });
    listAnswer = () => Promise.reject(new Error("Network Error"));
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(NOT_CHECKED));
  }
  const tryAgain = () => fireEvent.click(within(screen.getByTestId("payer-disputes-failed")).getByRole("button", { name: "Try again" }));

  test("a notice that the disputes could not be read again says they were, once Try again has read them", async () => {
    await sendComplaintIntoAnError();
    listAnswer = () => Promise.resolve({ data: { items: [COMPLAINT], kinds: KINDS } });   // it had been saved
    tryAgain();
    await waitFor(() => expect(id("notice").textContent).toBe(CHECKED));
    expect(screen.getByTestId("payer-dispute-dsp-new")).toBeInTheDocument();
    expect(id("summary")).toHaveValue("The farrier left early");
  });

  test("a Try again that fails as well leaves the notice saying they could not be read again", async () => {
    await sendComplaintIntoAnError();
    tryAgain();
    await flush();
    expect(id("notice").textContent).toBe(NOT_CHECKED);
  });
});

// core/dispute_cases: Accept names the proposal it was shown and Confirm the correction (_named), and evidence and a
// response carry a request id, so a send repeated after a lost answer adds one item (_sent_before).
describe("the server is told what each step acts on", () => {
  const SHOWN = caseRow({ status: "under_review", version: 5, outcome: { state: "proposed", resolution: "partial",
    obligation_treatment: "credit", amount: 15, summary: "Credit half the vaccine", by: "prov-1", at: "2026-12-05T10:00:00.111111+00:00" } });
  // The payer appealed SHOWN in another tab (6) and the provider proposed again (7): core appeal_outcome, propose_outcome.
  const NEWER = { ...SHOWN, version: 7, outcome: { ...SHOWN.outcome, amount: 30, summary: "Credit the whole vaccine", at: "2026-12-06T10:00:00.222222+00:00" },
    outcome_history: [{ ...SHOWN.outcome, state: "appealed", appeal: "Half is not enough" }] };
  const REPLACED = "A newer proposal replaced the one you read; nothing was accepted.";
  const NOTE = "The visit log shows no vaccine";
  const note = () => screen.getByTestId("dispute-evidence-dsp-1-note");
  const send = () => screen.getByTestId("dispute-evidence-dsp-1-send");
  async function typeEvidence(text) {
    fireEvent.click(await screen.findByTestId("dispute-evidence-open-dsp-1"));
    fireEvent.change(note(), { target: { value: text } });
  }
  const bodies = () => api.post.mock.calls.map(([, body]) => body);

  test("Accept names the proposal shown; refused because a newer one replaced it, the case is read again and Accept then names the newer one", async () => {
    api.post.mockRejectedValueOnce(refused(409, REPLACED));
    caseAnswer = () => Promise.resolve({ data: NEWER });
    await openCase(SHOWN);
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1-confirm"));
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1").textContent)
      .toBe(`${REPLACED} The case was read again; this is where it stands now.`));
    expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-1/outcome/accept", { proposal_at: SHOWN.outcome.at }, mockConfig);
    expect(screen.getByTestId("dispute-case-dsp-1")).toHaveTextContent("Credit · $30.00");
    api.post.mockResolvedValueOnce({ data: { ...NEWER, version: 8, outcome: { ...NEWER.outcome, state: "accepted" },
      treatment: { state: "awaiting_correction", kind: "credit" } } });
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1"));
    fireEvent.click(screen.getByTestId("dispute-accept-dsp-1-confirm"));
    await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-1/outcome/accept", { proposal_at: NEWER.outcome.at }, mockConfig));
  });

  test.each(LOST)("evidence sent with %s and read at the same version, then sent again: both sends carry one request id", async (_, error) => {
    api.post.mockRejectedValueOnce(error()).mockResolvedValueOnce({ data: WITH_EVIDENCE });
    caseAnswer = () => Promise.resolve({ data: RECEIVED });
    await openCase(RECEIVED);
    await typeEvidence(NOTE);
    fireEvent.click(send());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_CHECK));
    fireEvent.click(send());
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [first, second] = bodies();
    expect(first).toEqual({ note: NOTE, links: [], request_id: expect.any(String) });
    expect(second).toEqual(first);
  });

  test("evidence sent with no answer, read at the same version, then edited and sent: a new request id", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: WITH_EVIDENCE });
    caseAnswer = () => Promise.resolve({ data: RECEIVED });
    await openCase(RECEIVED);
    await typeEvidence(NOTE);
    fireEvent.click(send());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_CHECK));
    fireEvent.change(note(), { target: { value: `${NOTE} on the 3rd` } });
    fireEvent.click(send());
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [first, second] = bodies();
    expect(second).toEqual({ note: `${NOTE} on the 3rd`, links: [], request_id: expect.any(String) });
    expect(second.request_id).not.toBe(first.request_id);
  });

  test("evidence whose answer was lost but which the case then shows: the same words typed again are new evidence", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error")).mockResolvedValueOnce({ data: WITH_EVIDENCE });
    caseAnswer = () => Promise.resolve({ data: { ...WITH_EVIDENCE, evidence: [{ ...WITH_EVIDENCE.evidence[0], request_id: bodies()[0].request_id }] } });
    await openCase(RECEIVED);
    await typeEvidence(NOTE);
    fireEvent.click(send());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_CHECK));
    await typeEvidence(NOTE);   // the read closed the form, with the evidence on the case
    fireEvent.click(send());
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(bodies()[1].request_id).not.toBe(bodies()[0].request_id);
  });

  test("evidence recorded, then the same words sent again as new evidence: a new request id", async () => {
    const TWICE = { ...WITH_EVIDENCE, version: 4, evidence: [...WITH_EVIDENCE.evidence, { ...WITH_EVIDENCE.evidence[0], at: "2026-12-04T10:00:00Z" }] };
    api.post.mockResolvedValueOnce({ data: WITH_EVIDENCE }).mockResolvedValueOnce({ data: TWICE });
    await openCase(RECEIVED);
    await typeEvidence(NOTE);
    fireEvent.click(send());
    await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent("Evidence added."));
    await typeEvidence(NOTE);
    fireEvent.click(send());
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [first, second] = bodies();
    expect(second).toEqual({ note: NOTE, links: [], request_id: expect.any(String) });
    expect(second.request_id).not.toBe(first.request_id);
  });
});
