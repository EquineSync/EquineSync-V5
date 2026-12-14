// FF-30-R009 PR B: a change proposed to an agreement this person signed, on My Documents. They read both texts, the
// changed lines, what changes and when, and approve or decline against the exact terms they were shown. Signing is
// presented as live only when sending is (FD-2026-09-20-21).
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn() } };
});
import { api } from "../lib/api";
import AmendmentDecision from "./AmendmentDecision";

const doc = { id: "req-1", kind: "document_request", display_name: "Boarding agreement", amendment_waiting: { number: 2 } };
const URL = "/owner-portal/documents/req-1/amendment";
const PROPOSAL = {
  agreement_id: "agr-1", request_id: "req-1", number: 2, signing_live: false,
  effective_from: "2026-12-24", effective_from_actual: null,
  effects: "Board moves from the 1st to the 5th of each month.", terms_hash: "h".repeat(64),
  before: { version: 1, version_id: "txt-1", sha256: "a".repeat(64), text: "1. Board is due on the 1st.\n2. Turnout as posted.\n" },
  after: { version: 2, version_id: "txt-2", sha256: "b".repeat(64), text: "1. Board is due on the 5th.\n2. Turnout as posted.\n" },
  changed_lines: [{ removed: "1. Board is due on the 1st.", added: "1. Board is due on the 5th." }],
};

async function review(proposal = PROPOSAL) {
  api.get.mockResolvedValue({ data: proposal });
  const onDecided = jest.fn(() => Promise.resolve());
  render(<AmendmentDecision doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the proposed change: Boarding agreement" })); });
  return { onDecided };
}

beforeEach(() => jest.clearAllMocks());

test("nothing shows unless a change waits for this person", () => {
  const { container } = render(<AmendmentDecision doc={{ ...doc, amendment_waiting: undefined }} />);
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalled();
});

test("the change says what changes, when, the changed lines and both texts", async () => {
  await review();
  expect(api.get).toHaveBeenCalledWith(URL);
  expect(screen.getByText("A change to this agreement is proposed")).toBeInTheDocument();
  expect(screen.getByText("Board moves from the 1st to the 5th of each month.")).toBeInTheDocument();
  expect(screen.getByText("It would take effect Dec 24, 2026, or the day you sign the updated agreement if that's later.")).toBeInTheDocument();
  const lines = screen.getByRole("list", { name: "Lines that change" });
  expect(within(lines).getByText("Removed: 1. Board is due on the 1st.")).toBeInTheDocument();
  expect(within(lines).getByText("Added: 1. Board is due on the 5th.")).toBeInTheDocument();
  expect(screen.getByText("The text you signed (version 1)")).toBeInTheDocument();
  expect(screen.getByText("The proposed text (version 2)")).toBeInTheDocument();
});

test("texts too long to compare line by line are shown whole, and it says so", async () => {
  await review({ ...PROPOSAL, changed_lines: null });
  expect(screen.getByText("These texts are too long to compare line by line. Read both in full below.")).toBeInTheDocument();
});

test("approving sends the terms shown, says nothing changes until it's signed, and reads the list again", async () => {
  api.post.mockResolvedValue({ data: { accepted: true, new_request_id: "doc_req_2" } });
  const { onDecided } = await review();
  expect(screen.getByText(/Nothing changes until you sign the updated agreement\./)).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the change" })); });
  expect(api.post).toHaveBeenCalledWith(`${URL}/2/decision`, { accept: true, terms_hash: "h".repeat(64) });
  expect(onDecided).toHaveBeenCalled();
});

test("declining sends the decision with the terms shown", async () => {
  api.post.mockResolvedValue({ data: { accepted: false } });
  const { onDecided } = await review();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the change" })); });
  expect(api.post).toHaveBeenCalledWith(`${URL}/2/decision`, { accept: false, terms_hash: "h".repeat(64) });
  expect(onDecided).toHaveBeenCalled();
});

test("signing is presented as live only when sending is", async () => {
  await review();
  expect(screen.queryByText(/by email/)).not.toBeInTheDocument();
  expect(screen.getByText(/Signing isn't set up here yet: the barn will tell you how it will be signed\./)).toBeInTheDocument();
});

test("with sending live, the barn sends the updated agreement to sign by email", async () => {
  await review({ ...PROPOSAL, signing_live: true });
  expect(screen.getByText(/The barn will send you the updated agreement to sign by email\./)).toBeInTheDocument();
  expect(screen.queryByText(/isn't set up here yet/)).not.toBeInTheDocument();
});

test("a decision the server refuses says why in its words, and the list is read again", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "These are not the terms on record. Reload them and decide again." } } });
  const { onDecided } = await review();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("These are not the terms on record. Reload them and decide again.");
  expect(onDecided).toHaveBeenCalled();
});

test("a change no longer waiting reads as not available", async () => {
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Nothing is waiting for your decision." } } });
  render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the proposed change: Boarding agreement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Nothing is waiting for your decision.");
});
