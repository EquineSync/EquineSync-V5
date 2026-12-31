// FF-46-R008: Service & Payment on a provider visit, on the owner side's Provider Visits panel. Every answer is as the
// real routes gave it (backend/tests/test_service_closure_screen_contract.py), and so is the question's body.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";
import OwnerProviderVisitsPanel from "../../components/OwnerProviderVisitsPanel";
import fixture from "../../pages/__fixtures__/service_closure_routes.json";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false, user: { id: "sc-owner" } };
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => mockContext,
}));

const R = fixture.responses;
const SENT = fixture.sent;
const VISIT = "pvisit_sc1";
const T = `owner-visit-closure-${VISIT}`;
const refused = (status, detail) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail } } });
const deferred = () => { let resolve; let reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

let closure;   // what the closure route answers, called once per read
function show({ horse = "sc-h1", visits = R.owner_visits, uid = "sc-owner" } = {}) {
  mockContext.user = { id: uid };
  api.get.mockImplementation((url) => {
    if (url === `/horses/${horse}/provider-visits`) return Promise.resolve({ data: visits });
    if (url === `/horses/${horse}/provider-visits/${VISIT}/closure`) return closure();
    if (url === "/disputes") return Promise.resolve({ data: R.owner_disputes });
    return Promise.reject(refused(404, "Not found"));
  });
  render(<MemoryRouter><OwnerProviderVisitsPanel horseId={horse} /></MemoryRouter>);
}
const row = () => screen.getByTestId(`owner-visit-${VISIT}`);
const toggle = () => screen.findByTestId(`owner-visit-closure-toggle-${VISIT}`);
async function open(options) {
  show(options);
  fireEvent.click(await toggle());
  return screen.findByTestId(`${T}-service`);
}
const closureReads = () => api.get.mock.calls.filter(([url]) => url.endsWith("/closure")).length;
// The row's complaint controls, whatever they are called: R010's button, or its form once that is open.
const complaintControls = () => within(row()).queryAllByRole("button", { name: /^raise (a|another) (complaint|concern)$/i }).length   // any wording counts
  + within(row()).queryAllByTestId(`dispute-intake-form-${VISIT}`).length;

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); closure = () => Promise.resolve({ data: R.closure_open }); });

describe("reaching it", () => {
  test("while the closure route answers 404 (switched off, or not this reader's horse) no row offers it", async () => {
    closure = () => Promise.reject(refused(404, "Not found"));
    show();
    await screen.findByTestId(`owner-visit-${VISIT}`);
    await flush();
    expect(screen.queryByTestId(`owner-visit-closure-toggle-${VISIT}`)).toBeNull();
    expect(screen.queryByText("Service & Payment")).toBeNull();
    expect(closureReads()).toBe(1);   // one question, of the first visit, for the whole panel
  });

  test("once the first visit's view answers, each row opens its own, read when it is opened", async () => {
    show();
    const button = await toggle();
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(closureReads()).toBe(1);
    fireEvent.click(button);
    expect(await screen.findByTestId(`${T}-service`)).toBeTruthy();
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(closureReads()).toBe(2);
    fireEvent.click(button);
    expect(screen.queryByTestId(T)).toBeNull();
  });
});

describe("service and payment, side by side", () => {
  test.each([
    ["closure_open", "Unpaid.", "$120.00 · Unpaid · Due Oct 1, 2026", true],
    ["closure_processing", "A bank payment is on its way.", "$120.00 · Payment on its way", false],
    ["closure_settled", "Paid.", "$120.00 · Paid", false],
    ["closure_not_invoiced", "No invoice names this visit.", null, false],
  ])("%s: the payment says what the invoices say, and the service stays closed", async (name, words, line, bills) => {
    closure = () => Promise.resolve({ data: R[name] });
    expect((await open()).textContent).toBe("Closed. The provider recorded the work as done.");
    expect(screen.getByTestId(`${T}-money`).textContent).toBe(words);
    if (line) expect(screen.getByTestId(`${T}-invoice-pinv_sc1`).textContent).toBe(line);
    else expect(screen.queryByTestId(`${T}-invoices`)).toBeNull();
    expect(Boolean(screen.queryByTestId(`${T}-bills`))).toBe(bills);
    if (bills) expect(screen.getByTestId(`${T}-bills`)).toHaveAttribute("href", "/my-bills");
  });

  test.each([
    [401, `${T}-read-signed-out`], [404, `${T}-read-refused`], [403, `${T}-read-refused`], [500, `${T}-read-failed`],
  ])("a read answered %s says so, and shows nothing it read before", async (status, testid) => {
    show();
    const button = await toggle();
    closure = () => Promise.reject(refused(status, "no"));
    fireEvent.click(button);
    expect(await screen.findByTestId(testid)).toBeTruthy();
    expect(screen.queryByTestId(`${T}-service`)).toBeNull();
    expect(screen.queryByTestId(`${T}-ask`)).toBeNull();
  });

  test("a failed read offers Try again, which reads it again", async () => {
    show();
    const button = await toggle();
    closure = () => Promise.reject(new Error("Network Error"));
    fireEvent.click(button);
    const failed = await screen.findByTestId(`${T}-read-failed`);
    closure = () => Promise.resolve({ data: R.closure_settled });
    fireEvent.click(within(failed).getByText("Try again"));
    expect((await screen.findByTestId(`${T}-money`)).textContent).toBe("Paid.");
  });
});

describe("the one complaint control", () => {
  test("one per visit row, never two, with the view open and closed, called Raise a Concern in both", async () => {
    show();
    const button = await toggle();
    await screen.findByRole("button", { name: "Raise a Concern" });
    expect(complaintControls()).toBe(1);
    fireEvent.click(button);
    await screen.findByTestId(`${T}-service`);
    expect(within(row()).getByRole("button", { name: "Raise a Concern" })).toBeTruthy();
    expect(complaintControls()).toBe(1);
    fireEvent.click(button);
    expect(within(row()).getByRole("button", { name: "Raise a Concern" })).toBeTruthy();
    expect(complaintControls()).toBe(1);
  });

  test("Raise a Concern opens R010's complaint form, and a complaint being written stays when the view opens or closes", async () => {
    await open();
    fireEvent.click(within(row()).getByRole("button", { name: "Raise a Concern" }));
    const summary = await screen.findByTestId(`dispute-intake-summary-${VISIT}`);
    fireEvent.change(summary, { target: { value: "The record says two vaccines; only one was given." } });
    expect(complaintControls()).toBe(1);
    fireEvent.click(screen.getByTestId(`owner-visit-closure-toggle-${VISIT}`));
    expect(screen.getByTestId(`dispute-intake-summary-${VISIT}`).value).toBe("The record says two vaccines; only one was given.");
    expect(complaintControls()).toBe(1);
    expect(api.post).not.toHaveBeenCalled();   // nothing goes to the server's /concern route: R010's form sends it
  });

  test("a guardian of a minor owner can ask a question, and is offered no concern", async () => {
    closure = () => Promise.resolve({ data: R.closure_guardian });
    const service = await open({ horse: "sc-h2", visits: R.guardian_visits, uid: "sc-guard" });
    expect(service.textContent).not.toMatch(/^Closed/);
    expect(screen.getByTestId(`${T}-ask`).textContent).toBe("Ask a Question");
    expect(complaintControls()).toBe(0);
    expect(within(row()).queryByText(/concern|complaint/i)).toBeNull();
    expect(api.get.mock.calls.some(([url]) => url === "/disputes")).toBe(false);   // no visit of theirs can take one
  });
});

describe("Ask a Question", () => {
  const ask = async () => {
    await open();
    fireEvent.click(screen.getByTestId(`${T}-ask`));
    return screen.getByTestId(`${T}-question-text`);
  };
  const URL = `/horses/sc-h1/provider-visits/${VISIT}/question`;

  test("it sends the body the route took, trimmed, once however often it is pressed, and says where the reply comes", async () => {
    const answer = deferred();
    api.post.mockReturnValue(answer.promise);
    fireEvent.change(await ask(), { target: { value: `  ${SENT.question.text}  ` } });
    fireEvent.click(screen.getByTestId(`${T}-question-send`));
    fireEvent.click(screen.getByTestId(`${T}-question-send`));
    fireEvent.submit(screen.getByTestId(`${T}-question`));
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post.mock.calls[0][0]).toBe(URL);
    expect(api.post.mock.calls[0][1]).toEqual(SENT.question);
    await act(async () => { answer.resolve({ data: R.question }); });
    expect(screen.getByTestId(`${T}-question-sent`).textContent).toBe("Sent to the provider. Their reply comes to your Inbox.");
    expect(screen.queryByTestId(`${T}-question`)).toBeNull();
  });

  test("an empty question is not sent; a refusal says the server's words and keeps what was written", async () => {
    const text = await ask();
    fireEvent.change(text, { target: { value: "   " } });
    fireEvent.click(screen.getByTestId(`${T}-question-send`));
    expect(screen.getByTestId(`${T}-question-problem`).textContent).toBe(R.question_empty.detail);
    expect(api.post).not.toHaveBeenCalled();
    api.post.mockRejectedValueOnce(refused(404, "Visit not found"));
    fireEvent.change(text, { target: { value: "When is the next visit?" } });
    fireEvent.click(screen.getByTestId(`${T}-question-send`));
    expect((await screen.findByTestId(`${T}-question-problem`)).textContent).toBe("Visit not found");
    expect(screen.getByTestId(`${T}-question-text`).value).toBe("When is the next visit?");
  });

  test("an answer that never came back is never sent again: the owner is told to check their Inbox first", async () => {
    api.post.mockRejectedValueOnce(new Error("Network Error"));
    fireEvent.change(await ask(), { target: { value: "Was the booster included?" } });
    fireEvent.click(screen.getByTestId(`${T}-question-send`));
    expect((await screen.findByTestId(`${T}-question-problem`)).textContent)
      .toBe("We couldn't confirm your question was sent. Check your Inbox before sending it again.");
    await flush();
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId(`${T}-question-text`).value).toBe("Was the booster included?");
    expect(screen.queryByTestId(`${T}-question-sent`)).toBeNull();
  });

  test("Cancel closes the question without sending it", async () => {
    fireEvent.change(await ask(), { target: { value: "Never mind" } });
    fireEvent.click(within(screen.getByTestId(`${T}-question`)).getByText("Cancel"));
    await waitFor(() => expect(screen.queryByTestId(`${T}-question`)).toBeNull());
    expect(api.post).not.toHaveBeenCalled();
  });
});
