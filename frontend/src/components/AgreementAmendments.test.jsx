// FF-30-R009 PR B: barn management's amendments of a signed agreement, on Forms & Signatures. Every version reads in
// words, never "accepted": an approved change not yet signed is "Approved, waiting for signature", with both dates.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import AgreementAmendments from "./AgreementAmendments";

const signed = { id: "req-1", display_name: "Boarding agreement", template_id: "tpl-1", local_status: "completed",
  status: "completed" };
const RECORD_URL = "/document-signatures/requests/req-1/amendments";

const v1 = { number: 1, status: "accepted", effective_from: "2026-11-01", effective_from_actual: null,
  text_version: 1, effects: "As signed." };
const proposed = { number: 2, status: "proposed", effective_from: "2026-12-24", effective_from_actual: null,
  text_version: 2, effects: "Board moves from the 1st to the 5th." };
const approved = { ...proposed, status: "accepted", new_request_id: "doc_req_2" };
const signedChange = { ...approved, effective_from_actual: "2026-12-28", signed_at: "2026-12-28T10:00:00+00:00" };
const lapsed = (because) => ({ ...approved, status: "lapsed", lapsed_because: because });

function record(...versions) {
  return { data: { request_id: "req-1", agreement_id: "agr-1", versions,
    pending: versions.find(v => v.status === "proposed") || null } };
}

const TEXTS = { data: { versions: [
  { id: "txt-3", version: 3, sha256: "c".repeat(64), hash_verified: true },
  { id: "txt-2", version: 2, sha256: "b".repeat(64), hash_verified: true },
  { id: "txt-1", version: 1, sha256: "a".repeat(64), hash_verified: true },
], latest_version: 3 } };

function routeGets(amendments, texts = TEXTS) {
  api.get.mockImplementation(url => {
    if (url === RECORD_URL) return Promise.resolve(typeof amendments === "function" ? amendments() : amendments);
    if (url === "/document-signatures/templates/tpl-1/texts") return Promise.resolve(texts);
    return Promise.reject(new Error(`unexpected GET ${url}`));
  });
}

async function open(props = {}) {
  const onChanged = jest.fn(() => Promise.resolve());
  render(<AgreementAmendments request={signed} enabled onChanged={onChanged} {...props} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Amendments: Boarding agreement" })); });
  return { onChanged };
}

beforeEach(() => jest.clearAllMocks());

test("nothing shows while amendments are off, or for an agreement that isn't signed", () => {
  const { container, rerender } = render(<AgreementAmendments request={signed} enabled={false} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<AgreementAmendments request={{ ...signed, local_status: "sent", status: "sent" }} enabled />);
  expect(container).toBeEmptyDOMElement();
  rerender(<AgreementAmendments request={{ ...signed, guardian_envelope_of: "req-0" }} enabled />);
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalled();
});

test("each version reads in words, and an approved change is never called accepted", async () => {
  routeGets(record(v1, lapsed("voided"), { ...lapsed("declined"), number: 3 }, { ...lapsed("expired"), number: 4 },
    { ...signedChange, number: 5 }, { ...approved, number: 6 }, { ...proposed, number: 7, status: "declined" },
    { ...proposed, number: 8, status: "withdrawn" }));
  await open();
  const list = screen.getByRole("list", { name: "Versions of Boarding agreement" });
  const items = within(list).getAllByRole("listitem").map(item => item.textContent);
  expect(items[0]).toContain("Signed agreement");
  expect(items[1]).toContain("Lapsed: its draft was voided before it was signed");
  expect(items[2]).toContain("Lapsed: the signer declined its draft");
  expect(items[3]).toContain("Lapsed: its draft expired unsigned");
  expect(items[4]).toContain("Signed. Takes effect Dec 28, 2026 (proposed for Dec 24, 2026)");
  expect(items[5]).toContain("Approved, waiting for signature");
  expect(items[5]).toContain("Takes effect Dec 24, 2026, or the day it's signed if that's later");
  expect(items[6]).toContain("Declined by the signer");
  expect(items[7]).toContain("Withdrawn");
  expect(list.textContent.toLowerCase()).not.toContain("accepted");
  expect(items[5]).toContain("What changes: Board moves from the 1st to the 5th.");
});

test("a change waiting for the signer can be withdrawn, and the list is read again", async () => {
  let current = record(v1, proposed);
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...proposed, status: "withdrawn" }); return Promise.resolve({ data: {} }); });
  const { onChanged } = await open();
  expect(screen.getByText(/Waiting for the signer's decision/)).toBeInTheDocument();
  expect(screen.getByText(/Would take effect Dec 24, 2026/)).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Withdraw change 2" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/withdraw");
  expect(screen.getByText("Withdrawn")).toBeInTheDocument();
  expect(onChanged).toHaveBeenCalled();
});

test("an approved change's unsent draft can be voided, and a refusal is said in the server's words", async () => {
  routeGets(record(v1, approved));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail:
    "This amendment's draft has been sent for signature, or a send of it may have reached DocuSign, so it isn't voided here. It ends through its envelope." } } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Void the unsent draft of change 2" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/void-draft");
  expect(screen.getByRole("alert")).toHaveTextContent("It ends through its envelope.");
});

test("a change is proposed on the template's newest stored text, with its date and what changes", async () => {
  let current = record(v1);
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...proposed, text_version: 3 }); return Promise.resolve({ data: {} }); });
  const { onChanged } = await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a change to Boarding agreement" })); });
  expect(screen.getByText(/Proposes stored text version 3/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "  Board moves to the 5th.  " } });
  expect(screen.getByText("27 of 2,000 characters")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose change" })); });
  expect(api.post).toHaveBeenCalledWith(RECORD_URL, { text_version_id: "txt-3", text_sha256: "c".repeat(64),
    effective_from: "2026-12-24", effects: "  Board moves to the 5th.  " });
  await waitFor(() => expect(screen.getByText(/Waiting for the signer's decision/)).toBeInTheDocument());
  expect(onChanged).toHaveBeenCalled();
});

test("a proposal the server refuses says why, in its words, and keeps what was typed", async () => {
  routeGets(record(v1));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The newest stored text of this agreement is version 4. Propose that one." } } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a change to Boarding agreement" })); });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("The newest stored text of this agreement is version 4. Propose that one.");
  expect(screen.getByLabelText("What changes for the signer")).toHaveValue("Board moves.");
});

test("no change is offered while one waits, and none until a newer text is stored", async () => {
  routeGets(record(v1, approved));
  await open();
  expect(screen.queryByRole("button", { name: "Propose a change to Boarding agreement" })).not.toBeInTheDocument();
  expect(screen.getByText(/A change can be proposed once this one is signed, or after it lapses/)).toBeInTheDocument();
});

test("with no stored text newer than the one signed, it says to store one first", async () => {
  routeGets(record(v1), { data: { versions: [{ id: "txt-1", version: 1, sha256: "a".repeat(64), hash_verified: true }], latest_version: 1 } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a change to Boarding agreement" })); });
  expect(screen.getByText("Store a newer text of this agreement before proposing a change.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Propose change" })).not.toBeInTheDocument();
});

test("an amendment's own draft says what it is", () => {
  render(<AgreementAmendments enabled request={{ id: "doc_req_2", display_name: "Boarding agreement", local_status: "draft",
    amends_request_id: "req-1", amendment: { number: 2, effective_from: "2026-12-24" } }} />);
  expect(screen.getByText("Change 2 to a signed agreement, approved by its signer. Once signed, it takes effect Dec 24, 2026, or the day it's signed if that's later."))
    .toBeInTheDocument();
});
