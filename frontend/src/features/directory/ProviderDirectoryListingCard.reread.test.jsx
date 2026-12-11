// FF-27-R001: after a 409 the provider's listing is read again, and that read's own answer decides what the notice
// says. Only a read that put the listing in place is called "read again". A read that failed says the listing could
// not be read again, beside the card's own "could not be loaded" line and its Try again, until a later read has it.
// Refusal texts are the server's own (core/provider_directory.py).
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import ProviderDirectoryListingCard from "./ProviderDirectoryListingCard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: (d) => `date:${d}` }));
const mockConfig = {};
// The context is mocked, as in this folder's other test files: mockCurrent = false makes a late answer find the
// sign-in changed while the card is still on screen. In the app the card is emptied in that same commit; the two
// tests that use it pin that a late answer changes nothing it finds: no notice, and the listing as it was shown.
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
    expect(notice).toHaveTextContent(new RegExp(`^${NOT_READ.replace(/[.;,]/g, "\\$&")}$`));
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
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(new RegExp(`^${READ.replace(/[.;,]/g, "\\$&")}$`));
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

  test("after a failed re-read, Try again that fails too leaves the notice as it was", async () => {
    laterReads = [() => Promise.reject(new Error("Network Error")), () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } })];
    await refusedSave();
    expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    fireEvent.click(screen.getByText("Try again"));
    await waitFor(() => expect(reads()).toBe(3));
    await settle();
    expect(screen.getByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
    expect(screen.getByTestId("provider-directory-listing-failed")).toBeInTheDocument();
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

// Try again is a read, so it can be out while a save is sent. The listing's reads then answer in any order.
test("a read that was already out when the save was refused does not make the notice say the listing was read again", async () => {
  let earlier;
  // Read 2 fails (the reload after a good save), so Try again shows. Read 3 is Try again's, held. Read 4 is the
  // refused save's re-read, which fails.
  laterReads = [
    () => Promise.reject({ response: { status: 500, data: "Internal Server Error" } }),
    () => new Promise((resolve) => { earlier = resolve; }),
    () => Promise.reject(new Error("Network Error")),
  ];
  api.put.mockResolvedValueOnce({ data: draft });
  render(<ProviderDirectoryListingCard />);
  await screen.findByTestId("provider-directory-draft-form");
  fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "555-0111" } });
  fireEvent.click(screen.getByTestId("provider-directory-save"));
  await screen.findByTestId("provider-directory-listing-failed");
  await waitFor(() => expect(screen.getByTestId("provider-directory-save")).toBeEnabled());
  fireEvent.click(screen.getByText("Try again"));
  await waitFor(() => expect(reads()).toBe(3));
  await refusedSave();
  expect(await screen.findByTestId("provider-directory-notice")).toHaveTextContent(NOT_READ);
  expect(reads()).toBe(4);
  // What the earlier read brings is the listing as it was before the refusal: the draft as the good save left it.
  const saved = { ...draft, fields: { ...draft.fields, phone: { value: "555-0111", public: false } }, updated_at: "2026-12-01T10:05:00+00:00" };
  await act(async () => { earlier({ data: { listing, versions: [saved] } }); });
  await settle();
  const notice = screen.getByTestId("provider-directory-notice");
  expect(notice).toHaveTextContent(NOT_READ);
  expect(notice).not.toHaveTextContent("was read again");
});
