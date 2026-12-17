// FF-27-R008: a step, or an intake, answered by a server error. The app server's own failure is status 500 with the
// plain text "Internal Server Error"; a gateway in front of it answers 502 or 504 with an HTML page. None of these
// says whether the write was recorded (no dispute route sends a 5xx of its own with words), so the screen claims
// neither that the step happened nor that nothing changed: it reads the case (or the list) again and asks the reader
// to check before trying again. A 5xx that carries the server's own sentence is shown in those words, as before.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
const event = (step, at, detail = {}) => ({ step, by: "payer-1", at, ...detail });
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "draft", version: 1, invoice_id: "pinv-1",
  opened_by: "payer-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: false,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [event("intake", "2026-12-01T10:00:00Z", { kind: "invoice_dispute" })],
  created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
// The draft, sent the next day: a send adds two events (core/dispute_cases._submitted).
const SENT = caseRow({ status: "submitted", version: 2, protective_hold: true, events: [event("intake", "2026-12-01T10:00:00Z", { kind: "invoice_dispute" }),
  event("classify", "2026-12-02T10:00:00Z", { kind: "invoice_dispute" }), event("protective_hold", "2026-12-02T10:00:00Z", { amount: 30 })] });
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const page = (title) => `<html>\r\n<head><title>${title}</title></head>\r\n<body>\r\n<center><h1>${title}</h1></center>\r\n</body>\r\n</html>\r\n`;
// The answers a write can get that are not the app's own words.
const ERRORS = [
  ["the server's own failure (500, plain text)", () => ({ response: { status: 500, data: "Internal Server Error" } })],
  ["a gateway's 502 page", () => ({ response: { status: 502, data: page("502 Bad Gateway") } })],
  ["a gateway's 504 page", () => ({ response: { status: 504, data: page("504 Gateway Time-out") } })],
];
const ERRORED = "An error came back, so it is not known whether this step was recorded.";
// A 5xx that does carry the server's own sentence. lib/api answers a write's 401 by refreshing the session and sending
// the write again; when the refresh is answered by anything but 401 or 403, the write is rejected with the refresh's
// own error (a refresh answered 401 or 403 ends the session instead). backend/auth_security.py rotate_refresh_token
// answers 503 in these words when it cannot confirm the rotation. The write itself was answered 401, so it was not
// recorded.
const REFRESH_FAILED = "Could not confirm the session refresh. Sign in again.";
// A 4xx is a refusal even when it has no sentence of the app's: a gateway's own 429 page never reached the app.
const GATEWAY_429 = () => ({ response: { status: 429, data: page("429 Too Many Requests") } });
const READ_CHECK = "The case was read again; check it before trying again.";
const NOT_READ = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";

let caseAnswer;
let listAnswer;
const listReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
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
const send = () => fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

beforeEach(() => {
  jest.clearAllMocks(); api.post.mockReset();
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
});

describe("a step answered by a server error", () => {
  test.each(ERRORS)("%s: the case is read again and shown as it stands, and nothing is called refused or unchanged", async (_, error) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.resolve({ data: SENT });   // the step had been recorded
    await openCase(caseRow());
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${ERRORED} ${READ_CHECK}`);
    expect(notice).toHaveClass("text-equine-clay");
    expect(api.get).toHaveBeenCalledWith("/disputes/dsp-1", mockConfig);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(SENT, "payer"));
    expect(screen.queryByTestId("dispute-submit-dsp-1")).toBeNull();   // it is sent: there is no second Send to press
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test.each(ERRORS)("%s, and the case had not moved: it is still read again, and still not called refused", async (_, error) => {
    api.post.mockRejectedValueOnce(error());
    const draft = caseRow();
    caseAnswer = () => Promise.resolve({ data: draft });   // the step had not been recorded
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${ERRORED} ${READ_CHECK}`);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(draft, "payer"));
    expect(screen.getByTestId("dispute-submit-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);   // never sent again on its own
  });

  test.each(ERRORS)("%s, when the case cannot be read again either: it says so and claims no read", async (_, error) => {
    api.post.mockRejectedValueOnce(error());
    caseAnswer = () => Promise.reject(error());
    const draft = caseRow();
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(`${ERRORED} ${NOT_READ}`);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(draft, "payer"));   // still as it was shown
  });

  test("a 5xx with the server's own sentence shows that sentence: the case is not read again and nothing is called not known", async () => {
    api.post.mockRejectedValueOnce(refused(503, REFRESH_FAILED));
    const draft = caseRow();
    caseAnswer = () => Promise.resolve({ data: draft });   // the case as it is, were it asked for: it is not
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe(REFRESH_FAILED);
    expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(false);
    expect(screen.getByTestId("dispute-submit-dsp-1")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a refusal with no sentence of the server's (a gateway's 429 page) is still called a refusal, and the case is not read again", async () => {
    api.post.mockRejectedValueOnce(GATEWAY_429());
    const draft = caseRow();
    caseAnswer = () => Promise.resolve({ data: draft });   // the case as it is, were it asked for: it is not
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice.textContent).toBe("This step was refused. Nothing was changed.");
    expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(false);
    expect(screen.getByTestId("dispute-submit-dsp-1")).toBeEnabled();
  });

  test("when the server says the reader is no longer a party (404), the case leaves the list and nothing is said", async () => {
    api.post.mockRejectedValueOnce(ERRORS[0][1]());
    await openCase(caseRow());
    listAnswer = () => Promise.resolve({ data: { items: [], kinds: KINDS } });   // nor does the list hold it now: it is read again after the 404 (useDisputes.refresh)
    send();
    await waitFor(() => expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull());
    await flush();
    expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull();
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  });

  test("a notice that the case could not be read again says it was, once the list is read afresh", async () => {
    api.post.mockRejectedValueOnce(ERRORS[0][1]());
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(caseRow());
    send();
    expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(NOT_READ);
    // The step had been recorded, so the case holds its line and an intake on that line is refused; that 409 reads the list.
    listAnswer = () => Promise.resolve({ data: { items: [SENT], kinds: KINDS } });
    api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
    fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
    fireEvent.click(screen.getByTestId("dispute-intake-line-0-pinv-1"));
    fireEvent.change(screen.getByTestId("dispute-intake-summary-pinv-1"), { target: { value: "Wrong charge" } });
    fireEvent.click(screen.getByTestId("dispute-intake-send-pinv-1"));
    await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(SENT, "payer")));
    expect(screen.getByTestId("dispute-notice-dsp-1").textContent).toBe(`${ERRORED} ${READ_CHECK}`);
  });
});

describe("an intake answered by a server error", () => {
  const id = (name) => screen.getByTestId(`dispute-intake-${name}-pinv-1`);
  const NOT_KNOWN = "An error came back, so it is not known whether the case was saved.";
  async function fillComplaint() {
    serve([]);
    render(<OwnerProviderInvoicesCard />);
    fireEvent.click(await screen.findByTestId("owner-provider-invoice-raise-pinv-1"));
    fireEvent.click(id("kind-service_complaint"));
    fireEvent.change(id("summary"), { target: { value: "The farrier left early" } });
  }
  const COMPLAINT = caseRow({ id: "dsp-new", kind: "service_complaint", status: "submitted", version: 1, lines: [], disputed_amount: 0,
    summary: "The farrier left early", created_at: "2026-12-06T10:00:00Z",
    // sent in one go, with no lines to hold: the intake and the one event a send then adds
    events: [event("intake", "2026-12-06T10:00:00Z", { kind: "service_complaint" }), event("classify", "2026-12-06T10:00:00Z", { kind: "service_complaint" })] });

  test.each(ERRORS)("%s: the list is read again, and the form does not say nothing was sent", async (_, error) => {
    let reread;
    api.post.mockRejectedValueOnce(error());
    await fillComplaint();
    listAnswer = () => new Promise((resolve) => { reread = resolve; });
    fireEvent.click(id("send"));
    expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("An error came back. Reading your disputes again...");
    expect(id("send")).toBeDisabled();
    expect(id("draft")).toBeDisabled();
    // The case had been saved: the list read again brings it.
    await act(async () => { reread({ data: { items: [COMPLAINT], kinds: KINDS } }); });
    expect(id("notice").textContent).toBe(`${NOT_KNOWN} Your disputes were read again: if it was saved, it is listed under Disputes below. Sending or saving this form again unchanged never makes a second case.`);
    expect(screen.getByTestId("payer-dispute-dsp-new")).toBeInTheDocument();
    expect(listReads()).toBe(2);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a 5xx with the server's own sentence shows that sentence, and the list is not read again", async () => {
    api.post.mockRejectedValueOnce(refused(503, REFRESH_FAILED));
    await fillComplaint();
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(REFRESH_FAILED));
    expect(listReads()).toBe(1);
    expect(id("send")).toBeEnabled();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("a refusal with no sentence of the server's (a gateway's 429 page) is still called a refusal, and the list is not read again", async () => {
    api.post.mockRejectedValueOnce(GATEWAY_429());
    await fillComplaint();
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe("The case could not be saved. Nothing was sent."));
    expect(listReads()).toBe(1);
    expect(id("send")).toBeEnabled();
  });

  test("when the list cannot be read again either, it says so and claims no read", async () => {
    api.post.mockRejectedValueOnce(ERRORS[1][1]());
    await fillComplaint();
    listAnswer = () => Promise.reject(ERRORS[1][1]());
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(`${NOT_KNOWN.slice(0, -1)}, and your disputes could not be read again to check. Sending or saving this form again unchanged never makes a second case.`));
    expect(id("send")).toBeEnabled();
  });

  test("once the list has been read again, sending the same form is the same attempt: it carries the first send's operation_id", async () => {
    api.post.mockRejectedValueOnce(ERRORS[0][1]()).mockResolvedValueOnce({ data: COMPLAINT });
    await fillComplaint();
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice")).toHaveTextContent("Your disputes were read again"));
    fireEvent.click(id("send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    const [first, second] = api.post.mock.calls.map((call) => call[1]);
    expect(typeof first.operation_id).toBe("string");
    expect(second.operation_id).toBe(first.operation_id);
    expect(await screen.findByTestId("owner-provider-invoice-dispute-done-pinv-1")).toBeInTheDocument();
  });

  // The same attempt sent again after its answer was lost or errored can be refused with no sentence of the app's (a
  // gateway's 429 page). That try saved nothing, but the earlier one may have saved the case (the server answers a
  // resend of a saved case with that case: core open_case, _replay). So the form says it is not known whether the case
  // was saved and reads the list again, as after the lost answer, and never says nothing was sent.
  const REFUSED_AFTER = "It was refused with no reason given, and an earlier try of this form ended without an answer or with an error";
  const UNANSWERED_FIRST = [["no answer at all", () => new Error("Network Error")], ...ERRORS];
  async function sendTwice(firstError) {
    api.post.mockRejectedValueOnce(firstError).mockRejectedValueOnce(GATEWAY_429());
    await fillComplaint();
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice")).toHaveTextContent("Your disputes were read again"));
  }

  test.each(UNANSWERED_FIRST)("sent again after %s and refused with no sentence: not known whether it was saved, and the list is read again", async (_, error) => {
    let reread;
    await sendTwice(error());
    listAnswer = () => new Promise((resolve) => { reread = resolve; });
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(`${REFUSED_AFTER}. Reading your disputes again...`));
    expect(id("send")).toBeDisabled();
    expect(id("draft")).toBeDisabled();
    // The first try had saved the case: the list read again brings it.
    await act(async () => { reread({ data: { items: [COMPLAINT], kinds: KINDS } }); });
    expect(id("notice").textContent).toBe(`${REFUSED_AFTER}, so it is not known whether the case was saved. Your disputes were read again: if it was saved, it is listed under Disputes below. Sending or saving this form again unchanged never makes a second case.`);
    expect(screen.getByTestId("payer-dispute-dsp-new")).toBeInTheDocument();
    expect(listReads()).toBe(3);
    const [first, second] = api.post.mock.calls.map((call) => call[1]);
    expect(second.operation_id).toBe(first.operation_id);
    expect(id("send")).toBeEnabled();
  });

  test("sent again after a lost answer, refused with no sentence, and the list cannot be read again: it says so and claims no read", async () => {
    await sendTwice(new Error("Network Error"));
    listAnswer = () => Promise.reject(ERRORS[1][1]());
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(`${REFUSED_AFTER}, so it is not known whether the case was saved, and your disputes could not be read again to check. Sending or saving this form again unchanged never makes a second case.`));
    expect(id("send")).toBeEnabled();
  });

  test("a lost draft, then Send refused with no sentence twice: each time it is not known whether the case was saved", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error")).mockRejectedValueOnce(GATEWAY_429()).mockRejectedValueOnce(GATEWAY_429());
    await fillComplaint();
    fireEvent.click(id("draft"));
    await waitFor(() => expect(id("notice")).toHaveTextContent("Your disputes were read again"));
    const said = `${REFUSED_AFTER}, so it is not known whether the case was saved. Your disputes were read again: if it was saved, it is listed under Disputes below. Sending or saving this form again unchanged never makes a second case.`;
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe(said));
    fireEvent.click(id("send"));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(listReads()).toBe(4));
    expect(id("notice").textContent).toBe(said);
    const keys = api.post.mock.calls.map((call) => call[1].operation_id);
    expect(new Set(keys).size).toBe(1);
    expect(api.post.mock.calls.map((call) => call[1].draft)).toEqual([true, false, false]);
  });

  test("a form changed after a lost answer is a new attempt: refused with no sentence, it says nothing was sent", async () => {
    await sendTwice(new Error("Network Error"));
    fireEvent.change(id("summary"), { target: { value: "The farrier left early, twice" } });
    fireEvent.click(id("send"));
    await waitFor(() => expect(id("notice").textContent).toBe("The case could not be saved. Nothing was sent."));
    expect(listReads()).toBe(2);
    const [first, second] = api.post.mock.calls.map((call) => call[1]);
    expect(second.operation_id).not.toBe(first.operation_id);
  });
});
