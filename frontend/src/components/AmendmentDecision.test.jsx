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
import { toast } from "sonner";
import AmendmentDecision from "./AmendmentDecision";

const doc = { id: "req-1", kind: "document_request", display_name: "Boarding agreement", amendment_waiting: { number: 2 } };
const URL = "/owner-portal/documents/req-1/amendment";
const PROPOSAL = {
  agreement_id: "agr-1", request_id: "req-1", number: 2, signing_live: false, approvable: true,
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
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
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
  expect(screen.getByText("The Text You Signed (Version 1)")).toBeInTheDocument();
  expect(screen.getByText("The Proposed Text (Version 2)")).toBeInTheDocument();
});

test("texts that can't be compared line by line here are shown whole, and it says so", async () => {
  // The read sends no list for texts too long to compare, or with more changed lines than it lists: never a cut list.
  await review({ ...PROPOSAL, changed_lines: null });
  expect(screen.getByText("These texts are too long, or differ in more than 400 lines, to compare line by line here. "
    + "Read both in full below.")).toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Lines that change" })).not.toBeInTheDocument();
});

test("approving sends the terms shown, says nothing changes until it's signed, and reads the list again", async () => {
  api.post.mockResolvedValue({ data: { accepted: true, new_request_id: "doc_req_2" } });
  const { onDecided } = await review();
  expect(screen.getByText(/Nothing changes until you sign the updated agreement\./)).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(api.post).toHaveBeenCalledWith(`${URL}/2/decision`, { accept: true, terms_hash: "h".repeat(64) });
  expect(onDecided).toHaveBeenCalled();
});

test("declining sends the decision with the terms shown", async () => {
  api.post.mockResolvedValue({ data: { accepted: false } });
  const { onDecided } = await review();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the Change" })); });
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
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("These are not the terms on record. Reload them and decide again.");
  expect(onDecided).toHaveBeenCalled();
});

test("a change no longer waiting reads as not available", async () => {
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Nothing is waiting for your decision." } } });
  render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Nothing is waiting for your decision.");
});


test.each([
  [true, "Approve the Change", "You approved this change. Nothing changes until you sign the updated agreement."],
  [false, "Decline the Change", "You declined this change. Your signed agreement stays as it is."],
])("a saved decision (accept %s) stays shown without buttons, even once the list no longer has it, and takes focus",
  async (accept, button, outcome) => {
    api.post.mockResolvedValue({ data: { accepted: accept } });
    api.get.mockResolvedValue({ data: PROPOSAL });
    const onDecided = jest.fn(() => Promise.resolve());
    const { rerender } = render(<AmendmentDecision doc={doc} onDecided={onDecided} />);
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
    screen.getByRole("button", { name: button }).focus();
    await act(async () => { fireEvent.click(screen.getByRole("button", { name: button })); });
    // The list read after it failed (the document still says a change waits): the decision is still shown as made.
    expect(screen.getByText(outcome)).toHaveFocus();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(onDecided).toHaveBeenCalled();
    rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: undefined }} onDecided={onDecided} />);
    expect(screen.getByText(outcome)).toBeInTheDocument();
  });

test("focus stays where the person moved it while the decision was saving", async () => {
  let saved;
  api.post.mockReturnValue(new Promise(resolve => { saved = resolve; }));
  api.get.mockResolvedValue({ data: PROPOSAL });
  render(<><button type="button">Elsewhere</button><AmendmentDecision doc={doc} onDecided={jest.fn()} /></>);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
  fireEvent.click(screen.getByRole("button", { name: "Approve the Change" }));
  screen.getByRole("button", { name: "Elsewhere" }).focus();
  await act(async () => { saved({ data: { accepted: true } }); });
  expect(screen.getByText(/You approved this change\./)).not.toHaveFocus();
  expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
});

test("a polite status says the change is loading, then that it's shown, and holds none of the texts", async () => {
  let read;
  api.get.mockReturnValue(new Promise(resolve => { read = resolve; }));
  render(<AmendmentDecision doc={doc} />);
  const status = screen.getByRole("status");
  expect(status).toBeEmptyDOMElement();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
  expect(status).toHaveTextContent("Loading the proposed change…");
  await act(async () => { read({ data: PROPOSAL }); });
  expect(status).toHaveTextContent("The proposed change is shown below.");
  expect(status).not.toHaveTextContent("Board");
});

test("a decision the server refuses can be tried again", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValueOnce({ data: { accepted: true } });
  await review();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Your decision couldn't be saved. Try again.");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByText(/You approved this change\./)).toBeInTheDocument();
});


const OPEN = "Review the Proposed Change: Boarding agreement";
const NOTHING_WAITING = { response: { status: 404, data: { detail: "Nothing is waiting for your decision." } } };
const NOT_WAITING = { response: { status: 409, data: { detail: "This version is not waiting for a decision." } } };

test("a refusal for a change replaced meanwhile shows the newest one, and the next decision is on it", async () => {
  const newer = { ...PROPOSAL, number: 3, effects: "Turnout moves to the north field.", terms_hash: "k".repeat(64) };
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: newer });
  api.post.mockRejectedValueOnce(NOT_WAITING).mockResolvedValueOnce({ data: { accepted: true } });
  render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("The change you were deciding on was replaced. The newest proposed change is shown below.");
  expect(screen.getByText("Turnout moves to the north field.")).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(api.post).toHaveBeenLastCalledWith(`${URL}/3/decision`, { accept: true, terms_hash: "k".repeat(64) });
});

test("a refusal for a change no longer waiting keeps a plain message, even once the list no longer has it", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockRejectedValue(NOTHING_WAITING);
  api.post.mockRejectedValueOnce(NOT_WAITING);
  const onDecided = jest.fn(() => Promise.resolve());
  const { rerender } = render(<AmendmentDecision doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  screen.getByRole("button", { name: "Approve the Change" }).focus();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  const gone = screen.getByText("This change is no longer waiting for your decision.");
  expect(gone).toHaveFocus();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(onDecided).toHaveBeenCalled();
  rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: undefined }} onDecided={onDecided} />);
  expect(screen.getByText("This change is no longer waiting for your decision.")).toBeInTheDocument();
});

test("a change whose date has passed can't be approved, but can be declined", async () => {
  // agreement_lifecycle.decide refuses only an approval past the date; a decline is still taken.
  api.post.mockResolvedValue({ data: { accepted: false } });
  await review({ ...PROPOSAL, approvable: false });
  expect(screen.getByText("This change can no longer be approved: its date has passed. You can decline it; your signed "
    + "agreement stands.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve the Change" })).not.toBeInTheDocument();
  // Only the note and Decline: nothing says when it would take effect, or what approving does.
  expect(screen.queryByText(/It would take effect/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Approving doesn't change your agreement yet/)).not.toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the Change" })); });
  expect(api.post).toHaveBeenCalledWith(`${URL}/2/decision`, { accept: false, terms_hash: "h".repeat(64) });
  expect(screen.getByText("You declined this change. Your signed agreement stays as it is.")).toBeInTheDocument();
});

test("reopening reads the change again, and shows nothing old meanwhile", async () => {
  let reread;
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockReturnValueOnce(new Promise(resolve => { reread = resolve; }));
  render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  fireEvent.click(screen.getByRole("button", { name: "Hide the Proposed Change: Boarding agreement" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  expect(screen.queryByRole("button", { name: "Approve the Change" })).not.toBeInTheDocument();
  await act(async () => { reread({ data: PROPOSAL }); });
  expect(screen.getByRole("button", { name: "Approve the Change" })).toBeInTheDocument();
});

test("an older read landing late never replaces a newer one", async () => {
  const answers = [];
  api.get.mockImplementation(() => new Promise(resolve => answers.push(resolve)));
  render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  fireEvent.click(screen.getByRole("button", { name: "Hide the Proposed Change: Boarding agreement" }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { answers[1]({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } }); });
  await act(async () => { answers[0]({ data: PROPOSAL }); });
  expect(screen.getByText("The newer change.")).toBeInTheDocument();
  expect(screen.queryByText("Board moves from the 1st to the 5th of each month.")).not.toBeInTheDocument();
});

test("when the list says another change waits, an open card reads it again", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } });
  const { rerender } = render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} />); });
  expect(screen.getByText("The newer change.")).toBeInTheDocument();
});

test("the open toggle's name carries its visible words", async () => {
  await review();
  expect(screen.getByRole("button", { name: "Hide the Proposed Change: Boarding agreement" }))
    .toHaveTextContent("Hide the Proposed Change");
});

test.each([
  [true, "Approved. The barn will send you the updated agreement to sign by email."],
  [false, "Approved. The barn will tell you how the updated agreement will be signed."],
])("the approval's confirmation follows whether signing is live (%s)", async (live, said) => {
  api.post.mockResolvedValue({ data: { accepted: true } });
  await review({ ...PROPOSAL, signing_live: live });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(toast.success).toHaveBeenCalledWith(said);
});

test("closing while the change loads stops saying it's loading", async () => {
  api.get.mockReturnValue(new Promise(() => {}));
  render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  expect(screen.getByRole("status")).toHaveTextContent("Loading the proposed change…");
  fireEvent.click(screen.getByRole("button", { name: "Hide the Proposed Change: Boarding agreement" }));
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

test("a kept outcome gives way when the list names a different change", async () => {
  api.post.mockResolvedValue({ data: { accepted: false } });
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } });
  const onDecided = jest.fn(() => Promise.resolve());
  const { rerender } = render(<AmendmentDecision doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the Change" })); });
  expect(screen.getByText("You declined this change. Your signed agreement stays as it is.")).toBeInTheDocument();
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} onDecided={onDecided} />); });
  expect(screen.queryByText(/You declined this change/)).not.toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  expect(screen.getByText("The newer change.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Approve the Change" })).toBeInTheDocument();
});

test("when the list names another change and reading it fails, nothing old is offered and it can be read again", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockRejectedValueOnce({ response: { status: 503 } })
    .mockResolvedValue({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } });
  const { rerender } = render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} />); });
  expect(screen.queryByRole("button", { name: "Approve the Change" })).not.toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("The proposed change couldn't be loaded. Try again.");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Load the Proposed Change Again" })); });
  expect(screen.getByText("The newer change.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("when the list names another change while the first read is pending, the newer one is shown", async () => {
  let first;
  api.get.mockReturnValueOnce(new Promise(resolve => { first = resolve; }))
    .mockResolvedValue({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } });
  const { rerender } = render(<AmendmentDecision doc={doc} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} />); });
  await act(async () => { first({ data: PROPOSAL }); });
  expect(screen.getByText("The newer change.")).toBeInTheDocument();
  expect(screen.queryByText("Board moves from the 1st to the 5th of each month.")).not.toBeInTheDocument();
});

test("an approval refused because the date passed meanwhile says so in its own words", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, approvable: false } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This proposal's effective date has passed; propose it again with a new date." } } });
  render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("This change can no longer be approved: its date has passed.");
  expect(screen.getByRole("alert")).not.toHaveTextContent(/propose it again/);
  expect(screen.queryByRole("button", { name: "Approve the Change" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Decline the Change" })).toBeInTheDocument();
});

test("when a kept outcome gives way, focus moves to the card's review", async () => {
  api.post.mockResolvedValue({ data: { accepted: false } });
  api.get.mockResolvedValue({ data: PROPOSAL });
  const { rerender } = render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  screen.getByRole("button", { name: "Decline the Change" }).focus();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the Change" })); });
  expect(screen.getByText(/You declined this change/)).toHaveFocus();
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} onDecided={jest.fn()} />); });
  expect(screen.getByRole("button", { name: OPEN })).toHaveFocus();
});

// The lead's review of #2009, point 2: what changes keeps its line breaks on the signer's screen, as on the cover page.
test("what changes keeps its line breaks", async () => {
  api.get.mockResolvedValue({ data: { ...PROPOSAL, effects: "Board moves to the 5th.\nTurnout is unchanged." } });
  render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  const shown = screen.getByText((_, el) => el?.tagName === "P" && el.textContent === "Board moves to the 5th.\nTurnout is unchanged.");
  expect(shown).toHaveClass("whitespace-pre-wrap");
});

// #2002's carried item: the Approve button goes once the date has passed, and focus with it.
test("an approval refused for its date keeps focus on the card, on Decline", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, approvable: false } });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "This proposal's effective date has passed; propose it again with a new date." } } });
  render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  screen.getByRole("button", { name: "Approve the Change" }).focus();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByRole("button", { name: "Decline the Change" })).toHaveFocus();
});

test("an approval refused for its date leaves focus alone if the person moved it", async () => {
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, approvable: false } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  render(<><button type="button">Elsewhere</button><AmendmentDecision doc={doc} onDecided={jest.fn()} /></>);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: OPEN })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  screen.getByRole("button", { name: "Elsewhere" }).focus();
  await act(async () => { refuse({ response: { status: 409, data: { detail: "date passed" } } }); });
  expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
});

// --- The C3 follow-up: CodeRabbit's findings on #2068 ------------------------------------------------------------------

test("an approval refused for its date leaves focus on a control the person moved to in the card", async () => {
  // CodeRabbit (4942951938): only focus lost with the removed Approve moves to Decline.
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, approvable: false } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  render(<AmendmentDecision doc={doc} onDecided={jest.fn()} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  const toggle = screen.getByRole("button", { name: "Hide the Proposed Change: Boarding agreement" });
  act(() => { toggle.focus(); });
  await act(async () => { refuse({ response: { status: 409, data: { detail: "date passed" } } }); });
  expect(toggle).toHaveFocus();
});

test("a decision answered after the list names a newer change gives way to it", async () => {
  // CodeRabbit (4942951946): the outcome is reconciled when it is set, not only when the list changes.
  let answer;
  api.post.mockReturnValueOnce(new Promise(resolve => { answer = resolve; }));
  api.get.mockResolvedValueOnce({ data: PROPOSAL }).mockResolvedValue({ data: { ...PROPOSAL, number: 3, effects: "The newer change." } });
  const onDecided = jest.fn(() => Promise.resolve());
  const { rerender } = render(<AmendmentDecision doc={doc} onDecided={onDecided} />);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review the Proposed Change: Boarding agreement" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Decline the Change" })); });
  await act(async () => { rerender(<AmendmentDecision doc={{ ...doc, amendment_waiting: { number: 3 } }} onDecided={onDecided} />); });
  // The person moved focus to a control in the card meanwhile; the outcome takes it with it, then gives it to Review
  // (CodeRabbit on #2077).
  act(() => { screen.getByRole("button", { name: /Hide the Proposed Change/ }).focus(); });
  await act(async () => { answer({ data: { accepted: false } }); });
  expect(screen.queryByText(/You declined this change/)).not.toBeInTheDocument();
  const review = screen.getByRole("button", { name: /Review the Proposed Change|Hide the Proposed Change/ });
  expect(review).toBeInTheDocument();
  expect(review).toHaveFocus();
});

// PR C2b: a minor's agreement is decided by any one of its verified guardians, never the minor (the read's by_guardian).
const GUARDIAN = { ...PROPOSAL, by_guardian: true };

test("a guardian reads that any of the child's guardians may decide, and that a guardian signs", async () => {
  await review(GUARDIAN);
  expect(screen.getByText("Any of the child's guardians may decide this change, and the first decision counts.")).toBeInTheDocument();
  expect(screen.getByText("It would take effect Dec 24, 2026, or the day a guardian signs the updated agreement if that's later.")).toBeInTheDocument();
  expect(screen.getByText("The Text Signed (Version 1)")).toBeInTheDocument();
  expect(screen.getByText(/Nothing changes until a guardian signs the updated agreement\./)).toBeInTheDocument();
  expect(screen.queryByText(/you sign/i)).not.toBeInTheDocument();
});

test("with sending live, a guardian reads that each guardian is sent it and the first signature counts", async () => {
  await review({ ...GUARDIAN, signing_live: true });
  expect(screen.getByText(/The barn will send each guardian the updated agreement to sign by email; the first signature counts\./)).toBeInTheDocument();
  api.post.mockResolvedValue({ data: { accepted: true } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(toast.success).toHaveBeenCalledWith("Approved. The barn will send each guardian the updated agreement to sign by email.");
});

test.each([
  [true, "Approve the Change", "You approved this change. Nothing changes until a guardian signs the updated agreement."],
  [false, "Decline the Change", "You declined this change. The signed agreement stays as it is."],
])("a guardian's saved decision (accept %s) is said in a guardian's words", async (accept, button, outcome) => {
  api.post.mockResolvedValue({ data: { accepted: accept } });
  await review(GUARDIAN);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: button })); });
  expect(screen.getByText(outcome)).toBeInTheDocument();
});

test("a guardian whose change another guardian decided first is told so", async () => {
  await review(GUARDIAN);
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "This version is not waiting for a decision." } } });
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: "Nothing is waiting for your decision." } } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Approve the Change" })); });
  expect(screen.getByText("This change is no longer waiting for your decision. Another of the child's guardians may have decided it."))
    .toBeInTheDocument();
});

test("a guardian whose change's date passed reads that the signed agreement stands", async () => {
  await review({ ...GUARDIAN, approvable: false });
  expect(screen.getByText("This change can no longer be approved: its date has passed. You can decline it; the signed agreement stands."))
    .toBeInTheDocument();
});
