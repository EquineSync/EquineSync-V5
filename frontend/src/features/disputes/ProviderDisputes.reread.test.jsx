// FF-27-R008, provider side: after a 409 the case is read again, and that read's own answer decides what is said
// (DisputeCaseView.run, useDisputes.refresh). The provider's section always offers "Read the list again", so a list
// read can be out while a step is refused: only a read sent after the notice's stamp, of the list or of the case,
// speaks for its case.
// On the real page (ProviderInvoices) with the real context hook. The refusal is core/dispute_cases._act's status
// check, in its own words: the step no longer applies to the case as the server has it.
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
const caseRow = (over = {}) => ({
  id: "dsp-1", kind: "invoice_dispute", source: "provider_invoice", status: "submitted", version: 2, invoice_id: "pinv-1",
  opened_by: "owner-1", respondent_user_id: "prov-1", respondent_name: "Dr. Vet", summary: "The vaccine was not given",
  lines: [{ index: 0, description: "Vaccine", line_amount: 30, disputed_amount: 30 }], disputed_amount: 30, protective_hold: true,
  links: [{ type: "invoice", id: "pinv-1", verified: true }], evidence: [], responses: [], information_requests: [],
  outcome: null, outcome_history: [], treatment: null, events: [], created_at: "2026-12-01T10:00:00Z", closed_at: null, ...over,
});
const refused = (status, detail) => ({ response: { status, data: { detail } } });
const KINDS = ["invoice_dispute", "payment_dispute", "unauthorized_payment_report", "chargeback", "service_complaint", "contractual_dispute"];   // core KINDS
// The payer withdrew the case (core withdraw()); the provider, who has not reloaded, acknowledges it.
const WITHDRAWN = caseRow({ status: "withdrawn", version: 3, protective_hold: false, closed_at: "2026-12-05T10:00:00Z" });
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

test("a re-read that fails says the case could not be read again, until Read the list again has read it", async () => {
  caseAnswer = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
  await openCase();
  acknowledgeRefused();
  const notice = await screen.findByTestId("dispute-notice-dsp-1");
  expect(notice).toHaveTextContent(`${STALE} ${NOT_READ}`);
  expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(caseRow(), "provider"));   // still as it was shown
  listAnswer = () => Promise.resolve({ data: { items: [WITHDRAWN], kinds: KINDS } });
  fireEvent.click(screen.getByTestId("provider-disputes-reload"));
  await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
  expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN);
});

// A respondent stays a party to a case that is past draft, so the only 404 this re-read can meet is the routes' own:
// disputes switched off between the refused step and the re-read (routes/dispute_cases.py, "Not found").
// The list is read again after that 404 (useDisputes.refresh), and while the switch is off it is answered 404 as well:
// the section goes, as it does when the page first loads with the switch off. Before, it stayed and said there were no
// disputes, which was not known.
test("a re-read answered 404, disputes having been switched off meanwhile, takes disputes off the provider's page", async () => {
  caseAnswer = () => Promise.reject(refused(404, "Not found"));
  await openCase();
  listAnswer = () => Promise.reject(refused(404, "Not found"));
  acknowledgeRefused();
  await waitFor(() => expect(screen.queryByTestId("provider-disputes")).toBeNull());
  await flush();
  expect(screen.queryByTestId("provider-dispute-dsp-1")).toBeNull();
  expect(screen.queryByTestId("provider-disputes-empty")).toBeNull();
  expect(document.body).not.toHaveTextContent("read again");
});

describe("a list read that was already out when the step was refused", () => {
  let earlier;
  beforeEach(async () => {
    caseAnswer = () => Promise.reject(new Error("Network Error"));
    await openCase();
    // "Read the list again" is pressed first: the server answers it before the payer withdraws, and the answer
    // reaches the screen after the refused step and its failed re-read.
    listAnswer = () => new Promise((resolve, reject) => { earlier = { resolve, reject }; });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
    await waitFor(() => expect(listReads()).toBe(2));
    acknowledgeRefused();
    expect(await screen.findByTestId("dispute-notice-dsp-1")).toHaveTextContent(NOT_READ);
  });

  test("does not make the notice say the case was read again", async () => {
    // What it brings is the list as it was before the withdrawal: the case still as the provider saw it.
    await act(async () => { earlier.resolve({ data: { items: [caseRow()], kinds: KINDS } }); });
    await flush();
    const notice = screen.getByTestId("dispute-notice-dsp-1");
    expect(notice).toHaveTextContent(`${STALE} ${NOT_READ}`);
    expect(notice).not.toHaveTextContent("was read again");
  });

  test("a list read sent after the refusal does", async () => {
    await act(async () => { earlier.resolve({ data: { items: [caseRow()], kinds: KINDS } }); });
    await flush();
    listAnswer = () => Promise.resolve({ data: { items: [WITHDRAWN], kinds: KINDS } });
    fireEvent.click(screen.getByTestId("provider-disputes-reload"));
    await waitFor(() => expect(screen.getByTestId("dispute-next-dsp-1")).toHaveTextContent(nextWords(WITHDRAWN, "provider")));
    expect(screen.getByTestId("dispute-notice-dsp-1")).toHaveTextContent(READ_AGAIN);
    expect(listReads()).toBe(3);
  });
});
