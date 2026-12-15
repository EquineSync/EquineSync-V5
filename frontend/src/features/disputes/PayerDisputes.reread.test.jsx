// FF-27-R008: after a 409 or a lost answer the case is read again, and that read's own answer decides what is said.
// Only a read that put the case in place is called "read again"; a read that failed, or answered something that is
// not a case, says the case could not be read again and to reload before trying again. A case the server says the
// reader is no longer a party to leaves the list, and nothing is said under a row that is gone.
// The Withdraw question names the invoice hold only on a case that has an invoice (core/dispute_cases.withdraw).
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
// The context is mocked, as in PayerDisputes.test.jsx: mockCurrent = false makes a late answer find the
// sign-in changed while the card is still on screen. In the app the card is emptied in that same commit; the test
// that uses it pins that a late answer changes nothing it finds: no notice, the open form, the step in flight.
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;   // stable across renders, as the real hook's is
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
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "draft", version: 1, invoice_id: "pinv-1",
  opened_by: "payer-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: false,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [{ step: "intake", at: "2026-12-01T10:00:00Z" }],
  created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
// routes/dispute_cases.py through core/dispute_cases._act: the version fence's 409.
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const MOVED = refused(409, "The case changed. Reload it and try again.");
// A read that does not bring the case, in the shapes it really fails in.
const FAILED_READS = [
  ["the connection is lost", () => Promise.reject(new Error("Network Error"))],
  ["the server fails (500)", () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } })],
  ["a gateway answers (502)", () => Promise.reject({ response: { status: 502, data: "<html><body>Bad Gateway</body></html>" } })],
  ["the answer is not a case", () => Promise.resolve({ data: "<!doctype html><title>Sign in</title>" })],
];
const NOT_READ = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";

let caseAnswer;
let listAnswer;
async function openCase(row) {
  listAnswer = () => Promise.resolve({ data: { items: [row], kinds: KINDS } });
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: [INV] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return listAnswer();
    if (url.startsWith("/disputes/")) return caseAnswer(url);
    return Promise.resolve({ data: [] });
  });
  render(<OwnerProviderInvoicesCard />);
  fireEvent.click(await screen.findByTestId(`payer-dispute-toggle-${row.id}`));
}
const send = () => fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); mockCurrent = true; });

describe("after a 409", () => {
  test.each(FAILED_READS)("when the re-read fails because %s, it says the case could not be read again", async (_, answer) => {
    api.post.mockRejectedValueOnce(MOVED);
    caseAnswer = answer;
    const draft = caseRow();
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice).toHaveTextContent(`The case changed. Reload it and try again. ${NOT_READ}`);
    expect(notice).not.toHaveTextContent("was read again");
    expect(api.get).toHaveBeenCalledWith("/disputes/dsp-1", mockConfig);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(draft, "payer"));   // still as it was shown
  });

  test("when the re-read brings the case, it says so and shows where the case stands", async () => {
    api.post.mockRejectedValueOnce(MOVED);
    const sent = caseRow({ status: "submitted", version: 2, protective_hold: true });
    caseAnswer = () => Promise.resolve({ data: sent });
    await openCase(caseRow());
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice).toHaveTextContent(/^The case changed\. Reload it and try again\. The case was read again; this is where it stands now\.$/);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(sent, "payer"));
  });

  test("when the server says the reader is no longer a party (404), the case leaves the list and nothing is said", async () => {
    api.post.mockRejectedValueOnce(MOVED);
    caseAnswer = () => Promise.reject(refused(404, "Case not found"));
    await openCase(caseRow());
    listAnswer = () => Promise.resolve({ data: { items: [], kinds: KINDS } });   // nor does the list hold it now: it is read again after the 404 (useDisputes.refresh)
    send();
    await waitFor(() => expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull());
    await flush();
    expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull();
    expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
    expect(document.body).not.toHaveTextContent("read again");
  });
});

test("a case that left the list after a 409 says nothing if a later list brings it back", async () => {
  api.post.mockRejectedValueOnce(MOVED);
  caseAnswer = () => Promise.reject(refused(404, "Case not found"));
  const draft = caseRow();
  await openCase(draft);
  listAnswer = () => Promise.resolve({ data: { items: [], kinds: KINDS } });   // nor does the list hold it now: it is read again after the 404 (useDisputes.refresh)
  send();
  await waitFor(() => expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull());
  await flush();
  expect(screen.queryByTestId("payer-dispute-dsp-1")).toBeNull();
  // The reader is a party to it again (who pays was changed back), and the list is read afresh after a refused intake.
  // The intake is refused because the case that comes back holds the line asked for: it had been sent from another
  // screen at the same moment (this screen's Send lost to it, which is why it was told the case changed), and only a sent case holds its lines
  // (core.dispute_cases._refuse_held_lines reads disputed_amounts, the lines of cases with protective_hold).
  const sent = caseRow({ status: "submitted", version: 2, protective_hold: true });
  listAnswer = () => Promise.resolve({ data: { items: [sent], kinds: KINDS } });
  api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(screen.getByTestId("dispute-intake-line-0-pinv-1"));
  fireEvent.change(screen.getByTestId("dispute-intake-summary-pinv-1"), { target: { value: "Wrong charge" } });
  fireEvent.click(screen.getByTestId("dispute-intake-send-pinv-1"));
  expect(await screen.findByTestId("dispute-case-dsp-1")).toBeInTheDocument();   // it was open when it left, so it comes back open
  await flush();
  expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(sent, "payer"));
  expect(screen.queryByTestId("dispute-submit-dsp-1")).toBeNull();   // it is sent already
  expect(screen.getByTestId("dispute-evidence-open-dsp-1")).toBeEnabled();   // and its steps are offered again
});

describe("after an answer that never arrived", () => {
  test.each(FAILED_READS)("when the re-read fails because %s, it says the case could not be read again", async (_, answer) => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    caseAnswer = answer;
    const draft = caseRow();
    await openCase(draft);
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice).toHaveTextContent(`The answer did not arrive, so it is not known whether this step was recorded. ${NOT_READ}`);
    expect(notice).not.toHaveTextContent("was read again");
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(draft, "payer"));
  });

  test("when the re-read brings the case, it says so and asks the reader to check it", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    const sent = caseRow({ status: "submitted", version: 2, protective_hold: true });
    caseAnswer = () => Promise.resolve({ data: sent });
    await openCase(caseRow());
    send();
    const notice = await screen.findByTestId("dispute-notice-dsp-1");
    expect(notice).toHaveTextContent(/^The answer did not arrive, so it is not known whether this step was recorded\. The case was read again; check it before trying again\.$/);
    expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(sent, "payer"));
  });
});

test("a re-read answered after the sign-in or barn changed says nothing and changes nothing", async () => {
  api.post.mockRejectedValueOnce(MOVED);
  let answer;
  caseAnswer = () => new Promise((resolve) => { answer = resolve; });
  const open = caseRow({ status: "submitted", version: 2, protective_hold: true });
  await openCase(open);
  fireEvent.click(screen.getByTestId("dispute-evidence-open-dsp-1"));
  fireEvent.change(screen.getByTestId("dispute-evidence-dsp-1-note"), { target: { value: "The clinic's own record" } });
  fireEvent.click(screen.getByTestId("dispute-evidence-dsp-1-send"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/disputes/dsp-1", mockConfig));
  mockCurrent = false;
  await act(async () => { answer({ data: caseRow({ status: "withdrawn", version: 3, closed_at: "2026-12-05T10:00:00Z" }) }); });
  await flush();
  expect(screen.queryByTestId("dispute-notice-dsp-1")).toBeNull();
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(open, "payer"));       // the case is not replaced
  expect(screen.getByTestId("dispute-evidence-dsp-1-note")).toHaveValue("The clinic's own record");   // the form is not closed
  expect(screen.getByTestId("dispute-evidence-dsp-1-send")).toHaveTextContent("Sending...");          // the step is not settled
});

// The list is read afresh when an intake is refused with 409 (DisputeIntakeForm): every case is then as the server has it.
// That 409 means a sent case holds a line the intake asked for, so the line ticked is the one the fresh list's case covers.
describe("a notice that the case could not be read again, once the list is read afresh", () => {
  const refreshList = async (fresh) => {
    listAnswer = () => Promise.resolve({ data: { items: [fresh], kinds: KINDS } });
    api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
    fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
    fireEvent.click(screen.getByTestId("dispute-intake-line-0-pinv-1"));
    fireEvent.change(screen.getByTestId("dispute-intake-summary-pinv-1"), { target: { value: "Wrong charge" } });
    fireEvent.click(screen.getByTestId("dispute-intake-send-pinv-1"));
    await screen.findByTestId("dispute-intake-notice-pinv-1");
  };

  test.each([
    ["a 409", MOVED, /^The case changed\. Reload it and try again\. The case was read again; this is where it stands now\.$/],
    ["an answer that never arrived", new Error("Network Error"),
      /^The answer did not arrive, so it is not known whether this step was recorded\. The case was read again; check it before trying again\.$/],
  ])("after %s, says the case was read again and no longer that it may be out of date", async (_, failure, words) => {
    api.post.mockRejectedValueOnce(failure);
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(caseRow());
    send();
    expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(NOT_READ);
    const sent = caseRow({ status: "submitted", version: 2, protective_hold: true });
    await refreshList(sent);
    await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(sent, "payer")));
    expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(words);
    expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveClass("text-equine-clay");   // still a step that did not go through
  });

  test("a list that could not be read afresh leaves the notice as it was", async () => {
    api.post.mockRejectedValueOnce(MOVED);
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase(caseRow());
    send();
    expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(NOT_READ);
    listAnswer = () => Promise.reject(new Error("Network Error"));
    // The case changed because it was sent from another screen, so it now holds its line: an intake on that line is refused.
    api.post.mockRejectedValueOnce(refused(409, "An open dispute already covers one of these invoice lines."));
    fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
    fireEvent.click(screen.getByTestId("dispute-intake-line-0-pinv-1"));
    fireEvent.change(screen.getByTestId("dispute-intake-summary-pinv-1"), { target: { value: "Wrong charge" } });
    fireEvent.click(screen.getByTestId("dispute-intake-send-pinv-1"));
    expect(await screen.findByTestId("payer-disputes-failed")).toBeInTheDocument();
    expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(`The case changed. Reload it and try again. ${NOT_READ}`);
  });
});

describe("the Withdraw question", () => {
  const ask = () => { fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1")); return screen.getByTestId("dispute-withdraw-dsp-1-ask").firstChild; };

  test.each([
    ["a draft", { status: "draft", protective_hold: false }],
    ["an open case", { status: "submitted", version: 2, protective_hold: true }],
  ])("on an invoice case (%s) names the hold on the invoice", async (_, over) => {
    await openCase(caseRow(over));
    expect(ask()).toHaveTextContent(/^Withdraw this case\? It closes the case and releases any hold on the invoice\.$/);
  });

  test("on a visit complaint, which has no invoice, names no hold and no invoice", async () => {
    await openCase(caseRow({ kind: "service_complaint", source: "provider_visit", status: "submitted", version: 2, invoice_id: null,
      visit_id: "pvisit_1", lines: [], disputed_amount: 0, links: [{ type: "provider_visit", id: "pvisit_1", verified: true }] }));
    const question = ask();
    expect(question).toHaveTextContent(/^Withdraw this case\? It closes the case\.$/);
    expect(question).not.toHaveTextContent(/hold|invoice/);
  });
});
