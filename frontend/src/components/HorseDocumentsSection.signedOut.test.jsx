// FF-01-R006 (R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was shown and
// say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them today."
// The read is a horse's documents (GET /horses/:id/documents). A 500, a 403 and a 404 are in
// HorseDocumentsSection.readStates.test.jsx ("a failed refresh keeps the rows, marked stale; a refused one takes them
// away", "a refusal closes any open question that names a document", "a 404 still takes the whole section away").
import React from "react";
import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("../lib/uploads", () => ({ sha256Hex: jest.fn(), putToIntent: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner", barn_id: "barn", role: "horse_owner" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => ({ files: [], ready: true, busy: false, draftId: "d", sync: async () => true, clearDisplay: () => {}, preserve: async () => null }) }));
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded", uploaded_by_role: "owner" };
const listing = (items = [doc]) => ({ data: { items, kinds: ["coggins_eia"], kind_labels: { coggins_eia: "Coggins / EIA result" }, viewer: "owner", can_upload: true, can_archive: true } });
const failed = () => Promise.reject({ response: { status: 500, data: { detail: "boom" } } });
// A request held open until the test ends it.
const held = () => {
  const request = {};
  request.promise = new Promise((resolve, reject) => { request.answer = resolve; request.fail = reject; });
  return request;
};
let reads;   // the documents list's answers, in order; the last one repeats
beforeEach(() => {
  jest.clearAllMocks();
  reads = [];
  api.get.mockImplementation((url) => {
    if (!/\/documents$/.test(url)) return Promise.resolve({ data: { answers: [] } });
    const next = reads.length > 1 ? reads.shift() : reads[0];
    return typeof next === "function" ? next() : Promise.resolve(next);
  });
  api.delete.mockResolvedValue({ data: {} });
});
const documentReads = () => api.get.mock.calls.filter(([url]) => /\/documents$/.test(url)).length;

test("a 401 on a refresh clears the rows, the stale note and the open question, and says to sign in again", async () => {
  const refresh = held();
  reads = [listing(), failed, () => refresh.promise];
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads: it fails
  await screen.findByTestId("horse-documents-read-stale");
  fireEvent.click(screen.getByTestId("horse-documents-archive-hdoc_1"));          // ask again about the row still shown
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));            // this read is held open
  await screen.findByRole("button", { name: "Trying again…" });
  // Just before the 401: the row, the form to add one, the stale note and the open question are all there.
  expect(screen.getByTestId("horse-documents-row-hdoc_1")).toHaveTextContent("Coggins 2026");
  expect(screen.getByTestId("horse-documents-form")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-read-stale")).toBeInTheDocument();
  expect(screen.getByTestId("horse-documents-remove-confirm")).toHaveTextContent("Coggins 2026");
  expect(screen.queryByTestId("horse-documents-read-signed-out")).toBeNull();
  expect(documentReads()).toBe(3);

  await act(async () => { refresh.fail({ response: { status: 401, data: { detail: "Not authenticated" } } }); });

  expect(screen.getByTestId("horse-documents-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByTestId("horse-documents-row-hdoc_1")).toBeNull();
  expect(screen.queryByText(/Coggins 2026/)).toBeNull();
  expect(screen.queryByTestId("horse-documents-form")).toBeNull();
  expect(screen.queryByTestId("horse-documents-remove-confirm")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-stale")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-failed")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-refused")).toBeNull();
  expect(screen.queryByTestId("horse-documents-empty")).toBeNull();
  expect(screen.queryByRole("button", { name: /Try/ })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText("Not authenticated")).toBeNull();
  // The section's own heading stays, and no further read is started.
  expect(screen.getByTestId("horse-documents")).toHaveTextContent("Horse documents");
  expect(documentReads()).toBe(3);
});

test("a first read that answers 401 says to sign in again in place of 'Loading documents…', never 'could not be loaded'", async () => {
  const first = held();
  reads = [() => first.promise];
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-loading")).toHaveTextContent("Loading documents…");

  await act(async () => { first.fail({ response: { status: 401 } }); });

  expect(screen.getByTestId("horse-documents-read-signed-out")).toHaveTextContent(/^Sign in again to see this\.$/);
  expect(screen.queryByTestId("horse-documents-loading")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-failed")).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByText("No documents on file.")).toBeNull();
  expect(documentReads()).toBe(1);
});

// Unchanged.
test("no response on a refresh still keeps the rows, marked stale with Try again, never the sign-in line", async () => {
  reads = [listing(), () => Promise.reject(new Error("Network Error"))];
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads the list
  expect(await screen.findByTestId("horse-documents-read-stale")).toHaveTextContent("Documents could not be refreshed, so this list may be out of date.");
  expect(screen.getByTestId("horse-documents-row-hdoc_1")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByTestId("horse-documents-read-signed-out")).toBeNull();
});

test("no response on the first read is still 'could not be loaded' with Try again, never the sign-in line", async () => {
  reads = [() => Promise.reject(new Error("Network Error"))];
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-read-failed")).toHaveTextContent(
    "Documents could not be loaded. Check your connection before assuming there are none.");
  expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByTestId("horse-documents-read-signed-out")).toBeNull();
  await waitFor(() => expect(documentReads()).toBe(1));
});
