// FF-46-R010: complaints about a provider's visit, on the owner's Provider visits panel. `can_complain` is as
// core/dispute_cases.offer_visit_complaints sets it (backend/tests/test_provider_visits_owner_side.py), and the cases
// are as core/dispute_cases.open_case stores a complaint about a visit.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../../lib/api";
import OwnerProviderVisitsPanel from "../../components/OwnerProviderVisitsPanel";

jest.mock("../../lib/api", () => {
  const actual = jest.requireActual("../../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
const mockConfig = { _expectedUser: "owner-1", _expectedBarn: "barn-1" };
const mockCapture = () => () => true;   // stable across renders, as the real hook's is
const mockUser = { id: "owner-1" };
const mockContext = { capture: mockCapture, requestConfig: mockConfig, locked: false, user: mockUser };
jest.mock("../../hooks/useOperationalRecovery", () => ({
  ...jest.requireActual("../../hooks/useOperationalRecovery"),
  useOperationalContext: () => mockContext,
}));

const KINDS = ["invoice_dispute", "payment_dispute", "chargeback", "service_complaint", "contractual_dispute"];
const visit = (over = {}) => ({
  id: "pv-1", horse_id: "h1", barn_id: "barn-1", provider_user_id: "prov-1", provider_name: "Dr. Vet", category: "vet",
  service: "Re-shoe", timing: { mode: "day", day: "2026-12-01" }, created_at: "2026-11-20T10:00:00Z", state: "completed",
  result: null, result_history: [], request_id: null, can_complain: true, ...over,
});
const complaint = (over = {}) => ({
  id: "dsp-1", kind: "service_complaint", source: "provider_visit", status: "submitted", version: 1, invoice_id: null,
  visit_id: "pv-1", horse_id: "h1", opened_by: "owner-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet",
  summary: "The shoe came loose", lines: [], disputed_amount: 0, protective_hold: false,
  links: [{ type: "provider_visit", id: "pv-1", verified: true, asserted_by: null }], evidence: [], responses: [],
  information_requests: [], outcome: null, outcome_history: [], treatment: null, remedies: [],
  events: [{ step: "intake", at: "2026-12-02T10:00:00Z" }], created_at: "2026-12-02T10:00:00Z", closed_at: null, ...over,
});

let disputesAnswer;
const listed = (items, kinds = KINDS) => () => Promise.resolve({ data: { items, kinds } });
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const deferred = () => { let resolve; let reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
const readsOfDisputes = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
async function show(visits = [visit()]) {
  api.get.mockImplementation((url) => {
    if (url === "/horses/h1/provider-visits") return Promise.resolve({ data: { items: visits } });
    if (url === "/disputes") return disputesAnswer();
    return Promise.reject(refused(404, "Not found"));
  });
  render(<MemoryRouter><OwnerProviderVisitsPanel horseId="h1" /></MemoryRouter>);
  await screen.findByTestId("owner-provider-visits");
  await flush();
}
const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed
const raise = (visitId = "pv-1") => screen.getByTestId(`owner-visit-complain-${visitId}`);
const field = (name, visitId = "pv-1") => screen.getByTestId(`dispute-intake-${name}-${visitId}`);
const write = (text) => fireEvent.change(field("summary"), { target: { value: text } });

beforeEach(() => { jest.clearAllMocks(); api.post.mockReset(); disputesAnswer = listed([]); });

// ---- switched off, or not this reader's to raise: nothing is read, shown or sent ----

test.each([
  ["disputes are off, so no visit says anything about complaints", undefined],
  ["no visit is one this reader can complain about", false],
])("%s: nothing about them is read or shown", async (_, can_complain) => {
  await show([visit({ can_complain }), visit({ id: "pv-2", can_complain })]);
  expect(screen.getByTestId("owner-visit-pv-2")).toBeInTheDocument();
  expect(readsOfDisputes()).toBe(0);
  expect(screen.queryByText(/complaint/i)).toBeNull();
});

test.each([["404, switched off since the visits were read", 404], ["403", 403]])("the complaints are refused with a %s: nothing about them is shown", async (_, status) => {
  disputesAnswer = () => Promise.reject(refused(status, "Not found"));
  await show();
  expect(readsOfDisputes()).toBe(1);
  expect(screen.queryByText(/complaint/i)).toBeNull();
});

test("only the visits the server marks can be complained about", async () => {
  await show([visit(), visit({ id: "pv-own", provider_user_id: "owner-1", can_complain: false })]);
  expect(raise()).toHaveTextContent("Raise a complaint");
  expect(within(screen.getByTestId("owner-visit-pv-own")).queryByText(/complaint/i)).toBeNull();
});

test("a server that does not take service complaints is offered none", async () => {
  disputesAnswer = listed([], ["invoice_dispute"]);
  await show();
  expect(screen.queryByText(/complaint/i)).toBeNull();
});

test("complaints that could not be read: said once, and read again on Try again", async () => {
  disputesAnswer = () => Promise.reject(refused(500, "boom"));
  await show([visit(), visit({ id: "pv-2" })]);
  const failed = screen.getByTestId("owner-visits-complaints-failed");
  expect(failed).toHaveTextContent("Your complaints about these visits could not be loaded. Try again");
  expect(screen.queryByTestId("owner-visit-complain-pv-1")).toBeNull();
  disputesAnswer = listed([complaint()]);
  fireEvent.click(within(failed).getByText("Try again"));
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-visits-complaints-failed")).toBeNull();
});

test("Try again on complaints that could not be read: once they are, focus is on the panel's title", async () => {
  disputesAnswer = () => Promise.reject(refused(500, "boom"));
  await show();
  disputesAnswer = listed([complaint()]);
  press(within(screen.getByTestId("owner-visits-complaints-failed")).getByText("Try again"));
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("owner-visits-complaints-failed")).toBeNull();
  expect(screen.getByText("Provider Visits")).toHaveFocus();
});

// ---- raising one ----

test("the form asks only what went wrong, and sends a service complaint about this horse's part of the visit", async () => {
  await show([visit(), visit({ id: "pv-2" })]);
  press(raise());
  expect(field("summary")).toHaveFocus();
  expect(field("form")).toHaveTextContent("EquineSync records the complaint and each step; it does not decide it. The provider answers and may offer remedies");
  expect(field("form")).toHaveTextContent("No one is notified");
  expect(field("form")).toHaveTextContent("Describe what went wrong");
  expect(field("form")).toHaveTextContent("The visit is linked for you.");
  expect(field("form")).not.toHaveTextContent(/invoice|dispute\b|lines/i);
  expect(screen.queryByRole("radio")).toBeNull();
  expect(field("send")).toBeDisabled();
  write("  The shoe came loose  ");
  api.post.mockResolvedValueOnce({ data: complaint() });
  press(field("send"));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/disputes", {
    kind: "service_complaint", visit_id: "pv-1", horse_id: "h1", summary: "The shoe came loose", lines: [], links: [],
    draft: false, operation_id: expect.stringMatching(/^dsp-op-/),
  }, mockConfig);
  const said = await screen.findByTestId("owner-visit-complaint-done-pv-1");
  expect(said).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
  expect(said).toHaveFocus();
  expect(screen.queryByTestId("dispute-intake-form-pv-1")).toBeNull();
  // and it is on this visit, where it is followed from now on
  expect(within(screen.getByTestId("owner-visit-pv-1")).getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Sent to the provider");
  expect(within(screen.getByTestId("owner-visit-pv-2")).queryByTestId("payer-dispute-dsp-1")).toBeNull();
  expect(raise()).toHaveTextContent("Raise another complaint");
  expect(raise("pv-2")).toHaveTextContent("Raise a complaint");
});

test("with a complaint already on the visit, focus still goes into the form, and back to its button on Cancel", async () => {
  disputesAnswer = listed([complaint()]);
  await show();
  press(raise());
  expect(field("summary")).toHaveFocus();
  press(within(field("form")).getByText("Cancel"));
  expect(raise()).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
});

test("a draft is said to be the reader's alone, and is sent from the visit", async () => {
  await show();
  press(raise());
  expect(field("form")).toHaveTextContent("Only you see a draft, until you send it.");
  write("The shoe came loose");
  api.post.mockResolvedValueOnce({ data: complaint({ status: "draft" }) });
  press(field("draft"));
  expect(api.post).toHaveBeenCalledWith("/disputes", expect.objectContaining({ draft: true, visit_id: "pv-1" }), mockConfig);
  expect(await screen.findByTestId("owner-visit-complaint-done-pv-1")).toHaveTextContent("Saved as a draft. Only you see it; open it above to send it.");
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));
  api.post.mockResolvedValueOnce({ data: complaint({ version: 2 }) });
  fireEvent.click(screen.getByTestId("dispute-submit-dsp-1"));
  await waitFor(() => expect(api.post).toHaveBeenLastCalledWith("/disputes/dsp-1/submit", undefined, mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Sent. The provider sees it when they open their disputes.");
  // it is no longer a draft only they see, so nothing under it says so
  expect(screen.queryByTestId("owner-visit-complaint-done-pv-1")).toBeNull();
});

test("a complaint withdrawn after it was sent is not still said to be with the provider", async () => {
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockResolvedValueOnce({ data: complaint() });
  press(field("send"));
  expect(await screen.findByTestId("owner-visit-complaint-done-pv-1")).toHaveTextContent("Sent.");
  fireEvent.click(screen.getByTestId("payer-dispute-toggle-dsp-1"));
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
  api.post.mockResolvedValueOnce({ data: complaint({ status: "withdrawn", version: 2, closed_at: "2026-12-03T10:00:00Z" }) });
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
  await waitFor(() => expect(screen.getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Withdrawn"));
  expect(screen.queryByTestId("owner-visit-complaint-done-pv-1")).toBeNull();
});

test("a draft whose answer was lost, withdrawn above, is not said to be sent when the form is sent again", async () => {
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  disputesAnswer = listed([complaint({ status: "draft" })]);
  press(field("draft"));
  fireEvent.click(await screen.findByTestId("payer-dispute-toggle-dsp-1"));
  const gone = complaint({ status: "withdrawn", version: 2, closed_at: "2026-12-03T10:00:00Z" });
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1"));
  api.post.mockResolvedValueOnce({ data: gone });
  fireEvent.click(screen.getByTestId("dispute-withdraw-dsp-1-confirm"));
  await waitFor(() => expect(screen.getByTestId("payer-dispute-dsp-1")).toHaveTextContent("Withdrawn"));
  // the server answers the same attempt with the case it made, as it stands now (core _replay_if_party)
  api.post.mockResolvedValueOnce({ data: gone });
  await waitFor(() => expect(field("send")).not.toBeDisabled());
  press(field("send"));
  const said = await screen.findByTestId("owner-visit-complaint-done-pv-1");
  expect(said).toHaveTextContent("This complaint was already withdrawn, so nothing changed. Raise another if you still need to.");
  expect(said).not.toHaveTextContent("The provider sees it");
});

test("a double press sends one complaint", async () => {
  const answer = deferred();
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockReturnValueOnce(answer.promise);
  const send = field("send");
  act(() => { send.click(); send.click(); });   // both before the form is drawn again with its button turned off
  fireEvent.submit(field("form"));
  await act(async () => { answer.resolve({ data: complaint() }); });
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getAllByTestId("payer-dispute-dsp-1")).toHaveLength(1);
});

test("a lost answer: the complaints are read again, and the words say where a saved one is shown", async () => {
  const reread = deferred();
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  disputesAnswer = () => reread.promise;
  press(field("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pv-1")).toHaveTextContent("The answer did not arrive. Reading your complaints again...");
  await act(async () => { reread.resolve({ data: { items: [complaint()], kinds: KINDS } }); });
  expect(field("notice")).toHaveTextContent("Your complaints were read again: if it was saved, it is shown with this visit, above this form.");
  const shown = screen.getByTestId("payer-dispute-dsp-1");
  expect(shown.compareDocumentPosition(field("form")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // sent again unchanged, it is the same attempt, so the server answers with the case the first one made
  api.post.mockResolvedValueOnce({ data: complaint() });
  press(field("send"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((call) => call[1]);
  expect(second).toEqual(first);
  expect(await screen.findByTestId("owner-visit-complaint-done-pv-1")).toBeInTheDocument();
  expect(screen.getAllByTestId("payer-dispute-dsp-1")).toHaveLength(1);
});

test("a lost answer whose complaints could not be read again says so", async () => {
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  disputesAnswer = () => Promise.reject(refused(500, "boom"));
  press(field("send"));
  await waitFor(() => expect(field("notice")).toHaveTextContent("your complaints could not be read again to check"));
  expect(screen.getByTestId("owner-visits-complaints-failed")).toHaveTextContent("could not be loaded again. Try again");
  expect(field("summary")).toHaveValue("The shoe came loose");
});

test("a refusal is shown in the server's words, and the form keeps what was written", async () => {
  await show();
  press(raise());
  write("The shoe came loose");
  api.post.mockRejectedValueOnce(refused(404, "Visit not found"));
  press(field("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pv-1")).toHaveTextContent("Visit not found");
  expect(field("summary")).toHaveValue("The shoe came loose");
  expect(screen.queryByTestId("owner-visit-complaint-done-pv-1")).toBeNull();
});

// ---- following it on the visit ----

test("a visit shows only this reader's own complaints about it, for this horse", async () => {
  disputesAnswer = listed([
    complaint(),
    complaint({ id: "dsp-visit", visit_id: "pv-2" }),
    complaint({ id: "dsp-horse", horse_id: "h2" }),
    complaint({ id: "dsp-other", opened_by: "owner-2" }),
    complaint({ id: "dsp-invoice", source: "provider_invoice", invoice_id: "pinv-1", visit_id: null }),
  ]);
  await show();
  const row = screen.getByTestId("owner-visit-pv-1");
  expect(within(row).getAllByTestId(/^payer-dispute-dsp-/).map((item) => item.dataset.testid)).toEqual(["payer-dispute-dsp-1"]);
});

test("the complaint is answered on the visit: an offered remedy is accepted here", async () => {
  const remedy = { id: "rmd_w", kind: "rework", detail: "I will come back to re-shoe", state: "offered", offered_by: "prov-1", offered_at: "2026-12-03T10:00:00Z" };
  disputesAnswer = listed([complaint({ status: "under_review", version: 5, remedies: [remedy] })]);
  await show();
  const toggle = screen.getByTestId("payer-dispute-toggle-dsp-1");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  fireEvent.click(screen.getByTestId("dispute-remedy-accept-rmd_w"));
  api.post.mockResolvedValueOnce({ data: complaint({ status: "under_review", version: 6, remedies: [{ ...remedy, state: "accepted" }] }) });
  fireEvent.click(screen.getByTestId("dispute-remedy-accept-rmd_w-confirm"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/disputes/dsp-1/remedies/rmd_w/decision", expect.objectContaining({ decision: "accept" }), mockConfig));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Accepted.");
  fireEvent.click(toggle);
  expect(screen.queryByTestId("dispute-case-dsp-1")).toBeNull();
});
