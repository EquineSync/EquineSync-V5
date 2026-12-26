// FF-30-R002 PR B (COMMS_FEATURES=acknowledgement_receipts): an acknowledgement offered in the app is read, then
// accepted or refused, naming the exact text version and hash read. It says in words where it stands, and never that it
// was signed or is a legal signature.
import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: value => `date(${value})` }));
import { api } from "../lib/api";
import OwnerDocuments from "./OwnerDocuments";

const SHA = "a".repeat(64);
const TEXT = "Arena rules\n1. Helmets on in the arena.\n";
const doc = state => ({ id: "r1", kind: "document_request", display_name: "Arena rules", document_type: "arena_facility_rules_acknowledgement",
  status: state === "offered" ? "sent" : state === "accepted" ? "completed" : "declined", ...(state ? { acknowledgement: { state, version: 1 } } : {}) });
const offered = receipt => ({ request_id: "r1", title: "Arena rules", version_id: "v1", version: 1, sha256: SHA, text: TEXT,
  offered_at: "2026-12-01T00:00:00Z", receipt });

let listed;
function wire(state, read = offered(null)) {
  listed = [doc(state)];
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { documents: listed, live_signing_enabled: false } });
    if (url === "/owner-portal/documents/r1/acknowledgement") return Promise.resolve({ data: read });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
}
const show = async () => { await act(async () => { render(<OwnerDocuments />); }); };
const card = () => screen.getByTestId("owner-document-card-r1");
const openText = async () => { await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Read the Acknowledgement" })); }); };

beforeEach(() => jest.clearAllMocks());

test("an offered acknowledgement says so, shows the exact text with its version and fingerprint, and can be accepted", async () => {
  wire("offered");
  await show();
  expect(within(card()).getByText("Offered to you in the app (version 1). Read it, then accept or refuse it.")).toHaveAttribute("role", "status");
  await openText();
  expect(screen.getByRole("heading", { name: "Version 1" })).toBeInTheDocument();
  expect(screen.getByLabelText("Acknowledgement text").textContent).toBe(TEXT);
  expect(screen.getByText(SHA)).toBeInTheDocument();
  expect(screen.getByText("Accepting records that you read and accept this version. It isn't a legal signature.")).toBeInTheDocument();
  api.post.mockResolvedValue({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } });
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(api.post).toHaveBeenCalledWith("/owner-portal/documents/r1/acknowledgement",
    { decision: "accept", version_id: "v1", sha256: SHA });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveAttribute("role", "status");
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
});

// Lead's review of #1950: no reason is asked for or sent (the row names none, and nobody who would read one).
test("refusing asks first, asks no reason, and is recorded as refused", async () => {
  wire("offered");
  await show();
  await openText();
  fireEvent.click(screen.getByRole("button", { name: "Refuse" }));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByText("Refusing records that you don't accept this version.")).toBeInTheDocument();
  api.post.mockResolvedValue({ data: { request_id: "r1", receipt: { decision: "refuse", version: 1 } } });
  listed = [doc("refused")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refuse This Acknowledgement" })); });
  expect(api.post).toHaveBeenCalledWith("/owner-portal/documents/r1/acknowledgement",
    { decision: "refuse", version_id: "v1", sha256: SHA });
  expect(within(card()).getByText("You refused version 1 in the app.")).toHaveAttribute("role", "status");
});

test("a refused response shows the server's words and keeps the choice open", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_text_changed",
    message: "This isn't the text you were offered. Read the acknowledgement again, then respond." } } } });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.getByRole("alert")).toHaveTextContent("This isn't the text you were offered. Read the acknowledgement again, then respond.");
  expect(screen.getByRole("button", { name: "I Accept This Acknowledgement" })).toBeEnabled();
});

test("an accepted one shows the text read and no choice, and never says signed", async () => {
  wire("accepted", offered({ decision: "accept", version: 1, sha256: SHA, at: "2026-12-02T00:00:00Z" }));
  await show();
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
  await openText();
  expect(screen.getByLabelText("Acknowledgement text").textContent).toBe(TEXT);
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Refuse" })).toBeNull();
  expect(within(card()).queryByText(/signed/i)).toBeNull();
});

test("switched off (no acknowledgement in the list) nothing about it is shown", async () => {
  wire(null);
  await show();
  expect(screen.queryByRole("button", { name: "Read the Acknowledgement" })).toBeNull();
  expect(within(card()).queryByText(/in the app/)).toBeNull();
});

test("a response another tab already gave reloads the list, so the choice isn't offered again", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
});

test("after responding the card stays, and focus moves to where it now stands", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockResolvedValue({ data: { request_id: "r1", status: "completed", receipt: { decision: "accept", version: 1 } } });
  // The reload is held open, so what shows while it runs can be seen.
  let reloaded;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { reloaded = resolve; }) : Promise.resolve({ data: offered(null) }));
  const before = card();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(screen.queryByText("Loading documents...")).toBeNull();
  expect(card()).toBe(before);
  await act(async () => { reloaded({ data: { documents: [doc("accepted")], live_signing_enabled: false } }); });
  expect(card()).toBe(before);
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("if the list can't be refreshed after answering, the card stays, says the answer, and says it's out of date", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockResolvedValue({ data: { request_id: "r1", status: "completed", receipt: { decision: "accept", version: 1 } } });
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? Promise.reject(new Error("Network Error"))
    : Promise.resolve({ data: offered(null) }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  expect(screen.getByRole("alert")).toHaveTextContent("Your documents couldn't be refreshed, so they may be out of date.");
  expect(screen.queryByText("Documents unavailable")).toBeNull();
});

test("an answer already given elsewhere moves focus to where it now stands", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  listed = [doc("refused")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You refused version 1 in the app.")).toHaveFocus();
});

// Review 2 of the follow-up: focus goes to what refusing means, never onto the button that refuses (a repeated Enter
// would refuse at once), and that button names what it means too.
test("Refuse moves focus to what refusing means, and Cancel back to Refuse", async () => {
  wire("offered");
  await show();
  await openText();
  fireEvent.click(screen.getByRole("button", { name: "Refuse" }));
  const meaning = screen.getByText("Refusing records that you don't accept this version.");
  expect(meaning).toHaveFocus();
  expect(screen.getByRole("button", { name: "Refuse This Acknowledgement" })).toHaveAccessibleDescription(
    "Refusing records that you don't accept this version.");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByRole("button", { name: "Refuse" })).toHaveFocus();
});

test("answered elsewhere and the list can't be refreshed: it reads its own answer again and says so", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? Promise.reject(new Error("Network Error"))
    : Promise.resolve({ data: offered({ decision: "refuse", version: 1, sha256: SHA, at: "2026-12-02T00:00:00Z" }) }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You refused version 1 in the app.")).toHaveFocus();
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
  expect(screen.getByText("Your documents couldn't be refreshed, so they may be out of date.")).toBeInTheDocument();
});

// Review 4: with its own record and the list both unreadable, it never says it is still offered with no way to answer.
test("answered elsewhere and nothing can be read again: it says it was already answered, never still offered", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  api.get.mockImplementation(() => Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You've already answered this acknowledgement. Refresh to see your answer."))
    .toHaveFocus();
  expect(within(card()).queryByText(/Offered to you in the app/)).toBeNull();
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
  expect(screen.getByText("You've already responded to this acknowledgement.")).toBeInTheDocument();
  expect(screen.getByText("Your documents couldn't be refreshed, so they may be out of date.")).toBeInTheDocument();
});

test("answered elsewhere, its own record unreadable but the list reloaded: the list's answer is shown", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  listed = [doc("accepted")];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  expect(within(card()).queryByText(/already answered/)).toBeNull();
});

// Review 5: while the list is still reloading after a 409, nothing claims it needs a Refresh; once the list answers,
// focus lands once, on where it really stands.
test("answered elsewhere, its own record unreadable: it never says to refresh while the list is still reloading", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).queryByText(/already answered/)).toBeNull();
  expect(within(card()).queryByText(/You accepted/)).toBeNull();
  await act(async () => { answerList({ data: { documents: [doc("accepted")], live_signing_enabled: false } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  expect(within(card()).queryByText(/already answered/)).toBeNull();
});

// Review 5: a card moves focus once, when this person answers it, never again when a later reload changes it.
test("a card answered earlier never takes focus back when another card's answer reloads the list", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => {
    if (url === "/owner-portal/documents") return Promise.resolve({ data: { documents: listed, live_signing_enabled: false } });
    if (url.endsWith("/acknowledgement")) return Promise.resolve({ data: offered(null) });
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  await show();
  const [firstRead, secondRead] = screen.getAllByRole("button", { name: "Read the Acknowledgement" });
  await act(async () => { fireEvent.click(firstRead); });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  const failing = api.get.getMockImplementation();
  api.get.mockImplementation(() => Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  const firstCard = screen.getByTestId("owner-document-card-r1");
  expect(within(firstCard).getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toHaveFocus();
  api.get.mockImplementation(failing);
  await act(async () => { fireEvent.click(secondRead); });
  api.post.mockResolvedValueOnce({ data: { request_id: "r2", receipt: { decision: "accept", version: 1 } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? new Promise(resolve => { answerList = resolve; })
    : Promise.reject(new Error(`unexpected ${url}`)));
  // An activation that doesn't move focus first (as an assistive-tech press can): focus still lands on this card.
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  const secondCard = screen.getByTestId("owner-document-card-r2");
  expect(within(secondCard).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
  // The list then answers, and the first card learns its answer too, but focus stays where this person is.
  await act(async () => { answerList({ data: { documents: [doc("accepted"),
    { ...second, status: "completed", acknowledgement: { state: "accepted", version: 1 } }], live_signing_enabled: false } }); });
  expect(within(firstCard).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
  expect(within(secondCard).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

// Review 6: when its own record says how it was answered, that is said, and focus lands, at once, before the list has
// reloaded.
test("answered elsewhere and its own record read again: it says so, and focus lands, before the list has reloaded", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Read the Acknowledgement" })[0]); });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? new Promise(resolve => { answerList = resolve; })
    : Promise.resolve({ data: offered({ decision: "refuse", version: 1, sha256: SHA, at: "2026-12-02T00:00:00Z" }) }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  const firstCard = screen.getByTestId("owner-document-card-r1");
  expect(within(firstCard).getByText("You refused version 1 in the app.")).toHaveFocus();
  expect(answerList).toEqual(expect.any(Function));   // the list is still being read
  await act(async () => { answerList({ data: { documents: [doc("refused"), second], live_signing_enabled: false } }); });
});

// Review 6: while its own record can't be read and the list is still reloading, it says it is checking, never that
// it is still offered.
test("answered elsewhere, its own record unreadable: while the list reloads it says it is checking", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(card()).getByText("Checking where this acknowledgement stands…")).toHaveAttribute("role", "status");
  expect(within(card()).queryByText(/Offered to you in the app/)).toBeNull();
  expect(screen.queryByRole("button", { name: "I Accept This Acknowledgement" })).toBeNull();
  expect(screen.queryByText(/Accepting records that you read and accept/)).toBeNull();
  await act(async () => { answerList({ data: { documents: [doc("accepted")], live_signing_enabled: false } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

// Review 7: while the card checks where it stands, going anywhere else on the page (focusing it, or only pointing at
// it, which in some browsers moves no focus) means the card's answer never pulls focus back when it lands.
async function checkingWithASecondCard() {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Read the Acknowledgement" })[0]); });
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("Checking where this acknowledgement stands…")).toBeInTheDocument();
  const elsewhere = within(screen.getByTestId("owner-document-card-r2")).getByRole("button", { name: "Read the Acknowledgement" });
  return { elsewhere, answer: () => act(async () => { answerList({ data: { documents: [doc("accepted"), second], live_signing_enabled: false } }); }) };
}

test("while it checks, someone who moves focus to another card keeps it there when the answer lands", async () => {
  const { elsewhere, answer } = await checkingWithASecondCard();
  elsewhere.focus();
  await answer();
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
  expect(elsewhere).toHaveFocus();
});

test("while it checks, someone who only points at another card is never pulled back when the answer lands", async () => {
  const { answer } = await checkingWithASecondCard();
  // The other card's title takes no focus, so pointing at it leaves the page with focus, as a browser does.
  fireEvent.pointerDown(within(screen.getByTestId("owner-document-card-r2")).getByText("Barn rules"));
  document.activeElement.blur();
  await answer();
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
  expect(document.body).toHaveFocus();
});

// Review 8.
test("while it checks, focus waits on the line saying it is checking, not on the page", async () => {
  wire("offered");
  await show();
  await openText();
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } });
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  const accept = screen.getByRole("button", { name: "I Accept This Acknowledgement" });
  accept.focus();
  await act(async () => { fireEvent.click(accept); });
  expect(within(card()).getByText("Checking where this acknowledgement stands…")).toHaveFocus();
  await act(async () => { answerList({ data: { documents: [doc("accepted")], live_signing_enabled: false } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("while it checks, someone who scrolls away is never pulled back when the answer lands", async () => {
  const { answer } = await checkingWithASecondCard();
  document.activeElement.blur();
  fireEvent.wheel(within(screen.getByTestId("owner-document-card-r2")).getByText("Barn rules"));
  await answer();
  expect(document.body).toHaveFocus();
});

test("while it checks, someone who goes elsewhere and comes back to this card still gets the answer focused", async () => {
  const { answer } = await checkingWithASecondCard();
  fireEvent.pointerDown(within(screen.getByTestId("owner-document-card-r2")).getByText("Barn rules"));
  fireEvent.pointerDown(within(screen.getByTestId("owner-document-card-r1")).getByRole("heading", { name: "Version 1" }));
  document.activeElement.blur();
  await answer();
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("one card moving focus to its own answer never counts as the person leaving another card", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  const [firstRead, secondRead] = screen.getAllByRole("button", { name: "Read the Acknowledgement" });
  await act(async () => { fireEvent.click(firstRead); });
  await act(async () => { fireEvent.click(secondRead); });
  // Card 1: answered elsewhere, its own record unreadable, so it checks while the list is read again.
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  api.post.mockImplementationOnce(() => Promise.reject({ response: { status: 409, data: { detail: {
    code: "acknowledgement_already_decided", message: "You've already responded to this acknowledgement." } } } }));
  const [firstAccept, secondAccept] = screen.getAllByRole("button", { name: "I Accept This Acknowledgement" });
  await act(async () => { fireEvent.click(firstAccept); });
  // Card 2: the person answers it with an activation that moves no focus; its answer is still out.
  let answerSecond;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answerSecond = resolve; }));
  await act(async () => { fireEvent.click(secondAccept); });
  // Card 1's answer lands first, and its line takes focus; then card 2's lands, and focus follows the person there.
  await act(async () => { answerList({ data: { documents: [doc("accepted"), second], live_signing_enabled: false } }); });
  await act(async () => { answerSecond({ data: { request_id: "r2", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(screen.getByTestId("owner-document-card-r2")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("an answer that failed while the person was elsewhere still focuses when they answer again", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "Read the Acknowledgement" })[0]); });
  let fail;
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  fireEvent.pointerDown(within(screen.getByTestId("owner-document-card-r2")).getByText("Barn rules"));
  await act(async () => { fail({ response: { status: 500 } }); });
  expect(screen.getByText("That didn't go through. Try again.")).toBeInTheDocument();
  api.post.mockResolvedValueOnce({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } });
  listed = [doc("accepted"), second];
  document.activeElement.blur();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

// Review 9.
async function twoCardsOpen() {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  const [firstRead, secondRead] = screen.getAllByRole("button", { name: "Read the Acknowledgement" });
  await act(async () => { fireEvent.click(firstRead); });
  await act(async () => { fireEvent.click(secondRead); });
  const line = id => within(screen.getByTestId(`owner-document-card-${id}`)).getByText("You accepted version 1 in the app. This isn't a legal signature.");
  return { second, line };
}

test.each([["the card answered second lands first", ["r2", "r1"]], ["the card answered first lands first", ["r1", "r2"]]])(
  "two answers out, activated with no focus move: focus ends on the card the person answered last (%s)", async (_how, order) => {
    const { second, line } = await twoCardsOpen();
    const answers = {};
    api.post.mockImplementation(url => new Promise(resolve => { answers[url.includes("/r1/") ? "r1" : "r2"] = resolve; }));
    listed = [doc("accepted"), { ...second, status: "completed", acknowledgement: { state: "accepted", version: 1 } }];
    const [firstAccept, secondAccept] = screen.getAllByRole("button", { name: "I Accept This Acknowledgement" });
    await act(async () => { fireEvent.click(firstAccept); });
    await act(async () => { fireEvent.click(secondAccept); });
    for (const id of order) {
      await act(async () => { answers[id]({ data: { request_id: id, receipt: { decision: "accept", version: 1 } } }); });
    }
    expect(line("r2")).toHaveFocus();
  });

test("a screen reader's focus resting on another card's status line is left there when an answer lands", async () => {
  const { second, line } = await twoCardsOpen();
  let answerSecond;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answerSecond = resolve; }));
  listed = [doc("offered"), { ...second, status: "completed", acknowledgement: { state: "accepted", version: 1 } }];
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "I Accept This Acknowledgement" })[1]); });
  // Focus that follows a screen reader's cursor onto card 1's line: the person put it there, not a pane.
  const resting = within(screen.getByTestId("owner-document-card-r1")).getByRole("status");
  await act(async () => { resting.focus(); });
  await act(async () => { answerSecond({ data: { request_id: "r2", receipt: { decision: "accept", version: 1 } } }); });
  expect(line("r2")).toBeInTheDocument();
  expect(resting).toHaveFocus();
});

test("someone who scrolls the page while an answer is out is never scrolled back to it", async () => {
  wire("offered");
  await show();
  await openText();
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  // Scrolling by keyboard: the page has focus, so the key lands outside the card. (The window's own scroll event is not
  // the person's: the browser scrolls by itself when the page changes height.)
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key: "PageDown" });
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
});

test("someone reading the text while it checks keeps their place, when it starts checking and when the answer lands", async () => {
  wire("offered");
  await show();
  await openText();
  let reject;
  api.post.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  const text = screen.getByLabelText("Acknowledgement text");
  text.focus();
  await act(async () => { reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } }); });
  expect(within(card()).getByText("Checking where this acknowledgement stands…")).toBeInTheDocument();
  expect(text).toHaveFocus();
  await act(async () => { answerList({ data: { documents: [doc("accepted")], live_signing_enabled: false } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
  expect(text).toHaveFocus();
});

test("someone who left before it started checking is never pulled back, by the check or by the answer", async () => {
  const { second, line } = await twoCardsOpen();
  let reject;
  api.post.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "I Accept This Acknowledgement" })[0]); });
  const elsewhere = within(screen.getByTestId("owner-document-card-r2")).getByRole("button", { name: "Hide the Acknowledgement" });
  elsewhere.focus();
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } }); });
  expect(elsewhere).toHaveFocus();
  await act(async () => { answerList({ data: { documents: [doc("accepted"), second], live_signing_enabled: false } }); });
  expect(line("r1")).toBeInTheDocument();
  expect(elsewhere).toHaveFocus();
});

test("scrolling the text inside the card while it checks counts as staying", async () => {
  const { answer } = await checkingWithASecondCard();
  document.activeElement.blur();
  fireEvent.wheel(screen.getAllByLabelText("Acknowledgement text")[0]);
  await answer();
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

// Review 10.
test("someone who only pointed elsewhere before it started checking is never pulled back by the check", async () => {
  const { second } = await twoCardsOpen();
  let reject;
  api.post.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "I Accept This Acknowledgement" })[0]); });
  fireEvent.pointerDown(within(screen.getByTestId("owner-document-card-r2")).getByText("Barn rules"));
  document.activeElement.blur();
  let answerList;
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? new Promise(resolve => { answerList = resolve; }) : Promise.reject(new Error("Network Error")));
  await act(async () => { reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
    message: "You've already responded to this acknowledgement." } } } }); });
  expect(within(screen.getByTestId("owner-document-card-r1")).getByText("Checking where this acknowledgement stands…")).not.toHaveFocus();
  expect(document.body).toHaveFocus();
  await act(async () => { answerList({ data: { documents: [doc("accepted"), second], live_signing_enabled: false } }); });
  expect(document.body).toHaveFocus();
});

// Review 13: while an answer is out its button is disabled, and Chromium then gives focus to the page itself, so a key
// pressed while it rests there lands outside the card. A lone modifier (a screen reader's Ctrl to stop speech, Shift)
// is no move at all.
test.each(["Control", "Shift", "Alt", "Meta", "AltGraph", "CapsLock", "NumLock"])("a lone %s pressed while an answer is out never counts as leaving", async key => {
  wire("offered");
  await show();
  await openText();
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key });
  fireEvent.keyDown(document.body, { key, repeat: true });
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("the page scrolling by itself while an answer is out never counts as leaving", async () => {
  wire("offered");
  await show();
  await openText();
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  document.activeElement.blur();
  // The browser scrolls by itself when the page changes height (an alert added or removed): not the person's move.
  fireEvent.scroll(window);
  fireEvent.scroll(document);
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toHaveFocus();
});

test("a swipe that starts outside the card while an answer is out counts as leaving", async () => {
  wire("offered");
  await show();
  await openText();
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  document.activeElement.blur();
  fireEvent.touchMove(document.body, { touches: [{ clientX: 10, clientY: 300 }] });
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
});

// Review 14: a lone modifier is no move of its own, but pressed inside the card it still says where the person is: one
// who went back into the text (Shift+Tab lands its keydown where focus was) and then pressed Ctrl is in the card.
test("someone back in the card who presses a lone modifier there gets the answer focused", async () => {
  wire("offered");
  await show();
  await openText();
  fireEvent.click(screen.getByRole("button", { name: "Refuse" }));
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("refused")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refuse This Acknowledgement" })); });
  document.activeElement.blur();
  const box = screen.getByLabelText("Acknowledgement text");
  box.focus();                                                   // back in the text
  fireEvent.wheel(document.body);                                // the wheel outside: gone on
  fireEvent.keyDown(box, { key: "Control" });                     // a lone Ctrl in the text: here again
  box.blur();                                                    // focus left nowhere, as a control that went leaves it
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "refuse", version: 1 } } }); });
  expect(within(card()).getByText("You refused version 1 in the app.")).toHaveFocus();
});

// Review 15: a lone modifier pressed outside changes nothing, either way: after the person went on (Page Down), it
// never brings them back.
test("someone who went on and then presses a lone modifier outside is never pulled back", async () => {
  wire("offered");
  await show();
  await openText();
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("accepted")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "I Accept This Acknowledgement" })); });
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key: "PageDown" });
  fireEvent.keyDown(document.body, { key: "Control" });
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "accept", version: 1 } } }); });
  expect(within(card()).getByText("You accepted version 1 in the app. This isn't a legal signature.")).not.toHaveFocus();
});

// Review 15: focus coming back into the card (Shift+Tab into the text, whose keydown landed on the page) says the
// person is here, with no other key after it.
test("someone whose focus comes back into the card gets the answer focused", async () => {
  wire("offered");
  await show();
  await openText();
  fireEvent.click(screen.getByRole("button", { name: "Refuse" }));
  let answer;
  api.post.mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
  listed = [doc("refused")];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Refuse This Acknowledgement" })); });
  document.activeElement.blur();
  fireEvent.keyDown(document.body, { key: "Tab", shiftKey: true });
  screen.getByLabelText("Acknowledgement text").focus();
  document.activeElement.blur();                                 // focus left nowhere, as a control that went leaves it
  await act(async () => { answer({ data: { request_id: "r1", receipt: { decision: "refuse", version: 1 } } }); });
  expect(within(card()).getByText("You refused version 1 in the app.")).toHaveFocus();
});

// Review 16: focus that goes to another card counts as leaving this one. Two refusals out at once; the person Shift+Tabs
// from card 2 into card 1's text (the keydown lands in card 2, the focus in card 1). Card 1's answer lands first
// and takes focus; card 2's lands after, and never takes it back.
test("someone whose focus goes into another card is never pulled back by this one", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  listed = [doc("offered"), second];
  api.get.mockImplementation(url => url === "/owner-portal/documents"
    ? Promise.resolve({ data: { documents: listed, live_signing_enabled: false } }) : Promise.resolve({ data: offered(null) }));
  await show();
  const cardOf = id => screen.getByTestId(`owner-document-card-${id}`);
  for (const id of ["r1", "r2"]) {
    await act(async () => { fireEvent.click(within(cardOf(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
    fireEvent.click(within(cardOf(id)).getByRole("button", { name: "Refuse" }));
  }
  const answers = {};
  api.post.mockImplementation(url => new Promise(resolve => { answers[url.includes("/r1/") ? "r1" : "r2"] = resolve; }));
  listed = [doc("refused"), { ...second, status: "declined", acknowledgement: { state: "refused", version: 1 } }];
  for (const id of ["r1", "r2"]) {
    fireEvent.pointerDown(within(cardOf(id)).getByRole("button", { name: "Refuse This Acknowledgement" }));
    await act(async () => { fireEvent.click(within(cardOf(id)).getByRole("button", { name: "Refuse This Acknowledgement" })); });
  }
  document.activeElement.blur();
  const toggle2 = within(cardOf("r2")).getByRole("button", { name: "Hide the Acknowledgement" });
  toggle2.focus();
  fireEvent.keyDown(toggle2, { key: "Tab", shiftKey: true });
  within(cardOf("r1")).getByLabelText("Acknowledgement text").focus();
  document.activeElement.blur();                                 // focus left nowhere, as a control that went leaves it
  await act(async () => { answers.r1({ data: { request_id: "r1", receipt: { decision: "refuse", version: 1 } } }); });
  await act(async () => { answers.r2({ data: { request_id: "r2", receipt: { decision: "refuse", version: 1 } } }); });
  expect(within(cardOf("r1")).getByText("You refused version 1 in the app.")).toHaveFocus();
});

// CodeRabbit on #1950: two cards answered in turn, their quiet reloads overlapping. Only the list read last decides:
// an older read landing after a newer one never puts a newer answer back to "sent".
test("an older list read landing after a newer one never undoes the newer one", async () => {
  const second = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
  const initial = [doc("offered"), second];
  const reads = [];
  api.get.mockImplementation(url => {
    if (url !== "/owner-portal/documents") return Promise.resolve({ data: offered(null) });
    if (!reads.length && !initial.used) { initial.used = true; return Promise.resolve({ data: { documents: initial, live_signing_enabled: false } }); }
    return new Promise(resolve => { reads.push(resolve); });
  });
  await show();
  const cardOf = id => screen.getByTestId(`owner-document-card-${id}`);
  for (const id of ["r1", "r2"]) {
    await act(async () => { fireEvent.click(within(cardOf(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
  }
  api.post.mockImplementation(url => Promise.resolve({ data: { request_id: url.includes("/r1/") ? "r1" : "r2",
    receipt: { decision: "accept", version: 1 } } }));
  await act(async () => { fireEvent.click(within(cardOf("r1")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  await act(async () => { fireEvent.click(within(cardOf("r2")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(2);
  const completed = d => ({ ...d, status: "completed", acknowledgement: { state: "accepted", version: 1 } });
  await act(async () => { reads[1]({ data: { documents: [completed(doc("offered")), completed(second)], live_signing_enabled: false } }); });
  await act(async () => { reads[0]({ data: { documents: [completed(doc("offered")), second], live_signing_enabled: false } }); });
  expect(within(cardOf("r2")).getByText("completed")).toBeInTheDocument();
  expect(within(cardOf("r2")).queryByText("sent")).not.toBeInTheDocument();
});

// Review 20: overlapping list reads. A read is shown unless a newer one already has been; only the newest read's
// failure is said, and only it ends "Loading"; and a card waiting on its reload waits for the newest one.
function pendingReads(initial) {
  const reads = [];
  let first = true;
  api.get.mockImplementation(url => {
    if (url !== "/owner-portal/documents") return Promise.resolve({ data: offered(null) });
    if (first) { first = false; return Promise.resolve({ data: { documents: initial, live_signing_enabled: false } }); }
    return new Promise((resolve, reject) => { reads.push({ resolve, reject }); });
  });
  return reads;
}
const secondDoc = { ...doc("offered"), id: "r2", display_name: "Barn rules" };
const done = d => ({ ...d, status: "completed", acknowledgement: { state: "accepted", version: 1 } });
const cardOfId = id => screen.getByTestId(`owner-document-card-${id}`);
async function answerBoth(reads) {
  await show();
  for (const id of ["r1", "r2"]) {
    await act(async () => { fireEvent.click(within(cardOfId(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
  }
  api.post.mockImplementation(url => Promise.resolve({ data: { request_id: url.includes("/r1/") ? "r1" : "r2",
    receipt: { decision: "accept", version: 1 } } }));
  await act(async () => { fireEvent.click(within(cardOfId("r1")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  await act(async () => { fireEvent.click(within(cardOfId("r2")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(2);
}

test("an older read failing after a newer one was shown says nothing", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await answerBoth(reads);
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered")), done(secondDoc)], live_signing_enabled: false } }); });
  await act(async () => { reads[0].reject(new Error("Network Error")); });
  expect(screen.queryByText("Your documents couldn't be refreshed, so they may be out of date.")).toBeNull();
});

test("Refresh pressed twice: the older failing after the newer was shown never says documents are unavailable", async () => {
  const reads = pendingReads([doc("offered")]);
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  expect(reads).toHaveLength(2);
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered"))], live_signing_enabled: false } }); });
  await act(async () => { reads[0].reject(new Error("Network Error")); });
  expect(screen.queryByText("Documents unavailable")).toBeNull();
  expect(within(cardOfId("r1")).getByText("completed")).toBeInTheDocument();
});

test("Refresh pressed twice: the older landing first leaves Loading on until the newer lands", async () => {
  const reads = pendingReads([doc("offered")]);
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { reads[0].resolve({ data: { documents: [doc("offered")], live_signing_enabled: false } }); });
  expect(screen.getByText("Loading documents...")).toBeInTheDocument();
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered"))], live_signing_enabled: false } }); });
  expect(screen.queryByText("Loading documents...")).toBeNull();
  expect(within(cardOfId("r1")).getByText("completed")).toBeInTheDocument();
});

test("an older read landing first is shown, and stays shown when the newer one fails", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await answerBoth(reads);
  await act(async () => { reads[0].resolve({ data: { documents: [done(doc("offered")), secondDoc], live_signing_enabled: false } }); });
  expect(within(cardOfId("r1")).getByText("completed")).toBeInTheDocument();
  await act(async () => { reads[1].reject(new Error("Network Error")); });
  expect(within(cardOfId("r1")).getByText("completed")).toBeInTheDocument();
  expect(screen.getByText("Your documents couldn't be refreshed, so they may be out of date.")).toBeInTheDocument();
});

test("a card checking where it stands never says to refresh while a newer list read is still out", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await show();
  for (const id of ["r1", "r2"]) {
    await act(async () => { fireEvent.click(within(cardOfId(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
  }
  const listOrPending = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? listOrPending(url) : Promise.reject(new Error("Network Error")));
  api.post.mockImplementation(url => url.includes("/r1/")
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
      message: "You've already responded to this acknowledgement." } } } })
    : Promise.resolve({ data: { request_id: "r2", receipt: { decision: "accept", version: 1 } } }));
  await act(async () => { fireEvent.click(within(cardOfId("r1")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(within(cardOfId("r1")).getByText("Checking where this acknowledgement stands…")).toBeInTheDocument();
  await act(async () => { fireEvent.click(within(cardOfId("r2")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(2);
  // Card 1's own reload lands first, with no answer for it; the newer read is still out.
  await act(async () => { reads[0].resolve({ data: { documents: [doc("offered"), secondDoc], live_signing_enabled: false } }); });
  expect(within(cardOfId("r1")).queryByText(/Refresh to see your answer/)).toBeNull();
  expect(within(cardOfId("r1")).getByText("Checking where this acknowledgement stands…")).toBeInTheDocument();
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered")), done(secondDoc)], live_signing_enabled: false } }); });
  expect(within(cardOfId("r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
});

// Review 21: once the newest read's failure is said, an older read landing later changes nothing: the note stays.
const STALE_NOTE = "Your documents couldn't be refreshed, so they may be out of date.";

test("the newest read failing first keeps its note when an older read lands later", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await answerBoth(reads);
  await act(async () => { reads[1].reject({ response: { status: 502 } }); });
  expect(screen.getByText(STALE_NOTE)).toBeInTheDocument();
  await act(async () => { reads[0].resolve({ data: { documents: [done(doc("offered")), secondDoc], live_signing_enabled: false } }); });
  expect(screen.getByText(STALE_NOTE)).toBeInTheDocument();
  expect(within(cardOfId("r1")).getByText("sent")).toBeInTheDocument();
});

test("a card checking where it stands, its newest read failing, is never changed by an older read landing later", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await show();
  for (const id of ["r1", "r2"]) {
    await act(async () => { fireEvent.click(within(cardOfId(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
  }
  const listOrPending = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? listOrPending(url) : Promise.reject(new Error("Network Error")));
  api.post.mockImplementation(url => url.includes("/r1/")
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
      message: "You've already responded to this acknowledgement." } } } })
    : Promise.resolve({ data: { request_id: "r2", receipt: { decision: "accept", version: 1 } } }));
  await act(async () => { fireEvent.click(within(cardOfId("r2")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  await act(async () => { fireEvent.click(within(cardOfId("r1")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(2);
  await act(async () => { reads[1].reject({ response: { status: 502 } }); });
  expect(within(cardOfId("r1")).getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toBeInTheDocument();
  await act(async () => { reads[0].resolve({ data: { documents: [done(doc("offered")), done(secondDoc)], live_signing_enabled: false } }); });
  expect(within(cardOfId("r1")).getByText("You've already answered this acknowledgement. Refresh to see your answer.")).toBeInTheDocument();
  expect(screen.getByText(STALE_NOTE)).toBeInTheDocument();
});

test("an older read failing while the newer is still out says nothing, and the newer one is shown", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await answerBoth(reads);
  await act(async () => { reads[0].reject(new Error("Network Error")); });
  expect(screen.queryByText(STALE_NOTE)).toBeNull();
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered")), done(secondDoc)], live_signing_enabled: false } }); });
  expect(screen.queryByText(STALE_NOTE)).toBeNull();
  expect(within(cardOfId("r2")).getByText("completed")).toBeInTheDocument();
});

test("Refresh pressed twice: the older failing while the newer is still out never says documents are unavailable", async () => {
  const reads = pendingReads([doc("offered")]);
  await show();
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { reads[0].reject(new Error("Network Error")); });
  await act(async () => { reads[1].resolve({ data: { documents: [done(doc("offered"))], live_signing_enabled: false } }); });
  expect(screen.queryByText("Documents unavailable")).toBeNull();
  expect(within(cardOfId("r1")).getByText("completed")).toBeInTheDocument();
});

test("a card waiting on its reload waits for a read started while it waits, too", async () => {
  const third = { ...doc("offered"), id: "r3", display_name: "Yard rules" };
  const reads = pendingReads([doc("offered"), secondDoc, third]);
  await show();
  for (const id of ["r1", "r2", "r3"]) {
    await act(async () => { fireEvent.click(within(cardOfId(id)).getByRole("button", { name: "Read the Acknowledgement" })); });
  }
  const listOrPending = api.get.getMockImplementation();
  api.get.mockImplementation(url => url === "/owner-portal/documents" ? listOrPending(url) : Promise.reject(new Error("Network Error")));
  api.post.mockImplementation(url => url.includes("/r1/")
    ? Promise.reject({ response: { status: 409, data: { detail: { code: "acknowledgement_already_decided",
      message: "You've already responded to this acknowledgement." } } } })
    : Promise.resolve({ data: { request_id: url.includes("/r2/") ? "r2" : "r3", receipt: { decision: "accept", version: 1 } } }));
  await act(async () => { fireEvent.click(within(cardOfId("r1")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  await act(async () => { fireEvent.click(within(cardOfId("r2")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(2);
  const without = { data: { documents: [doc("offered"), done(secondDoc), third], live_signing_enabled: false } };
  await act(async () => { reads[0].resolve(without); });
  // A third card answered while card 1 waits on the second read: its reload is a third read, started mid-wait.
  await act(async () => { fireEvent.click(within(cardOfId("r3")).getByRole("button", { name: "I Accept This Acknowledgement" })); });
  expect(reads).toHaveLength(3);
  await act(async () => { reads[1].resolve(without); });
  expect(within(cardOfId("r1")).getByText("Checking where this acknowledgement stands…")).toBeInTheDocument();
  await act(async () => { reads[2].resolve({ data: { documents: [done(doc("offered")), done(secondDoc), done(third)], live_signing_enabled: false } }); });
  expect(within(cardOfId("r1")).getByText("You accepted version 1 in the app. This isn't a legal signature.")).toBeInTheDocument();
});

test("a list read that succeeds after one that failed clears the out-of-date note", async () => {
  const reads = pendingReads([doc("offered"), secondDoc]);
  await answerBoth(reads);
  await act(async () => { reads[0].reject(new Error("Network Error")); });
  await act(async () => { reads[1].reject(new Error("Network Error")); });
  expect(screen.getByText(STALE_NOTE)).toBeInTheDocument();
  await act(async () => { fireEvent.click(screen.getByTestId("owner-documents-refresh")); });
  await act(async () => { reads[2].resolve({ data: { documents: [done(doc("offered")), done(secondDoc)], live_signing_enabled: false } }); });
  expect(screen.queryByText(STALE_NOTE)).toBeNull();
});
