// FF-27-R008, payer side: a case opened while a list read was out. The intake's answer is the new case, put in place
// as it arrives; a list read sent before that answer may have read the list before the case was saved, so its answer
// does not remove the case. A list read sent after it that does not bring the case does (the reader is no longer a
// party to it). The list is read again after a refused intake (409), after an intake whose answer never arrived, and
// from "Try again" once a reload has failed.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { api } from "../../lib/api";
import OwnerProviderInvoicesCard from "../../components/OwnerProviderInvoicesCard";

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
// The two events a send adds (core/dispute_cases._submitted): the kind is settled and the disputed lines are held.
const sent = (at, amount) => [event("classify", at, { kind: "invoice_dispute" }), event("protective_hold", at, { amount })];
const refused = (status, detail) => ({ response: { status, data: { detail } } });
// A sent case holds its line (protective_hold), so an intake on that line is refused (core.dispute_cases._refuse_held_lines).
// Saved as a draft, then sent the next day (version 2).
const HELD = caseRow({ status: "submitted", version: 2, protective_hold: true,
  events: [event("intake", "2026-12-01T10:00:00Z", { kind: "invoice_dispute" }), ...sent("2026-12-02T10:00:00Z", 30)] });
// The invoice's other line, sent in one go (core open_case without draft: version 1, with _submitted's two events).
const OTHER_LINE = { summary: "No farm call was made", created_at: "2026-12-06T10:00:00Z",
  lines: [{ index: 1, description: "Farm call", line_amount: 270, disputed_amount: 270 }], disputed_amount: 270 };
const SECOND = caseRow({ ...OTHER_LINE, id: "dsp-2", status: "submitted", version: 1, protective_hold: true,
  events: [event("intake", "2026-12-06T10:00:00Z", { kind: "invoice_dispute" }), ...sent("2026-12-06T10:00:00Z", 270)] });
// The same line saved as a draft instead (core open_case with draft: true): it holds nothing.
const DRAFT = caseRow({ ...OTHER_LINE, id: "dsp-2", events: [event("intake", "2026-12-06T10:00:00Z", { kind: "invoice_dispute" })] });
const COVERED = refused(409, "An open dispute already covers one of these invoice lines.");
const list = (items) => ({ data: { items, kinds: KINDS } });
const id = (name) => screen.getByTestId(`dispute-intake-${name}-pinv-1`);
const flush = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));

let listAnswer;
const listReads = () => api.get.mock.calls.filter(([url]) => url === "/disputes").length;
beforeEach(() => {
  jest.clearAllMocks(); api.post.mockReset();
  listAnswer = () => Promise.resolve(list([HELD]));
  api.get.mockImplementation((url) => {
    if (url === "/provider-invoices") return Promise.resolve({ data: [INV] });
    if (url === "/provider-invoices/payment-options") return Promise.resolve({ data: { rails: [{ rail: "card", label: "Card", discount_bps: 0 }] } });
    if (url === "/disputes") return listAnswer();
    if (url.startsWith("/disputes/")) return Promise.reject(refused(404, "Case not found"));
    return Promise.resolve({ data: [] });
  });
});

test("a draft saved while a list read was out stays when that read answers without it, and leaves when a later read lacks it", async () => {
  let early;
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  // An intake on the held line is refused, and the list read that follows fails: "Try again" shows.
  api.post.mockRejectedValueOnce(COVERED);
  listAnswer = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("line-0"));
  fireEvent.change(id("summary"), { target: { value: "No farm call was made" } });
  fireEvent.click(id("send"));
  const failed = await screen.findByTestId("payer-disputes-failed");
  await waitFor(() => expect(id("send")).toBeEnabled());
  // Try again's read is out while the form, moved to the other line, is saved as a draft.
  listAnswer = () => new Promise((resolve) => { early = resolve; });
  fireEvent.click(failed.querySelector("button"));
  await waitFor(() => expect(listReads()).toBe(3));
  api.post.mockResolvedValueOnce({ data: DRAFT });
  fireEvent.click(id("line-0"));
  fireEvent.click(id("line-1"));
  fireEvent.click(id("draft"));
  expect(await screen.findByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  // That read answers as the list stood before the draft was saved.
  await act(async () => { early(list([HELD])); });
  await flush();
  expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(screen.queryByTestId("payer-disputes-failed")).toBeNull();
  // A list read sent after the draft was saved that does not bring it: someone else pays this invoice now. A draft is
  // read only by its author while they pay; the horse's owner still reads the sent case (core/dispute_cases
  // _party_given). The read is the one an intake sends when its answer never arrives.
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  listAnswer = () => Promise.resolve(list([HELD]));
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("line-1"));
  fireEvent.change(id("summary"), { target: { value: "No farm call was made" } });
  fireEvent.click(id("send"));
  await waitFor(() => expect(screen.queryByTestId("payer-dispute-dsp-2")).toBeNull());
  expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(listReads()).toBe(4);
});

test("an intake whose own list read fails after a later list read answered says the disputes were read again", async () => {
  let own;
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  // As above: a refused intake whose list read fails, so "Try again" shows.
  api.post.mockRejectedValueOnce(COVERED);
  listAnswer = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("line-0"));
  fireEvent.change(id("summary"), { target: { value: "No farm call was made" } });
  fireEvent.click(id("send"));
  const failed = await screen.findByTestId("payer-disputes-failed");
  await waitFor(() => expect(id("send")).toBeEnabled());
  // The intake for the other line gets no answer; its own list read is out.
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  listAnswer = () => new Promise((_, reject) => { own = reject; });
  fireEvent.click(id("line-0"));
  fireEvent.click(id("line-1"));
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("The answer did not arrive. Reading your disputes again...");
  await waitFor(() => expect(listReads()).toBe(3));
  // Try again's read is sent after it and answers: the case had been saved.
  listAnswer = () => Promise.resolve(list([SECOND, HELD]));
  fireEvent.click(failed.querySelector("button"));
  expect(await screen.findByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  await act(async () => { own(new Error("Network Error")); });
  await waitFor(() => expect(id("notice")).toHaveTextContent("Your disputes were read again: if it was saved, it is listed under Disputes below."));
  expect(id("notice")).not.toHaveTextContent("could not be read again");
  expect(screen.queryByTestId("payer-disputes-failed")).toBeNull();
  expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(listReads()).toBe(4);
});

test("an intake whose own list read answers after a later list read is told the disputes were read again", async () => {
  let own;
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  // As above: a refused intake whose list read fails, so "Try again" shows.
  api.post.mockRejectedValueOnce(COVERED);
  listAnswer = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("line-0"));
  fireEvent.change(id("summary"), { target: { value: "No farm call was made" } });
  fireEvent.click(id("send"));
  const failed = await screen.findByTestId("payer-disputes-failed");
  await waitFor(() => expect(id("send")).toBeEnabled());
  // The intake for the other line gets no answer; its own list read is out.
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  listAnswer = () => new Promise((resolve) => { own = resolve; });
  fireEvent.click(id("line-0"));
  fireEvent.click(id("line-1"));
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("The answer did not arrive. Reading your disputes again...");
  await waitFor(() => expect(listReads()).toBe(3));
  // Try again's read is sent after it and answers first: the case had been saved.
  listAnswer = () => Promise.resolve(list([SECOND, HELD]));
  fireEvent.click(failed.querySelector("button"));
  expect(await screen.findByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  // The intake's own read answers last, as the list stood before the case was saved. The list keeps the later read,
  // and the form is told the disputes were read: a read sent after its own is in place.
  await act(async () => { own(list([HELD])); });
  await waitFor(() => expect(id("notice")).toHaveTextContent("Your disputes were read again: if it was saved, it is listed under Disputes below."));
  expect(id("notice")).not.toHaveTextContent("could not be read again");
  expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(listReads()).toBe(4);
});

// The two tests above answer the later read first. These two answer the intake's own read while the later one is still
// out: nothing sent after it is in place yet, so its answer is the list, and its failure is a failure.
const lostIntakeThenTryAgain = async (own, later) => {
  render(<OwnerProviderInvoicesCard />);
  expect(await screen.findByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  // As above: a refused intake whose list read fails, so "Try again" shows.
  api.post.mockRejectedValueOnce(COVERED);
  listAnswer = () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } });
  fireEvent.click(screen.getByTestId("owner-provider-invoice-raise-pinv-1"));
  fireEvent.click(id("line-0"));
  fireEvent.change(id("summary"), { target: { value: "No farm call was made" } });
  fireEvent.click(id("send"));
  const failed = await screen.findByTestId("payer-disputes-failed");
  await waitFor(() => expect(id("send")).toBeEnabled());
  // The intake for the other line gets no answer; its own list read is out.
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  listAnswer = () => own;
  fireEvent.click(id("line-0"));
  fireEvent.click(id("line-1"));
  fireEvent.click(id("send"));
  expect(await screen.findByTestId("dispute-intake-notice-pinv-1")).toHaveTextContent("The answer did not arrive. Reading your disputes again...");
  await waitFor(() => expect(listReads()).toBe(3));
  // Try again's read is sent after it, and stays out.
  listAnswer = () => later;
  fireEvent.click(failed.querySelector("button"));
  await waitFor(() => expect(listReads()).toBe(4));
};

test("an intake's own list read that answers while a later list read is still out is put in place: the saved case is listed", async () => {
  let own; let later;
  await lostIntakeThenTryAgain(new Promise((resolve) => { own = resolve; }), new Promise((resolve) => { later = resolve; }));
  // The intake's own read answers: the case had been saved.
  await act(async () => { own(list([SECOND, HELD])); });
  expect(await screen.findByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(id("notice")).toHaveTextContent("Your disputes were read again: if it was saved, it is listed under Disputes below.");
  expect(screen.queryByTestId("payer-disputes-failed")).toBeNull();
  // The later read then answers the same.
  await act(async () => { later(list([SECOND, HELD])); });
  await flush();
  expect(screen.getByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(screen.getByTestId("payer-dispute-dsp-1")).toBeInTheDocument();
  expect(listReads()).toBe(4);
});

test("an intake's own list read that fails while a later list read is still out says the disputes could not be read again", async () => {
  let own; let later;
  await lostIntakeThenTryAgain(new Promise((_, reject) => { own = reject; }), new Promise((resolve) => { later = resolve; }));
  await act(async () => { own(new Error("Network Error")); });
  await waitFor(() => expect(id("notice")).toHaveTextContent("The answer did not arrive, so it is not known whether the case was saved, and your disputes could not be read again to check."));
  expect(id("notice")).not.toHaveTextContent("were read again");
  expect(screen.queryByTestId("payer-dispute-dsp-2")).toBeNull();
  // The later read answers: the case had been saved, and is listed.
  await act(async () => { later(list([SECOND, HELD])); });
  expect(await screen.findByTestId("payer-dispute-dsp-2")).toBeInTheDocument();
  expect(listReads()).toBe(4);
});
