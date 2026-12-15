// FF-27-R008, provider side: reads that answer out of order. The provider's section always offers "Read the list
// again", so one person in one tab can have a list read out while a step, or a refused step's re-read of its case,
// is answered. What is shown for a case is then its newest read: every write to a case raises its version
// (core/dispute_cases._act, core/invoice_disputes), a list is put in place only if no list read sent after it has
// been, and a case that left the list is not put back by a list read sent before it left.
// On the real page (ProviderInvoices) with the real context hook.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
// An event as core/dispute_cases._event stores it: the step, who did it, when, then that step's own detail.
const event = (step, by, at, detail = {}) => ({ step, by, at, ...detail });
// A case the payer saved as a draft and sent the next day (version 2): its intake, then the two events a send adds
// (core/dispute_cases._submitted).
const sentEvents = (amount, saved = "2026-12-01T10:00:00Z", sent = "2026-12-02T10:00:00Z") => [
  event("intake", "owner-1", saved, { kind: "invoice_dispute" }), event("classify", "owner-1", sent, { kind: "invoice_dispute" }),
  event("protective_hold", "owner-1", sent, { amount })];
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "owner-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: sentEvents(30), created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];   // core KINDS
// The payer withdrew the case (core withdraw()); the provider, who has not reloaded, acknowledges it.
const WITHDRAWN = caseRow({ status: "withdrawn", version: 3, protective_hold: false, closed_at: "2026-12-05T10:00:00Z",
  events: [...sentEvents(30), event("close", "owner-1", "2026-12-05T10:00:00Z", { status: "withdrawn" })] });
const STALE = "The case is withdrawn; that step does not apply now.";
const NOT_READ = "The case could not be read again, so what is shown may be out of date. Reload the page before trying again.";
const READ_AGAIN = /^The case is withdrawn; that step does not apply now\. The case was read again; this is where it stands now\.$/;
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

let listAnswer;
let caseAnswer;
const listReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
beforeEach(() => {
  jest.clearAllMocks();
  api.post.mockReset();
  listAnswer = () => Promise.resolve({ data: { items: [caseRow()], kinds: KINDS } });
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
// The provider acknowledges; the server refuses because the case is no longer waiting for that.
const acknowledgeRefused = () => {
  api.post.mockRejectedValueOnce(refused(409, STALE));
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
};
const held = () => { const read = {}; read.promise = new Promise((resolve, reject) => { read.resolve = resolve; read.reject = reject; }); return read; };
const list = (items) => ({ data: { items, kinds: KINDS } });
// The first list read brought the case as submitted (version 2). Acknowledging it makes it received (version 3).
const RECEIVED = caseRow({ status: "received", version: 3, events: [...sentEvents(30), event("received", "prov-1", "2026-12-05T10:00:00Z")] });
const reload = async (answer) => {
  const before = listReads();
  listAnswer = answer;
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(listReads()).toBe(before + 1));
};
const next = () => screen.getByTestId("dispute-next-dsp-1");

test("a list read sent before a step, and answered after it, does not put the case back as it was before the step", async () => {
  const early = held();
  await openCase();
  await reload(() => early.promise);
  api.post.mockResolvedValueOnce({ data: RECEIVED });
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("Acknowledged.");
  expect(next()).toHaveTextContent(nextWords(RECEIVED, "provider"));
  await act(async () => { early.resolve(list([caseRow()])); });   // the case as it was read before the step
  await flush();
  expect(next()).toHaveTextContent(nextWords(RECEIVED, "provider"));
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();   // no second Acknowledge to press
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent("Acknowledged.");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a list read sent before a refused step's re-read, and answered after it, does not put the older case back", async () => {
  const early = held();
  caseAnswer = () => Promise.resolve({ data: WITHDRAWN });
  await openCase();
  await reload(() => early.promise);
  acknowledgeRefused();
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN);
  expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider"));
  await act(async () => { early.resolve(list([caseRow()])); });
  await flush();
  expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider"));
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN);
});

test("a list read that brings a newer case than the one shown replaces it", async () => {
  await openCase();
  await reload(() => Promise.resolve(list([WITHDRAWN])));
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();
});

test("of two list reads out together, the one sent first changes nothing when it answers last", async () => {
  // Between the two reads the payer sent a second dispute, on the invoice's other line. A provider's list always has
  // every sent case they answer (core/dispute_cases.mine), so the later read brings both and the earlier one only the first.
  const SECOND = caseRow({ id: "dsp-2", summary: "No farm call was made", created_at: "2026-12-06T10:00:00Z",
    lines: [{ index: 1, description: "Farm call", line_amount: 270, disputed_amount: 270 }], disputed_amount: 270,
    events: sentEvents(270, "2026-12-06T10:00:00Z", "2026-12-06T11:00:00Z") });
  const first = held();
  await openCase();
  await reload(() => first.promise);
  await reload(() => Promise.resolve(list([SECOND, caseRow()])));
  expect(await screen.findByTestId("provider-dispute-dsp-2")).toBeInTheDocument();
  await act(async () => { first.resolve(list([caseRow()])); });
  await flush();
  expect(screen.getByTestId("provider-dispute-dsp-2")).toBeInTheDocument();
  expect(screen.getByTestId("provider-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("provider-disputes-failed")).toBeNull();
  expect(listReads()).toBe(3);
});

test("of two list reads out together, the one sent first failing last does not say the list could not be loaded", async () => {
  const first = held();
  await openCase();
  await reload(() => first.promise);
  await reload(() => Promise.resolve(list([WITHDRAWN])));
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
  await act(async () => { first.reject({ response: { status: 502, data: "<html><body>Bad Gateway</body></html>" } }); });
  await flush();
  expect(screen.queryByTestId("provider-disputes-failed")).toBeNull();   // the list shown was read after that one was sent
  expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider"));
});

test("a case that left the list is not put back by a list read sent before it left, and is by one sent after", async () => {
  const early = held();
  const after = held();
  // The 404 a provider can meet on a case they answer is the routes' own, while disputes are switched off (a
  // respondent stays a party to a sent case). The hook goes by the status: the case leaves the list, and the list is
  // read again (useDisputes.refresh).
  caseAnswer = () => Promise.reject(refused(404, "Not found"));
  await openCase();
  await reload(() => early.promise);
  const sent = listReads();
  listAnswer = () => after.promise;   // the list read the 404 sends
  acknowledgeRefused();
  await waitFor(() => expect(screen.queryByTestId("provider-dispute-dsp-1")).toBeNull());
  await waitFor(() => expect(listReads()).toBe(sent + 1));
  await act(async () => { early.resolve(list([caseRow()])); });
  await flush();
  expect(screen.queryByTestId("provider-dispute-dsp-1")).toBeNull();
  // The list read sent after it left brings it (disputes are switched on again by then): it is put back.
  await act(async () => { after.resolve(list([WITHDRAWN])); });
  expect(await screen.findByTestId("provider-dispute-dsp-1")).toBeInTheDocument();
  expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider"));
});

// "Read the list again" can also be pressed while the refused step's re-read of the case is out. That list read is
// sent after the refusal, so it has the case as it stands now, even though the case's own re-read failed.
test("a list read sent while the case's re-read was out, and answered after that re-read failed, makes the notice say read again", async () => {
  const reread = held();
  const later = held();
  caseAnswer = () => reread.promise;
  await openCase();
  acknowledgeRefused();
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(true));
  await reload(() => later.promise);
  await act(async () => { reread.reject(new Error("Network Error")); });
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(`${STALE} ${NOT_READ}`);
  await act(async () => { later.resolve(list([WITHDRAWN])); });
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN);
});

test("a list read sent before the step was refused, and answered after the re-read failed, leaves the notice saying it may be out of date", async () => {
  const early = held();
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await openCase();
  await reload(() => early.promise);
  acknowledgeRefused();
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(`${STALE} ${NOT_READ}`);
  await act(async () => { early.resolve(list([caseRow()])); });
  await flush();
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(`${STALE} ${NOT_READ}`);
  expect(screen.getByTestId("dispute-notice-dsp-1")).not.toHaveTextContent("was read again");
});

test("an earlier list read answering while a later one is out does not count as the later one: the notice waits for the later read", async () => {
  // Read A is out; the step is refused; the case's re-read is out; read B is sent; A answers; the re-read fails. Only B
  // was sent after the refusal, and it has not answered: the case has not been read again yet.
  const early = held();
  const later = held();
  const reread = held();
  caseAnswer = () => reread.promise;
  await openCase();
  await reload(() => early.promise);
  acknowledgeRefused();
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(true));
  await reload(() => later.promise);
  await act(async () => { early.resolve(list([caseRow()])); });
  await act(async () => { reread.reject(new Error("Network Error")); });
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice).toHaveTextContent(`${STALE} ${NOT_READ}`);
  expect(notice).not.toHaveTextContent("was read again");
  await act(async () => { later.resolve(list([WITHDRAWN])); });
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN));
  expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider"));
});

test("a notice waiting for a fresh list is not changed by an earlier list read that answers while a later one is out", async () => {
  // Read A is out; the step is refused and its re-read fails (the notice waits); read B is sent; A answers. A was sent
  // before the refusal, so the notice stays; B, sent after it, changes it when it answers.
  const early = held();
  const later = held();
  caseAnswer = () => Promise.reject(new Error("Network Error"));
  await openCase();
  await reload(() => early.promise);
  acknowledgeRefused();
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(`${STALE} ${NOT_READ}`);
  await reload(() => later.promise);
  await act(async () => { early.resolve(list([caseRow()])); });
  await flush();
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(`${STALE} ${NOT_READ}`);
  expect(screen.getByTestId("dispute-notice-dsp-1")).not.toHaveTextContent("was read again");
  await act(async () => { later.resolve(list([WITHDRAWN])); });
  await waitFor(() => expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN));
});

test("a list read sent while the case's re-read was out, and answered before that re-read failed, is already the case read again", async () => {
  const reread = held();
  caseAnswer = () => reread.promise;
  await openCase();
  acknowledgeRefused();
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(true));
  await reload(() => Promise.resolve(list([WITHDRAWN])));
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
  await act(async () => { reread.reject(new Error("Network Error")); });
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice).toHaveTextContent(READ_AGAIN);
  expect(notice).not.toHaveTextContent("could not be read again");
});

// The same order when the step was not refused but answered by an error in place of an answer, or by nothing: a list
// read sent since then is the case read again, whatever the step's answer was.
const page = (title) => `<html>\r\n<head><title>${title}</title></head>\r\n<body>\r\n<center><h1>${title}</h1></center>\r\n</body>\r\n</html>\r\n`;
test.each([
  ["answered by a gateway's 502 page", () => ({ response: { status: 502, data: page("502 Bad Gateway") } }), "An error came back, so it is not known whether this step was recorded."],
  ["that got no answer", () => new Error("Network Error"), "The answer did not arrive, so it is not known whether this step was recorded."],
])("after a step %s, a list read sent while the case's re-read was out, and answered before that re-read failed, is the case read again", async (_, answer, first) => {
  const reread = held();
  caseAnswer = () => reread.promise;
  await openCase();
  api.post.mockRejectedValueOnce(answer());
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(true));
  // The step had been recorded: the list brings the case as received.
  await reload(() => Promise.resolve(list([RECEIVED])));
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(RECEIVED, "provider")));
  await act(async () => { reread.reject(new Error("Network Error")); });
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice).toHaveTextContent(`${first} The case was read again; check it before trying again.`);
  expect(notice).not.toHaveTextContent("could not be read again");
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a refused step's re-read answered after a list read that brought a newer case does not put the older one back", async () => {
  // The case moved twice: the payer added evidence (version 3, which the re-read read), then withdrew it (version 4,
  // which the list read, sent later, brings first).
  const EVIDENCED = caseRow({ version: 3, evidence: [{ by: "owner-1", party: "opener", note: "A photo of the unopened vial", links: [], at: "2026-12-04T10:00:00Z" }],
    events: [...sentEvents(30), event("evidence", "owner-1", "2026-12-04T10:00:00Z")] });
  const LATER = caseRow({ ...EVIDENCED, status: "withdrawn", version: 4, protective_hold: false, closed_at: "2026-12-05T10:00:00Z",
    events: [...EVIDENCED.events, event("close", "owner-1", "2026-12-05T10:00:00Z", { status: "withdrawn" })] });
  const reread = held();
  caseAnswer = () => reread.promise;
  await openCase();
  api.post.mockRejectedValueOnce(refused(409, "The case changed. Reload it and try again."));
  fireEvent.click(screen.getByTestId("dispute-acknowledge-dsp-1"));
  await waitFor(() => expect(api.get.mock.calls.some(([url]) => url === "/disputes/dsp-1")).toBe(true));
  await reload(() => Promise.resolve(list([LATER])));
  await waitFor(() => expect(next()).toHaveTextContent(nextWords(LATER, "provider")));
  await act(async () => { reread.resolve({ data: EVIDENCED }); });
  expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent("The case changed. Reload it and try again. The case was read again; this is where it stands now.");
  expect(next()).toHaveTextContent(nextWords(LATER, "provider"));
  expect(screen.queryByTestId("dispute-acknowledge-dsp-1")).toBeNull();
});

test("a list read refused because disputes were switched off is not undone by a list read sent before it", async () => {
  const early = held();
  await openCase();
  await reload(() => early.promise);
  await reload(() => Promise.reject(refused(404, "Not found")));
  await waitFor(() => expect(screen.queryByTestId("provider-disputes")).toBeNull());
  await act(async () => { early.resolve(list([caseRow()])); });
  await flush();
  expect(screen.queryByTestId("provider-disputes")).toBeNull();
  expect(screen.queryByText(/dispute/i)).toBeNull();
});
