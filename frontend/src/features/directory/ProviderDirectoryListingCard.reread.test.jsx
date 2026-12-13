// FF-27-R001: after a 409 the provider's listing is read again, and that read's own answer decides what the notice
// says. Only a read that put the listing in place is called "read again". A read that failed says the listing could
// not be read again, beside the card's own "could not be loaded" line and its Try again, until a later read has it.
// Refusal texts are the server's own (core/provider_directory.py).
// The card sends one request at a time, and Try again's read takes that turn like a save or a send does.
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderDirectoryListingCard from "./ProviderDirectoryListingCard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
// The context is mocked, as in this folder's other test files: mockCurrent = false makes a late answer find the
// sign-in changed while the card is still on screen. In the app the card is emptied in that same commit; the tests
// that use it pin that a late answer changes nothing it finds: no notice, and the listing as it was shown. The two
// under "Try again and the writes take turns" also pin that it does not hand the card's turn back.
let mockCurrent = true;
const mockCapture = () => () => mockCurrent;
const mockContext = { capture: mockCapture, requestConfig: mockConfig };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));

const draft = {
  id: "plv_1", listing_id: "pls_1", provider_user_id: "p1", number: 1,
  fields: { display_name: { value: "Avery Equine Vet", public: true }, phone: { value: "555-0100", public: false } },
  status: "draft", created_at: "2026-12-01T10:00:00+00:00", updated_at: "2026-12-01T10:00:00+00:00", submitted_at: null, decision: null,
};
const listing = { id: "pls_1", category: "vet", state: "unlisted", published_version_id: null, public_fields: null, withdrawn: false, restrictions: [] };
const DRAFTED = { data: { listing, versions: [draft] } };
// What the listing is once the draft was sent for review from another tab (core submit()).
const SENT = { data: { listing, versions: [{ ...draft, status: "submitted", submitted_at: "2026-12-02T09:00:00+00:00" }] } };
// The listing's second read, in the shapes it really fails in.
const FAILED_READS = [
  ["the connection is lost", () => Promise.reject(new Error("Network Error"))],
  ["the server fails (500)", () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } })],
  ["the answer is not the listing", () => Promise.resolve({ data: "<!doctype html><title>Sign in</title>" })],
];
const SAVE_409 = "The draft was submitted meanwhile; reload it.";
const READ = `${SAVE_409} Your listing was read again; this is where it stands now.`;
const NOT_READ = `${SAVE_409} Your listing could not be read again, so what is shown may be out of date.`;
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 0)));
// The element's whole text, spaces folded as toHaveTextContent folds them: for a notice that must say this and no more.
const wholeText = (element) => element.textContent.replace(/\s+/g, " ").trim();

let laterReads;
const reads = () => api.get.mock.calls.length;
beforeEach(() => {
  jest.clearAllMocks(); mockCurrent = true; laterReads = [];
  let n = 0;
  api.get.mockImplementation(() => { n += 1; return n === 1 ? Promise.resolve(DRAFTED) : laterReads.shift()(); });
});
// A save the server refuses because the draft was sent for review meanwhile.
const refusedSave = async () => {
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: SAVE_409 } } });
  if (!screen.queryByTestId("provider-directory-draft-form")) {
    render(<ProviderDirectoryListingCard />);
    await screen.findByTestId("provider-directory-draft-form");
  }
  fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-0199" } });
  fireEvent.click(screen.getByTestId("provider-directory-save"));
};

describe("a save refused with 409", () => {
  test.each(FAILED_READS)("when the re-read fails because %s, the notice says the listing could not be read again", async (_, answer) => {
    laterReads = [answer];
    await refusedSave();
    const notice = await screen.findByTestId("provider-directory-notice");
    expect(wholeText(notice)).toBe(NOT_READ);
    expect(notice).not.toHaveTextContent("was read again");
    expect(reads()).toBe(2);
    expect(screen.getByTestId("provider-directory-listing-failed")).toHaveTextContent("Your listing could not be loaded. Try again");
    expect(screen.getByLabelText("Phone")).toHaveValue("555-0199");   // the typing is kept
  });

  test("when the re-read brings the listing, the notice says it was read again, and not before the read answers", async () => {
    let answer;
    laterReads = [() => new Promise((resolve) => { answer = resolve; })];
    await refusedSave();
    await waitFor(() => expect(reads()).toBe(2));
    await settle();
    expect(screen.queryByTestId("provider-directory-notice")).toBeNull();
    await act(async () => { answer(SENT); });
    expect(wholeText(await screen.findByTestId("provider-directory-notice"))).toBe(READ);
    expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull();
    expect(screen.getByTestId("provider-directory-submitted")).toBeInTheDocument();
  });

  test.each([
    ["the directory is switched off (404)", { status: 404, data: { detail: "Not found" } }],
    ["the reader is no longer a provider (403)", { status: 403, data: { detail: "Service provider account required" } }],
  ])("when the re-read says %s, the card goes and nothing is said", async (_, response) => {
    laterReads = [() => Promise.reject({ response })];
    await refusedSave();
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing")).toBeNull());
    await settle();
    expect(document.body).not.toHaveTextContent("read again");
  });

  test("after a failed re-read, Try again that reads the listing makes the notice say it was read again", async () => {
    laterReads = [() => Promise.reject(new Error("Network Error")), () => Promise.resolve(SENT)];
    await refusedSave();
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
    const notice = screen.getByTestId("provider-directory-notice");
    expect(notice).toHaveTextContent(READ);
    expect(notice).not.toHaveTextContent("could not be read again");
    expect(reads()).toBe(3);
  });

  test("after a failed re-read, Try again that fails too leaves the notice and the banner, and a further Try again is sent", async () => {
    laterReads = [() => Promise.reject(new Error("Network Error")), () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } }),
      () => Promise.resolve(SENT)];
    await refusedSave();
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(reads()).toBe(3));
    await settle();
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    expect(screen.getByTestId("provider-directory-listing-failed")).toBeInTheDocument();
    // Its turn was handed back: the next Try again goes out, and this one brings the listing.
    expect(screen.getByText("Try again")).toBeEnabled();
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(reads()).toBe(4));
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(READ);
  });

  test.each([
    ["brings the listing", (late) => late.resolve(SENT)],
    ["fails", (late) => late.reject(new Error("Network Error"))],
  ])("a re-read that %s after the sign-in changed says nothing and shows nothing new", async (_, answer) => {
    let late;
    laterReads = [() => new Promise((resolve, reject) => { late = { resolve, reject }; })];
    await refusedSave();
    await waitFor(() => expect(reads()).toBe(2));
    mockCurrent = false;
    await act(async () => { answer(late); });
    await settle();
    expect(screen.queryByTestId("provider-directory-notice")).toBeNull();
    expect(screen.queryByTestId("provider-directory-submitted")).toBeNull();
    expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull();
  });
});

test("a send refused because the draft was already sent from another tab says read again and shows it waiting", async () => {
  // core submit(): the draft this tab still shows is the waiting version now, so there is none to send.
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "There is no draft to submit." } } });
  laterReads = [() => Promise.resolve(SENT)];
  render(<ProviderDirectoryListingCard />);
  await screen.findByTestId("provider-directory-draft-form");
  fireEvent.click(screen.getByTestId("provider-directory-submit"));
  expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(
    /^There is no draft to submit\. Your listing was read again; this is where it stands now\.$/);
  expect(screen.getByTestId("provider-directory-submitted")).toBeInTheDocument();
  expect(reads()).toBe(2);
});

// One request at a time: Try again takes the same turn a save or a send takes. So no two of the listing's reads are
// out together, and no answer can arrive after a later one's.
describe("Try again and the writes take turns", () => {
  // The draft as the server answers it after a save of this phone number (the PUT answers the draft row).
  const savedWith = (phone, at = "2026-12-01T10:05:00+00:00") => (
    { ...draft, fields: { ...draft.fields, phone: { value: phone, public: false } }, updated_at: at });
  const listed = (version) => ({ data: { listing, versions: [version] } });
  const savedDraft = savedWith("555-0111");
  const SAVED = listed(savedDraft);
  // The saved draft once it was sent for review from another tab (core submit()).
  const SAVED_SENT = listed({ ...savedDraft, status: "submitted", submitted_at: "2026-12-02T09:00:00+00:00" });
  const SEND_409 = "There is no draft to submit.";
  const heldAnswer = () => {
    const held = {};
    held.answer = () => new Promise((resolve, reject) => { held.resolve = resolve; held.reject = reject; });
    return held;
  };
  const tryAgain = () => screen.getByText("Try again");
  const save = () => screen.getByTestId("provider-directory-save");
  const send = () => screen.getByTestId("provider-directory-submit");
  // A good save whose reload fails (read 2): the card shows Try again, with the saved phone number in the form.
  const afterSave = async (...later) => {
    laterReads = [() => Promise.reject({ response: { status: 500, data: "Internal Server Error" } }), ...later];
    api.put.mockResolvedValueOnce({ data: savedDraft });
    render(<ProviderDirectoryListingCard />);
    await screen.findByTestId("provider-directory-draft-form");
    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-0111" } });
    fireEvent.click(save());
    await screen.findByTestId("provider-directory-listing-failed");
    await waitFor(() => expect(save()).toBeEnabled());
  };
  // A send the server refuses because the draft was already sent from another tab, whose re-read fails (read 2): the
  // card shows Try again and still shows the draft, so Send for review can be tapped again.
  const afterSend = async (...later) => {
    laterReads = [() => Promise.reject(new Error("Network Error")), ...later];
    api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: SEND_409 } } });
    render(<ProviderDirectoryListingCard />);
    await screen.findByTestId("provider-directory-draft-form");
    fireEvent.click(send());
    await screen.findByTestId("provider-directory-listing-failed");
    await waitFor(() => expect(send()).toBeEnabled());
  };

  test("two taps on Try again send one read", async () => {
    const read = heldAnswer();
    await afterSave(read.answer);
    const again = tryAgain();
    act(() => { again.click(); again.click(); });   // both before the card has drawn again
    await waitFor(() => expect(reads()).toBe(3));
    expect(again).toBeDisabled();
    act(() => { again.click(); });
    await settle();
    expect(reads()).toBe(3);
    await act(async () => { read.resolve(SAVED); });
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
  });

  test("a save while Try again's read is out sends nothing; the typing stays, and the save goes out once the read has answered", async () => {
    const read = heldAnswer();
    const resaved = savedWith("555-0133", "2026-12-01T10:06:00+00:00");
    await afterSave(read.answer, () => Promise.resolve(listed(resaved)));
    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-0133" } });   // typed, not saved
    fireEvent.click(tryAgain());
    await waitFor(() => expect(reads()).toBe(3));
    expect(save()).toBeDisabled();
    expect(screen.getByLabelText("Phone")).toBeDisabled();
    expect(screen.getByLabelText("Phone")).toHaveValue("555-0133");
    fireEvent.submit(screen.getByTestId("provider-directory-draft-form"));   // the form's own submit, past the button
    await settle();
    expect(api.put).toHaveBeenCalledTimes(1);
    await act(async () => { read.resolve(SAVED); });
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
    expect(screen.getByLabelText("Phone")).toHaveValue("555-0133");   // the read did not put the saved number back
    expect(screen.getByLabelText("Phone")).toBeEnabled();
    api.put.mockResolvedValueOnce({ data: resaved });
    fireEvent.click(save());
    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(reads()).toBe(4));
  });

  test("a send while Try again's read is out sends nothing", async () => {
    const read = heldAnswer();
    await afterSend(read.answer);
    const again = tryAgain();
    const button = send();
    act(() => { again.click(); button.click(); });   // both before the card has drawn again
    await waitFor(() => expect(reads()).toBe(3));
    expect(button).toBeDisabled();
    await settle();
    expect(api.post).toHaveBeenCalledTimes(1);
    await act(async () => { read.resolve(SENT); });
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(`${SEND_409} Your listing was read again; this is where it stands now.`);
    expect(screen.getByTestId("provider-directory-submitted")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test("Try again while a save is in flight sends no read; the save's own reload is the next one", async () => {
    const write = heldAnswer();
    const resaved = savedWith("555-0122", "2026-12-01T10:06:00+00:00");
    await afterSave(() => Promise.resolve(listed(resaved)));
    api.put.mockImplementationOnce(write.answer);
    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-0122" } });
    const again = tryAgain();
    const button = save();
    act(() => { button.click(); again.click(); });   // both before the card has drawn again
    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(2));
    expect(again).toBeDisabled();
    await settle();
    expect(reads()).toBe(2);
    await act(async () => { write.resolve({ data: resaved }); });
    await waitFor(() => expect(reads()).toBe(3));
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
  });

  test("Try again while a send is in flight sends no read; the refused send's re-read is the next one", async () => {
    const write = heldAnswer();
    await afterSend(() => Promise.resolve(SENT));
    api.post.mockImplementationOnce(write.answer);
    const again = tryAgain();
    const button = send();
    act(() => { button.click(); again.click(); });   // both before the card has drawn again
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(again).toBeDisabled();
    await settle();
    expect(reads()).toBe(2);
    await act(async () => { write.reject({ response: { status: 409, data: { detail: SEND_409 } } }); });
    await waitFor(() => expect(reads()).toBe(3));
    expect(await screen.findByTestId("provider-directory-submitted")).toBeInTheDocument();
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(`${SEND_409} Your listing was read again; this is where it stands now.`);
  });

  test("a refused save's re-read keeps the turn until it answers, so Try again cannot be sent beside it", async () => {
    const reread = heldAnswer();
    await afterSave(reread.answer, () => Promise.resolve(SAVED_SENT));
    await refusedSave();
    await waitFor(() => expect(reads()).toBe(3));
    const again = tryAgain();
    expect(again).toBeDisabled();
    act(() => { again.click(); });
    await settle();
    expect(reads()).toBe(3);
    expect(screen.queryByTestId("provider-directory-notice")).toBeNull();   // nothing is said before the re-read answers
    await act(async () => { reread.reject(new Error("Network Error")); });
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    await waitFor(() => expect(tryAgain()).toBeEnabled());
    fireEvent.click(tryAgain());
    await waitFor(() => expect(screen.queryByTestId("provider-directory-listing-failed")).toBeNull());
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(READ);
    expect(reads()).toBe(4);
  });

  test.each([
    ["brings the listing", (read) => read.resolve(SAVED_SENT)],
    ["fails", (read) => read.reject(new Error("Network Error"))],
  ])("Try again's read that %s after the sign-in changed changes nothing it finds, and does not hand its turn back", async (_, answer) => {
    const read = heldAnswer();
    await afterSave(read.answer);
    fireEvent.click(tryAgain());
    await waitFor(() => expect(reads()).toBe(3));
    mockCurrent = false;
    await act(async () => { answer(read); });
    await settle();
    expect(screen.getByTestId("provider-directory-listing-failed")).toBeInTheDocument();
    expect(screen.queryByTestId("provider-directory-submitted")).toBeNull();
    expect(screen.queryByTestId("provider-directory-notice")).toBeNull();
    expect(save()).toBeDisabled();
    expect(tryAgain()).toBeDisabled();
  });
});
