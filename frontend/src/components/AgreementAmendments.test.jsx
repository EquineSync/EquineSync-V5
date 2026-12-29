// FF-30-R009 PR B: barn management's amendments of a signed agreement, on Forms & Signatures. Every version reads in
// words, never "accepted": an approved change not yet signed is "Approved, waiting for signature", with both dates.
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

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
  return { data: { request_id: "req-1", agreement_id: versions.length ? "agr-1" : null, versions, signed_text_version: 1,
    pending: versions.find(v => v.status === "proposed") || null, may_propose: true, cannot_propose_because: null,
    today: "2026-12-15" } };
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
  const view = render(<AgreementAmendments request={signed} enabled onChanged={onChanged} {...props} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Amendments: Boarding agreement" })); });
  return { onChanged, ...view };
}

const unamended = signedOn => ({ data: { request_id: "req-1", agreement_id: null, versions: [], pending: null,
  signed_text_version: signedOn, may_propose: true, cannot_propose_because: null, today: "2026-12-15" } });
const proposeButton = () => screen.getByRole("button", { name: "Propose a Change to Boarding agreement" });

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
  expect(items[1]).toContain("Lapsed: its draft was voided");
  expect(items[2]).toContain("Lapsed: its draft was declined");   // nobody records who declined (the lead on #2117)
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
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Withdraw change 1" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/withdraw");
  expect(screen.getByText("Withdrawn")).toBeInTheDocument();
  expect(onChanged).toHaveBeenCalled();
});

test("an approved change's unsent draft can be voided, and a refusal is said in the server's words", async () => {
  routeGets(record(v1, approved));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail:
    "This amendment's draft has been sent for signature, or a send of it may have reached DocuSign, so it isn't voided here. It ends through its envelope." } } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Void This Draft of change 1" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/void-draft");
  expect(screen.getByRole("alert")).toHaveTextContent("It ends through its envelope.");
});

test("a change is proposed on the template's newest stored text, with its date and what changes", async () => {
  let current = record(v1);
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...proposed, text_version: 3 }); return Promise.resolve({ data: {} }); });
  const { onChanged } = await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a Change to Boarding agreement" })); });
  expect(screen.getByText(/Proposes stored text version 3/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "  Board moves to the 5th.  " } });
  expect(screen.getByText("27 of 2,000 characters")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(api.post).toHaveBeenCalledWith(RECORD_URL, { text_version_id: "txt-3", text_sha256: "c".repeat(64),
    effective_from: "2026-12-24", effects: "  Board moves to the 5th.  " });
  await waitFor(() => expect(screen.getByText(/Waiting for the signer's decision/)).toBeInTheDocument());
  expect(onChanged).toHaveBeenCalled();
});

test("a proposal the server refuses says why, in its words, and keeps what was typed", async () => {
  routeGets(record(v1));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "The newest stored text of this agreement is version 4. Propose that one." } } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a Change to Boarding agreement" })); });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("The newest stored text of this agreement is version 4. Propose that one.");
  expect(screen.getByLabelText("What changes for the signer")).toHaveValue("Board moves.");
  // A refusal reads the versions again, so what's shown is what's on record now.
  expect(api.get.mock.calls.filter(([url]) => url === RECORD_URL)).toHaveLength(2);
});

test("no change is offered while one waits, and none until a newer text is stored", async () => {
  routeGets(record(v1, approved));
  await open();
  expect(screen.queryByRole("button", { name: "Propose a Change to Boarding agreement" })).not.toBeInTheDocument();
  expect(screen.getByText(/A change can be proposed once this one is signed, or after it lapses/)).toBeInTheDocument();
});

test("with no stored text newer than the one signed, it says to store one first", async () => {
  routeGets(record(v1), { data: { versions: [{ id: "txt-1", version: 1, sha256: "a".repeat(64), hash_verified: true }], latest_version: 1 } });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose a Change to Boarding agreement" })); });
  expect(screen.getByText("Store a newer text of this agreement before proposing a change.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Propose Change" })).not.toBeInTheDocument();
});

test("an amendment's own draft says what it is", () => {
  render(<AgreementAmendments enabled request={{ id: "doc_req_2", display_name: "Boarding agreement", local_status: "draft",
    amends_request_id: "req-1", amendment: { number: 2, effective_from: "2026-12-24" } }} />);
  expect(screen.getByText("Change 1 to a signed agreement, approved by its signer. Once signed, it takes effect Dec 24, 2026, or the day it's signed if that's later."))
    .toBeInTheDocument();
});


test("before any change, the form names the version the agreement was signed on, and that version isn't offered", async () => {
  routeGets(unamended(2));
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByText("Proposes stored text version 3, in place of version 2.")).toBeInTheDocument();
  cleanup();
  routeGets(unamended(3));
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByText("Store a newer text of this agreement before proposing a change.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Propose Change" })).not.toBeInTheDocument();
});

test("where the server would refuse a proposal, it says why in place of Propose", async () => {
  const why = "This agreement carries a fixed boarding term or a lease, which an amendment can't carry yet. Send a new agreement instead.";
  routeGets({ data: { ...unamended(1).data, may_propose: false, cannot_propose_because: why } });
  await open();
  expect(screen.getByText(why)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Propose a Change to Boarding agreement" })).not.toBeInTheDocument();
});

test("with no usable newer text, the stored texts can be checked again, and what was typed is kept", async () => {
  let texts = TEXTS;
  api.get.mockImplementation(url => url === RECORD_URL ? Promise.resolve(record(v1))
    : url === "/document-signatures/templates/tpl-1/texts" ? Promise.resolve(texts)
      : Promise.reject(new Error(`unexpected GET ${url}`)));
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  texts = { data: { versions: [{ ...TEXTS.data.versions[0], hash_verified: false }], latest_version: 3 } };
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByText("The newest stored text doesn't match its recorded hash, so it can't be proposed.")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check the Stored Texts Again" })); });
  expect(screen.getByText(/doesn't match its recorded hash/)).toBeInTheDocument();   // still not usable
  texts = { data: { versions: [{ id: "txt-1", version: 1, sha256: "a".repeat(64), hash_verified: true }], latest_version: 1 } };
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check the Stored Texts Again" })); });
  expect(screen.getByText("Store a newer text of this agreement before proposing a change.")).toBeInTheDocument();
  texts = TEXTS;
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Check the Stored Texts Again" })); });
  expect(screen.getByText(/Proposes stored text version 3/)).toBeInTheDocument();
  expect(screen.getByLabelText("Takes effect on")).toHaveValue("2026-12-24");
  expect(screen.getByLabelText("What changes for the signer")).toHaveValue("Board moves.");
});

test("an open panel reads its versions again when the list is read again; a closed one doesn't", async () => {
  let current = record(v1, approved);
  routeGets(() => current);
  const { onChanged, rerender } = await open({ refreshKey: 1 });
  expect(screen.getByText(/Approved, waiting for signature/)).toBeInTheDocument();
  current = record(v1, signedChange);
  await act(async () => { rerender(<AgreementAmendments request={signed} enabled onChanged={onChanged} refreshKey={2} />); });
  expect(screen.getByText(/Signed\. Takes effect Dec 28, 2026/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Void This Draft of change 1" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Hide Amendments: Boarding agreement" }));
  const reads = api.get.mock.calls.filter(([url]) => url === RECORD_URL).length;
  await act(async () => { rerender(<AgreementAmendments request={signed} enabled onChanged={onChanged} refreshKey={3} />); });
  expect(api.get.mock.calls.filter(([url]) => url === RECORD_URL)).toHaveLength(reads);
});


test("with no change yet, the signed agreement is listed with the version it was signed on", async () => {
  routeGets(unamended(2));
  await open();
  const items = within(screen.getByRole("list", { name: "Versions of Boarding agreement" })).getAllByRole("listitem");
  expect(items.map(item => item.textContent)).toEqual(["Signed agreementStored text version 2"]);
});

test("the form's earliest and first date is the server's day", async () => {
  routeGets({ data: { ...unamended(1).data, today: "2026-12-20" } });
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByLabelText("Takes effect on")).toHaveAttribute("min", "2026-12-20");
  expect(screen.getByLabelText("Takes effect on")).toHaveValue("2026-12-20");
});

test.each([
  ["voided", "Change 1 to a signed agreement. Lapsed: its draft was voided. The signed agreement stands."],
  ["declined", "Change 1 to a signed agreement. Lapsed: its draft was declined. The signed agreement stands."],
  ["expired", "Change 1 to a signed agreement. Lapsed: its draft expired unsigned. The signed agreement stands."],
])("an amendment's %s draft says it lapsed, and why", (status, said) => {
  render(<AgreementAmendments enabled request={{ id: "doc_req_2", display_name: "Boarding agreement", local_status: status,
    amends_request_id: "req-1", amendment: { number: 2, effective_from: "2026-12-24" } }} />);
  expect(screen.getByText(said)).toBeInTheDocument();
  expect(screen.queryByText(/approved by its signer/)).not.toBeInTheDocument();
});

test("a proposal whose date has passed says it can't be approved now", async () => {
  routeGets({ data: { ...record(v1, proposed).data, today: "2026-12-25" } });
  await open();
  expect(screen.getByText("Its date has passed. It would have taken effect Dec 24, 2026; it can't be approved now. "
    + "Withdraw it, then propose it again with a new date.")).toBeInTheDocument();
  expect(screen.queryByText(/Waiting for the signer's decision/)).not.toBeInTheDocument();
});

test("a refused withdrawal reads the versions again and still says why", async () => {
  let current = record(v1, proposed);
  routeGets(() => current);
  api.post.mockImplementation(() => {
    current = record(v1, { ...proposed, status: "withdrawn" });   // someone else withdrew it meanwhile
    return Promise.reject({ response: { status: 409, data: { detail: "This version can't be withdrawn now." } } });
  });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Withdraw change 1" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("This version can't be withdrawn now.");
  expect(screen.getByText("Withdrawn")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Withdraw change 1" })).not.toBeInTheDocument();
});

test("an older read landing late never replaces a newer one", async () => {
  const answers = [];
  api.get.mockImplementation(url => (url === RECORD_URL ? new Promise(resolve => answers.push(resolve))
    : Promise.reject(new Error(`unexpected GET ${url}`))));
  const onChanged = jest.fn();
  const { rerender } = render(<AgreementAmendments request={signed} enabled onChanged={onChanged} refreshKey={1} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Amendments: Boarding agreement" })); });
  await act(async () => { rerender(<AgreementAmendments request={signed} enabled onChanged={onChanged} refreshKey={2} />); });
  await act(async () => { answers[1](record(v1, { ...signedChange })); });
  await act(async () => { answers[0](record(v1, approved)); });
  expect(screen.getByText(/Signed\. Takes effect Dec 28, 2026/)).toBeInTheDocument();
  expect(screen.queryByText(/Approved, waiting for signature/)).not.toBeInTheDocument();
});

test("after a withdrawal, focus moves to what was done", async () => {
  let current = record(v1, proposed);
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...proposed, status: "withdrawn" }); return Promise.resolve({ data: {} }); });
  await open();
  screen.getByRole("button", { name: "Withdraw change 1" }).focus();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Withdraw change 1" })); });
  expect(screen.getByText("Change 1 was withdrawn.")).toHaveFocus();
});

test("after a proposal, focus moves to what was done", async () => {
  let current = record(v1);
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...proposed, text_version: 3 }); return Promise.resolve({ data: {} }); });
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
  screen.getByRole("button", { name: "Propose Change" }).focus();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(screen.getByText("Proposed. It waits for the signer's decision.")).toHaveFocus();
});

test("the open toggle's name carries its visible words", async () => {
  routeGets(record(v1));
  await open();
  expect(screen.getByRole("button", { name: "Hide Amendments: Boarding agreement" })).toHaveTextContent("Hide Amendments");
});

test("where the stored texts can't be read here, it says so in words", async () => {
  api.get.mockImplementation(url => (url === RECORD_URL ? Promise.resolve(record(v1))
    : Promise.reject({ response: { status: 404, data: { detail: "Not found" } } })));
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByRole("alert")).toHaveTextContent("The stored texts of this agreement can't be read here, so a change can't be proposed.");
});

test("a signed change that took effect on its proposed day gives that day once", async () => {
  routeGets(record(v1, { ...signedChange, effective_from_actual: "2026-12-24" }));
  await open();
  expect(screen.getByText(/Signed\. Takes effect Dec 24, 2026\./)).toBeInTheDocument();
  expect(screen.queryByText(/proposed for/)).not.toBeInTheDocument();
});

test("a proposal dated today still waits for the signer's decision", async () => {
  routeGets({ data: { ...record(v1, proposed).data, today: "2026-12-24" } });
  await open();
  expect(screen.getByText(/Waiting for the signer's decision\. Would take effect Dec 24, 2026/)).toBeInTheDocument();
  expect(screen.queryByText(/Its date has passed/)).not.toBeInTheDocument();
});

test("a failed read is cleared once a later read succeeds", async () => {
  let fail = true;
  api.get.mockImplementation(url => (url === RECORD_URL
    ? (fail ? Promise.reject({ response: { status: 503 } }) : Promise.resolve(record(v1, proposed)))
    : Promise.reject(new Error(`unexpected GET ${url}`))));
  const { onChanged, rerender } = await open({ refreshKey: 1 });
  expect(screen.getByRole("alert")).toHaveTextContent("Amendments couldn't be loaded. Try again.");
  fail = false;
  await act(async () => { rerender(<AgreementAmendments request={signed} enabled onChanged={onChanged} refreshKey={2} />); });
  expect(screen.getByText(/Waiting for the signer's decision/)).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a proposal refused for an older text reads the stored texts again, keeping what was typed", async () => {
  let texts = TEXTS;
  api.get.mockImplementation(url => (url === RECORD_URL ? Promise.resolve(record(v1))
    : url === "/document-signatures/templates/tpl-1/texts" ? Promise.resolve(texts)
      : Promise.reject(new Error(`unexpected GET ${url}`))));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "text_not_current",
    message: "The newest stored text of this agreement is version 4. Propose that one." } } } })
    .mockResolvedValueOnce({ data: {} });
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
  texts = { data: { versions: [{ id: "txt-4", version: 4, sha256: "d".repeat(64), hash_verified: true }, ...TEXTS.data.versions],
    latest_version: 4 } };   // another manager stored version 4 meanwhile
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("The newest stored text of this agreement is version 4. Propose that one.");
  expect(screen.getByText(/Proposes stored text version 4/)).toBeInTheDocument();
  expect(screen.getByLabelText("What changes for the signer")).toHaveValue("Board moves.");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(api.post).toHaveBeenLastCalledWith(RECORD_URL, expect.objectContaining({ text_version_id: "txt-4", effective_from: "2026-12-24" }));
});


const textsReads = () => api.get.mock.calls.filter(([url]) => url === "/document-signatures/templates/tpl-1/texts").length;

async function typedForm() {
  await act(async () => { fireEvent.click(proposeButton()); });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes for the signer"), { target: { value: "Board moves." } });
}

test("a refusal not about the text keeps the text proposed and doesn't read the texts again", async () => {
  routeGets(record(v1));
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: "Choose a day from today on." } } });
  await open();
  await typedForm();
  const before = textsReads();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Choose a day from today on.");
  expect(textsReads()).toBe(before);
  expect(screen.getByText(/Proposes stored text version 3/)).toBeInTheDocument();
});

test("a text refusal whose texts can't be read again says both", async () => {
  let textsFail = false;
  api.get.mockImplementation(url => (url === RECORD_URL ? Promise.resolve(record(v1))
    : url === "/document-signatures/templates/tpl-1/texts"
      ? (textsFail ? Promise.reject({ response: { status: 503 } }) : Promise.resolve(TEXTS))
      : Promise.reject(new Error(`unexpected GET ${url}`))));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "text_not_current",
    message: "That is not the text you reviewed. Reload it and propose again." } } } });
  await open();
  await typedForm();
  textsFail = true;
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent("That is not the text you reviewed. Reload it and propose again.");
  expect(alert).toHaveTextContent("The stored texts couldn't be loaded. Try again.");
});

test("reopening the panel clears an earlier failed read", async () => {
  let answer = () => Promise.reject({ response: { status: 503 } });
  api.get.mockImplementation(url => (url === RECORD_URL ? answer() : Promise.reject(new Error(`unexpected GET ${url}`))));
  await open();
  expect(screen.getByRole("alert")).toHaveTextContent("Amendments couldn't be loaded. Try again.");
  fireEvent.click(screen.getByRole("button", { name: "Hide Amendments: Boarding agreement" }));
  answer = () => new Promise(() => {});
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Amendments: Boarding agreement" })); });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a change the signer wasn't told of in the app says so", async () => {
  const waiting = { ...proposed };
  routeGets({ data: { ...record(v1, waiting).data, pending: { ...waiting, signer_told: false } } });
  await open();
  expect(screen.getByText("The signer wasn't told in the app. Tell them another way, or withdraw it and propose again."))
    .toBeInTheDocument();
});

test("a change the signer was told of says nothing more", async () => {
  const waiting = { ...proposed };
  routeGets({ data: { ...record(v1, waiting).data, pending: { ...waiting, signer_told: true } } });
  await open();
  expect(screen.queryByText(/wasn't told in the app/)).not.toBeInTheDocument();
});

// #2002, the lead's review (7725388228): the staff read says whether the signer can still open a waiting change.
const CANT_OPEN = "The signer can no longer open My Documents in this barn, so they can't approve this change. "
  + "Withdraw it.";

test("a waiting change the signer can no longer open says to withdraw it", async () => {
  const waiting = { ...proposed };
  routeGets({ data: { ...record(v1, waiting).data, pending: { ...waiting, signer_told: true, signer_can_open: false } } });
  await open();
  expect(screen.getByText(CANT_OPEN)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Withdraw change 1" })).toBeInTheDocument();
});

test.each([[true], [null], [undefined]])("a waiting change whose signer reads as %s says nothing of it", async (can) => {
  const waiting = { ...proposed };
  routeGets({ data: { ...record(v1, waiting).data, pending: { ...waiting, signer_told: true, signer_can_open: can } } });
  await open();
  expect(screen.queryByText(/can no longer open My Documents/)).not.toBeInTheDocument();
});

// #2002's point 4: when the signer can no longer open it, the panel gives only the answer that works.
test("a waiting change its signer can't open offers only withdrawing it", async () => {
  const waiting = { ...proposed };
  routeGets({ data: { ...record(v1, waiting).data, today: "2026-12-25",
    pending: { ...waiting, signer_told: false, signer_can_open: false } } });
  await open();
  expect(screen.getByText(CANT_OPEN)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Withdraw change 1" })).toBeInTheDocument();
  expect(screen.queryByText(/propose it again/)).not.toBeInTheDocument();
  expect(screen.queryByText(/to propose another/)).not.toBeInTheDocument();
  expect(screen.queryByText(/wasn't told in the app/)).not.toBeInTheDocument();
  expect(screen.getByText(/It would have taken effect Dec 24, 2026; it can't be approved now\./)).toBeInTheDocument();
});

// The lead's review of #2009: the first change is change 1 on screen; paths keep the number stored.
test("the screens number changes from 1, and keep the stored number in paths", async () => {
  routeGets(record(v1, approved));
  api.post.mockResolvedValue({ data: {} });
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Void This Draft of change 1" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/void-draft");
  expect(screen.getByText("The draft of change 1 was voided.")).toBeInTheDocument();
});

// The lead's acceptance of #2012, for C3: the staff panel keeps what changes' line breaks, as the cover page and the
// signer's screen do.
test("what changes keeps its line breaks on the staff panel", async () => {
  routeGets(record(v1, { ...proposed, effects: "Board moves to the 5th.\nTurnout is unchanged." }));
  await open();
  const shown = screen.getByText((_, el) => el?.tagName === "P"
    && el.textContent === "What changes: Board moves to the 5th.\nTurnout is unchanged.");
  expect(shown).toHaveClass("whitespace-pre-wrap");
});

// PR C2b: a minor's agreement is decided by any one of its verified guardians (the staff read's by_guardians).
const guardianRecord = (...versions) => ({ data: { ...record(...versions).data, by_guardians: true } });

test("a minor's agreement says a guardian decides, never the signer", async () => {
  const waiting = { ...proposed };
  const versions = guardianRecord(v1, waiting, { ...proposed, number: 3, status: "declined" }).data;
  routeGets({ data: { ...versions, pending: { ...waiting, signer_told: false, signer_can_open: true } } });
  await open();
  expect(screen.getByText(/^Waiting for a guardian's decision\./)).toBeInTheDocument();
  expect(screen.getByText("Declined by a guardian")).toBeInTheDocument();
  expect(screen.getByText("Not every guardian who decides was told in the app. Tell them another way, or withdraw it and propose again."))
    .toBeInTheDocument();
  expect(screen.queryByText(/signer/)).not.toBeInTheDocument();
  cleanup();
  routeGets({ data: { ...versions, pending: { ...waiting, signer_told: true, signer_can_open: false } } });
  await open();
  // The owner's Q2 (7804555541): every verified guardian decides as a parent, whatever their role here, so only the
  // guardian check and an account that can sign in here leave none (CodeRabbit on #2095).
  expect(screen.getByText("None of the child's guardians passes the guardian check with an account that can sign in "
    + "here now, so none can approve this change. Withdraw it.")).toBeInTheDocument();
  expect(screen.queryByText(/signer/)).not.toBeInTheDocument();
});

test("a minor's agreement says a change waits for a guardian, and proposing one says so", async () => {
  routeGets(guardianRecord(v1, { ...proposed }));
  await open();
  expect(screen.getByText("A change waits for a guardian's decision. Withdraw it to propose another.")).toBeInTheDocument();
  cleanup();
  routeGets(guardianRecord(v1));
  await open();
  await act(async () => { fireEvent.click(proposeButton()); });
  expect(screen.getByLabelText("What changes, for the guardians")).toBeInTheDocument();
  routeGets(guardianRecord(v1, { ...proposed }));
  api.post.mockResolvedValue({ data: {} });
  fireEvent.change(screen.getByLabelText("Takes effect on"), { target: { value: "2026-12-24" } });
  fireEvent.change(screen.getByLabelText("What changes, for the guardians"), { target: { value: "Board moves." } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Propose Change" })); });
  expect(screen.getByText("Proposed. It waits for a guardian's decision.")).toBeInTheDocument();
});

test("a minor's amendment draft says a guardian approved it, and lapses once declined, by whoever declined it", () => {
  const draft = { id: "doc_req_2", display_name: "Boarding agreement", local_status: "draft", amends_request_id: "req-1",
    signer_roles: ["guardian", "subject", "facility_countersigner"], amendment: { number: 2, effective_from: "2026-12-24" } };
  render(<AgreementAmendments enabled request={draft} />);
  expect(screen.getByText("Change 1 to a signed agreement, approved by a guardian. Once signed, it takes effect Dec 24, 2026, or the day it's signed if that's later."))
    .toBeInTheDocument();
  cleanup();
  render(<AgreementAmendments enabled request={{ ...draft, local_status: "declined" }} />);
  expect(screen.getByText("Change 1 to a signed agreement. Lapsed: its draft was declined. The signed agreement stands."))
    .toBeInTheDocument();
});

// A minor's trainer agreement names no guardian among its signers, yet its guardians decide its changes: the draft
// reads who decided from the amendment it records (CodeRabbit 4971749839).
test("a draft its guardians decided says so, whatever roles the request stored", () => {
  const draft = { id: "doc_req_2", display_name: "Trainer agreement", local_status: "draft", amends_request_id: "req-1",
    signer_roles: ["subject", "facility_countersigner"],
    amendment: { number: 2, effective_from: "2026-12-24", decided_by: "guardians" } };
  render(<AgreementAmendments enabled request={draft} />);
  expect(screen.getByText("Change 1 to a signed agreement, approved by a guardian. Once signed, it takes effect Dec 24, 2026, or the day it's signed if that's later."))
    .toBeInTheDocument();
  cleanup();
  render(<AgreementAmendments enabled request={{ ...draft, local_status: "declined" }} />);
  expect(screen.getByText("Change 1 to a signed agreement. Lapsed: its draft was declined. The signed agreement stands."))
    .toBeInTheDocument();
  cleanup();
  // An adult's draft records its signer as the decider, even had its request stored a guardian role.
  render(<AgreementAmendments enabled request={{ ...draft, signer_roles: ["guardian", "subject"],
    amendment: { ...draft.amendment, decided_by: "signer" } }} />);
  expect(screen.getByText(/approved by its signer/)).toBeInTheDocument();
});

// FF-30-R006: a signed change waits for its signed copy to be checked (the read's `held`), and says so.
test("a signed change still being checked says so, offers no void, and says when another can be proposed", async () => {
  routeGets(record(v1, { ...approved, held: "checking" }));
  await open();
  const item = within(screen.getByRole("list", { name: "Versions of Boarding agreement" })).getAllByRole("listitem")[1];
  expect(item).toHaveTextContent("Checking the signed copy. Once its signed copy is checked, it takes effect Dec 24, 2026, "
    + "or the day it was signed if that's later.");
  expect(item).not.toHaveTextContent("waiting for signature");
  expect(screen.queryByRole("button", { name: /^Void/ })).not.toBeInTheDocument();
  expect(screen.getByText("A change can be proposed once this one's signed copy is checked.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Propose/ })).not.toBeInTheDocument();
});

test("a signed change whose copy could not be checked says so with no date, and staff can void its draft", async () => {
  let current = record(v1, { ...approved, held: "not_checked" });
  routeGets(() => current);
  api.post.mockImplementation(() => { current = record(v1, { ...lapsed("voided"), held: null }); return Promise.resolve({ data: {} }); });
  await open();
  const item = () => within(screen.getByRole("list", { name: "Versions of Boarding agreement" })).getAllByRole("listitem")[1];
  expect(item()).toHaveTextContent("Signed copy could not be checked. Ask EquineSync support.");
  expect(item()).not.toHaveTextContent(/takes effect/i);
  expect(screen.getByText("To propose another change, void this one's draft.")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Void This Draft of change 1" })); });
  expect(api.post).toHaveBeenCalledWith("/document-signatures/requests/req-1/amendments/2/void-draft");
  expect(screen.getByText("The draft of change 1 was voided.")).toBeInTheDocument();
  expect(item()).toHaveTextContent("Lapsed: its draft was voided");
  expect(proposeButton()).toBeInTheDocument();
});

// FF-30-R006: a change is never voided under a further one, so staff end that one first: its panel stays on a change
// DocuSign reported an unknown status for, which reads "provider_attention".
const unknownStatus = { ...signed, amends_request_id: "req-0", local_status: "provider_attention", status: "provider_attention" };

test.each([
  ["proposed", proposed, "Withdraw change 1", "withdraw"],
  ["approved", approved, "Void This Draft of change 1", "void-draft"],
])("a change DocuSign reported an unknown status for still offers to end its %s further change", async (_, further, name, path) => {
  routeGets(record(v1, further));
  api.post.mockResolvedValue({ data: {} });
  await open({ request: unknownStatus });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
  expect(api.post).toHaveBeenCalledWith(`/document-signatures/requests/req-1/amendments/2/${path}`);
});

test("a change that was never signed, with an unknown status, says only that it can't be amended", async () => {
  const only = "Only a signed agreement can be amended.";
  routeGets({ data: { ...unamended(1).data, may_propose: false, cannot_propose_because: only } });
  await open({ request: unknownStatus });
  expect(screen.getByText(only)).toBeInTheDocument();
  expect(screen.queryByText(/Signed agreement/)).not.toBeInTheDocument();
  expect(screen.queryByRole("list")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button").map(button => button.textContent)).toEqual(["Hide Amendments"]);
});

test("an agreement that isn't a change shows no panel while its status is unknown", () => {
  const { container } = render(<AgreementAmendments enabled request={{ ...unknownStatus, amends_request_id: undefined }} />);
  expect(container).toBeEmptyDOMElement();
});

test("a server that says nothing of held copies reads as before", async () => {
  routeGets(record(v1, approved));
  await open();
  expect(screen.getByText("Approved, waiting for signature. Takes effect Dec 24, 2026, or the day it's signed if that's later."))
    .toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Void This Draft of change 1" })).toHaveTextContent("Void This Draft");
});
