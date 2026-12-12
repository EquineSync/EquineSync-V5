// FF-26-R006, the recipient's side: opening a handed-off document. The download answers a signed link for a file in
// object storage, or the file's bytes for one kept in protected recovery storage (routes/provider_documents.py), and
// lib/openProtectedFile handles both. This file is about an Open that is refused, and about a second press.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import DocumentHandoffsReceived from "./DocumentHandoffsReceived";
import { api } from "../lib/api";
import { openProtectedFile } from "../lib/openProtectedFile";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "o1", role: "horse_owner" } }) }));
jest.mock("../lib/openProtectedFile", () => ({ openProtectedFile: jest.fn() }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const document = (id) => ({ id, kind: "vet_report", title: `Report ${id}`, filename: `${id}.pdf`, mime_type: "application/pdf", byte_size: 1200,
  uploaded_at: "2026-12-08T09:30:00+00:00" });
const HANDOFF = { id: "pdh1", horse_id: "h1", horse_name: "Comet", provider_user_id: "p1", provider_name: "Dr Vale", purpose: "visit_results",
  purpose_note: null, created_at: "2026-12-08T10:00:00+00:00", documents: [document("d1"), document("d2")] };
const FIRST = "document-handoffs-received-open-pdh1-d1";
const SECOND = "document-handoffs-received-open-pdh1-d2";
// A file is asked for as a blob (lib/openProtectedFile), so the body of a refused Open arrives as one: JSON from the
// app, text from what stands in front of it.
const refusedOpen = (status, body) => Object.assign(new Error(`status ${status}`), { response: { status,
  data: typeof body === "string" ? new Blob([body], { type: "text/plain" }) : new Blob([JSON.stringify(body)], { type: "application/json" }) } });
// The stored file's reader refuses with a code and a sentence (core/input_recovery.fail); a route refuses with a sentence.
const reader = (code, message) => ({ detail: { code, message } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

const GONE = "This document is no longer available to open here.";
const STORED = "This document's stored file could not be read, so it was not opened. Ask the provider who handed it to you for the file.";
const LATER = "This document cannot be opened right now. Try again later.";
const PLAIN = "This document could not be opened.";
const AGAIN = "This document could not be opened. Try again.";
const NO_ANSWER = "No answer came back, so the document was not opened. Check your connection and try again.";

beforeEach(() => { jest.clearAllMocks(); });

// The card says what happened in its own words: the server's sentences speak of drafts, retained bytes and policies,
// which a person handed a document knows nothing of. The list is read again only where the answer means the handoff,
// or this person's place in it, may have changed.
describe("a refused Open says so in the card's own words", () => {
  test.each([
    ["the handoff was withdrawn, or this person is no longer connected to the horse (404, the handoff's own check)",
      () => refusedOpen(404, { detail: "Document not found" }), GONE, 2],
    ["handoffs were switched off meanwhile (404, the route)", () => refusedOpen(404, { detail: "Not found" }), GONE, 2],
    ["a 404 from in front of the app, whose body is not JSON",
      () => refusedOpen(404, "<html><body><h1>404 Not Found</h1></body></html>"), GONE, 2],
    // The reader's 404 carries a code, as its other refusals do; a route's 404 carries a sentence. The handoff still
    // lists the document (the list does not look at the stored file), so the list is not read again for it.
    ["the stored file is no longer there (404, the stored file's reader)",
      () => refusedOpen(404, reader("file_unavailable", "File unavailable.")), STORED, 1],
    ["some of the stored bytes are missing (409)",
      () => refusedOpen(409, reader("attachment_incomplete", "Some retained bytes are unavailable.")), STORED, 1],
    ["the stored file's checksum does not match (409)",
      () => refusedOpen(409, reader("attachment_hash_mismatch", "Retained file checksum did not match.")), STORED, 1],
    ["the stored file waits on a retention policy migration (409)",
      () => refusedOpen(409, reader("recovery_policy_changed", "This private draft needs a reviewed policy migration before recovery. Its encrypted copy is retained.")), STORED, 1],
    ["the stored file could not be verified (422)",
      () => refusedOpen(422, reader("attachment_invalid", "The private attachment could not be verified.")), STORED, 1],
    ["the stored file cannot be unlocked for now (503)",
      () => refusedOpen(503, reader("recovery_key_unavailable", "This protected draft cannot currently be unlocked.")), LATER, 1],
    ["the session ended (401)", () => refusedOpen(401, { detail: "Session ended" }), PLAIN, 2],
    ["the account may not read it for now (403)", () => refusedOpen(403, { detail: "Email not verified" }), PLAIN, 2],
    ["a server error (500)", () => refusedOpen(500, "Internal Server Error"), AGAIN, 1],
    ["no answer at all", () => new Error("Network Error"), NO_ANSWER, 1],
  ])("%s", async (_, refusal, words, listReads) => {
    api.get.mockResolvedValue({ data: { items: [HANDOFF] } });
    openProtectedFile.mockRejectedValueOnce(refusal());
    render(<DocumentHandoffsReceived horseId="h1" />);
    fireEvent.click(await screen.findByTestId(FIRST));
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
    expect(toast.error).toHaveBeenCalledWith(words);
    await settle();
    expect(api.get).toHaveBeenCalledTimes(listReads);
    // The document is still listed here (this list still has it), and Open is offered again.
    expect(screen.getByTestId(FIRST)).toBeEnabled();
    expect(screen.getByTestId(FIRST).textContent).toBe("Open");
  });
});

test("while one document is being read a second press sends nothing, and no other document can be opened until it ends", async () => {
  api.get.mockResolvedValue({ data: { items: [HANDOFF] } });
  let finish;
  openProtectedFile.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  render(<DocumentHandoffsReceived horseId="h1" />);
  const first = await screen.findByTestId(FIRST);
  const second = screen.getByTestId(SECOND);
  fireEvent.click(first);
  await waitFor(() => expect(openProtectedFile).toHaveBeenCalledTimes(1));
  fireEvent.click(first);
  fireEvent.click(second);
  await settle();
  expect(openProtectedFile).toHaveBeenCalledTimes(1);
  expect(first.textContent).toBe("Opening…");
  expect(first).toBeDisabled();
  expect(second.textContent).toBe("Open");
  expect(second).toBeDisabled();
  await act(async () => { finish(true); });
  await waitFor(() => expect(first).toBeEnabled());
  expect(first.textContent).toBe("Open");
  fireEvent.click(second);
  await waitFor(() => expect(openProtectedFile).toHaveBeenCalledTimes(2));
  expect(openProtectedFile.mock.calls[1][0]).toBe("/me/document-handoffs/pdh1/documents/d2/download");
  expect(toast.error).not.toHaveBeenCalled();
});

// Each Open refused with 404 reads the list again, and Open is offered again while that read is still out, so two such
// reads can be out together and answer in either order. Only the later read's answer or failure is used.
// The story: the provider archives the second document, so its Open is refused with 404 and the list is read again
// (the earlier read). Before that answers the person presses its Open once more: refused again, and the list is read
// again (the later read), which answers first.
describe("a list read again that answers after a later one changes nothing", () => {
  const ONE_LEFT = { ...HANDOFF, documents: [document("d1")] };
  const CARD = "document-handoffs-received";
  // A list is not asked for as a blob, so its refusal carries the body as the server (or what stands in front) sent it.
  const refusedList = (status, data) => Object.assign(new Error(`status ${status}`), { response: { status, data } });
  const twoReadsOut = async (later) => {
    const reads = [];
    api.get.mockResolvedValueOnce({ data: { items: [HANDOFF] } })
      .mockImplementation(() => new Promise((resolve, reject) => { reads.push({ resolve, reject }); }));
    openProtectedFile.mockRejectedValue(refusedOpen(404, { detail: "Document not found" }));
    render(<DocumentHandoffsReceived horseId="h1" />);
    fireEvent.click(await screen.findByTestId(SECOND));
    await waitFor(() => expect(reads).toHaveLength(1));
    await waitFor(() => expect(screen.getByTestId(SECOND)).toBeEnabled());
    fireEvent.click(screen.getByTestId(SECOND));
    await waitFor(() => expect(reads).toHaveLength(2));
    await act(async () => { reads[1].resolve({ data: { items: later } }); });
    return reads[0];
  };

  test("its older list does not bring back a handoff the provider withdrew meanwhile", async () => {
    // Between the two reads the provider withdrew the handoff: the later read has nothing, the earlier one still has it.
    const earlier = await twoReadsOut([]);
    await waitFor(() => expect(screen.queryByTestId(CARD)).toBeNull());
    await act(async () => { earlier.resolve({ data: { items: [ONE_LEFT] } }); });
    await settle();
    expect(screen.queryByTestId(CARD)).toBeNull();
  });

  test("its failure does not mark the newer list as out of date", async () => {
    const earlier = await twoReadsOut([ONE_LEFT]);
    await waitFor(() => expect(screen.queryByTestId(SECOND)).toBeNull());
    await act(async () => { earlier.reject(refusedList(500, "Internal Server Error")); });
    await settle();
    expect(screen.queryByTestId(`${CARD}-stale`)).toBeNull();
    expect(screen.getByTestId(FIRST)).toBeInTheDocument();
  });

  test("its 404 does not take the newer list away", async () => {
    // Reachable while a deploy has two server instances answering with different settings: handoffs off for the
    // earlier read, on for the later one. The same guard is held by the two tests above.
    const earlier = await twoReadsOut([ONE_LEFT]);
    await waitFor(() => expect(screen.queryByTestId(SECOND)).toBeNull());
    await act(async () => { earlier.reject(refusedList(404, { detail: "Not found" })); });
    await settle();
    expect(screen.getByTestId(FIRST)).toBeInTheDocument();
  });
});
