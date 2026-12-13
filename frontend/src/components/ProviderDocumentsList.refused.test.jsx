// FD-2026-09-09-28: the owner's read-only list of provider reports, when Open is refused.
// A file is asked for as a blob (lib/openProtectedFile, not replaced here), so the body of a refused Open arrives as
// one, with the status beside it: JSON from the app, text or a page from what stands in front of it. The sentences are
// the ones GET /horses/{horse_id}/provider-documents/{document_id}/download answers (routes/provider_documents.py and
// the core functions it calls).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { toast } from "sonner";
import { api } from "../lib/api";
import ProviderDocumentsList from "./ProviderDocumentsList";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s, activeBarn: { get: () => "barn" } }));
jest.mock("sonner", () => ({ toast: { error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner", barn_id: "barn" } }) }));

const LIST = "/horses/h1/provider-documents";
const OPEN = "/horses/h1/provider-documents/pdoc_1/download";
const REPORT = { id: "pdoc_1", kind: "farrier_report", title: "Trim notes", filename: "trim.pdf", provider_name: "Sam Farrier", uploaded_at: "2026-09-22" };
const GENERIC = "Could not open the report.";
const failed = (status, data) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data } });
// The app refuses in JSON; what stands in front of it answers with text or a page.
const refusedOpen = (status, body, type = "text/plain") => failed(status,
  typeof body === "string" ? new Blob([body], { type }) : new Blob([JSON.stringify(body)], { type: "application/json" }));
// The stored file's reader refuses with a code and a sentence (core/input_recovery.fail); a route refuses with a sentence.
const reader = (code, message) => ({ detail: { code, message } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

// The list answers, then Open is pressed and refused. The real lib/openProtectedFile asks for the file as a blob.
const pressOpen = async (failure) => {
  api.get.mockImplementation((path) => (path === LIST
    ? Promise.resolve({ data: { viewer: "owner", items: [REPORT] } }) : Promise.reject(failure)));
  const view = render(<ProviderDocumentsList horseId="h1" />);
  fireEvent.click(await screen.findByTestId("provider-documents-list-open-pdoc_1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(OPEN, expect.objectContaining({ responseType: "blob" })));
  return view;
};
const said = async (words) => {
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  expect(toast.error).toHaveBeenCalledWith(words);
  await settle();
  expect(toast.error).toHaveBeenCalledTimes(1);
};

describe("a refused Open says the server's sentence", () => {
  test.each([
    ["the provider archived the report since the list was read (404)", 404, "Document not found"],
    ["the horse is no longer this person's to read (404)", 404, "Horse not found"],
    ["the account's role no longer reads care records (403)", 403, "Insufficient permissions"],
    ["a stored file whose upload was never confirmed (409)", 409, "Document upload is not confirmed"],
    ["a file in object storage whose upload was never confirmed (409)", 409, "Document upload has not been confirmed"],
  ])("%s", async (_, status, sentence) => {
    await pressOpen(refusedOpen(status, { detail: sentence }));
    await said(sentence);
  });
});

// The stored file's reader speaks of drafts, retained bytes, checksums and unsaved input (core/recovery_attachments.py,
// core/input_recovery.py): words for the person who uploaded a file from an editor, not for someone opening a
// report. So a coded refusal is told apart by its code and said in this list's own words, never the reader's.
const STORED = "This report's stored file could not be read, so it was not opened. Ask the provider who filed it for the file.";
const LATER = "This report cannot be opened right now. Try again later.";
describe("a refused Open that carries a code is said in the list's own words, and none of the reader's", () => {
  test.each([
    ["the stored file is no longer there (404)", 404, "file_unavailable", "File unavailable.", STORED],
    ["some of the stored bytes are missing (409)", 409, "attachment_incomplete", "Some retained bytes are unavailable.", STORED],
    ["the stored file's checksum does not match (409)", 409, "attachment_hash_mismatch", "Retained file checksum did not match.", STORED],
    ["the stored file could not be verified (422)", 422, "attachment_invalid", "The private attachment could not be verified.", STORED],
    ["the stored file's encryption data is invalid (422)", 422, "recovery_invalid", "Recovery encryption data is invalid.", STORED],
    ["the stored file waits on a policy change (409)", 409, "recovery_policy_changed",
      "This private draft needs a reviewed policy migration before recovery. Its encrypted copy is retained.", STORED],
    ["the stored file's key is unavailable (503)", 503, "recovery_key_unavailable", "This protected draft's encryption key is unavailable.", LATER],
    ["the stored file cannot be unlocked now (503)", 503, "recovery_key_unavailable", "This protected draft cannot currently be unlocked.", LATER],
    ["protected storage is not configured (503)", 503, "recovery_unavailable",
      "Protected recovery is not configured. Keep this screen open to retain unsaved input.", LATER],
  ])("%s", async (_, status, code, message, words) => {
    await pressOpen(refusedOpen(status, reader(code, message)));
    await said(words);
    expect(toast.error).not.toHaveBeenCalledWith(message);
  });
});

describe("a refused Open with nothing of the app's to say gets the list's own sentence, and none of the body's text", () => {
  test.each([
    ["a gateway's page (502)", () => refusedOpen(502, "<html><body><h1>502 Bad Gateway</h1></body></html>", "text/html"), "Bad Gateway"],
    ["a page from in front of the app (404)", () => refusedOpen(404, "<html><body><h1>404 Not Found</h1></body></html>", "text/html"), "Not Found"],
    ["a server error's plain text (500)", () => refusedOpen(500, "Internal Server Error"), "Internal Server Error"],
    ["a 422's list of fields", () => refusedOpen(422, { detail: [{ type: "missing", loc: ["query", "download"], msg: "Field required" }] }), "Field required"],
    ["JSON with no detail", () => refusedOpen(500, { error: "upstream connect error" }), "upstream connect error"],
    ["a detail with neither a code nor a message", () => refusedOpen(500, { detail: { reason: "worker timeout" } }), "worker timeout"],
  ])("%s", async (_, refusal, fragment) => {
    await pressOpen(refusal());
    await said(GENERIC);
    expect(JSON.stringify(toast.error.mock.calls)).not.toContain(fragment);
    expect(document.body).not.toHaveTextContent(fragment);
  });

  test("no answer at all", async () => {
    await pressOpen(new Error("Network Error"));
    await said(GENERIC);
  });
});

// A request that did not ask for a file is handed the parsed body. Open always asks for one, so this is only the
// same words for the same refusal, whichever way its body arrives.
test("a refusal whose body arrives already parsed says the server's sentence too", async () => {
  await pressOpen(failed(404, { detail: "Document not found" }));
  await said("Document not found");
});

// The body of a refused Open is read before the list speaks. The list can leave the page while it is read (the
// person, the barn or the horse on screen changed): nothing is said then, as for an answer that arrives after.
test("a refused Open still being read when the list leaves the page says nothing", async () => {
  const failure = refusedOpen(404, { detail: "Document not found" });
  let leave = () => {};
  // A browser's Blob reads itself with text(); the test DOM's has none, so this one is given its own.
  failure.response.data.text = jest.fn(() => { leave(); return Promise.resolve(JSON.stringify({ detail: "Document not found" })); });
  api.get.mockImplementation((path) => (path === LIST
    ? Promise.resolve({ data: { viewer: "owner", items: [REPORT] } }) : Promise.reject(failure)));
  const { unmount } = render(<ProviderDocumentsList horseId="h1" />);
  leave = unmount;
  fireEvent.click(await screen.findByTestId("provider-documents-list-open-pdoc_1"));
  await waitFor(() => expect(failure.response.data.text).toHaveBeenCalledTimes(1));
  await settle();
  expect(toast.error).not.toHaveBeenCalled();
});
