// FF-01-R006: the horse documents list says what its read did. A failed read never reads as "No documents on file.",
// a failed refresh keeps the rows (marked stale), and a refused read takes away rows the viewer may no longer see.
// This section is on the provider dashboard's certificates card and on the horse care pages.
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
const failed = (detail = "boom") => Promise.reject({ response: { status: 500, data: { detail } } });
const refused = () => Promise.reject({ response: { status: 403, data: { detail: "Not allowed" } } });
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

test("a failed read says so with Try again and never claims there are no documents", async () => {
  reads = [() => failed({ code: "not a string" }), listing()];
  render(<HorseDocumentsSection horseId="h1" />);
  const problem = await screen.findByTestId("horse-documents-read-failed");
  expect(problem).toHaveTextContent("Documents could not be loaded. Check your connection before assuming there are none.");
  expect(screen.queryByText("No documents on file.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("horse-documents-row-hdoc_1")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-read-failed")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-stale")).toBeNull();   // a good answer clears the failure
});

test("a refusal closes any open question that names a document", async () => {
  reads = [listing(), failed, refused];
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads: it fails
  await screen.findByTestId("horse-documents-read-stale");
  fireEvent.click(screen.getByTestId("horse-documents-archive-hdoc_1"));          // ask again about the row still shown
  expect(screen.getByTestId("horse-documents-remove-confirm")).toHaveTextContent("Coggins 2026");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));            // this read is refused
  expect(await screen.findByTestId("horse-documents-read-refused")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-remove-confirm")).toBeNull();
  expect(screen.queryByText(/Coggins 2026/)).toBeNull();
});

test("a newer refusal wins over an older answer that lands after it", async () => {
  let older, newer;
  const hold = (set) => () => new Promise((resolve, reject) => set({ resolve, reject }));
  reads = [listing(), failed, hold((d) => { older = d; }), hold((d) => { newer = d; })];
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads: it fails
  await screen.findByTestId("horse-documents-read-stale");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));            // the older read
  fireEvent.click(screen.getByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing again: the newer read
  await waitFor(() => expect(newer).toBeDefined());
  await act(async () => { newer.reject({ response: { status: 403 } }); });
  expect(await screen.findByTestId("horse-documents-read-refused")).toBeInTheDocument();
  await act(async () => { older.resolve(listing()); });
  expect(screen.getByTestId("horse-documents-read-refused")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-row-hdoc_1")).toBeNull();
});

test("the first read says it is loading; a retry in flight says it is trying again", async () => {
  let first;
  reads = [() => new Promise((resolve, reject) => { first = { resolve, reject }; }), () => new Promise(() => {})];
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-loading")).toHaveTextContent("Loading documents…");
  await act(async () => { first.reject({ response: { status: 500 } }); });
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(screen.queryByText("No documents on file.")).toBeNull();
});

test("a refused first read is named, with no Try again and no empty line", async () => {
  reads = [refused];
  render(<HorseDocumentsSection horseId="h1" />);
  const problem = await screen.findByTestId("horse-documents-read-refused");
  expect(problem).toHaveTextContent("Documents aren't available to you.");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(screen.queryByText("No documents on file.")).toBeNull();
});

test("an answer with nothing says there is nothing", async () => {
  reads = [listing([])];
  render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByText("No documents on file.")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-read-failed")).toBeNull();
});

test("a failed refresh keeps the rows, marked stale; a refused one takes them away", async () => {
  reads = [listing(), failed, refused];
  render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads the list
  expect(await screen.findByTestId("horse-documents-read-stale")).toHaveTextContent("Documents could not be refreshed, so this list may be out of date.");
  expect(screen.getByTestId("horse-documents-row-hdoc_1")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByTestId("horse-documents-read-refused")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-row-hdoc_1")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-stale")).toBeNull();
});

// The section starts afresh for each horse (its key names the horse), so one horse's rows can't be "stale" for another.
test("another horse's failed read never shows the first horse's documents", async () => {
  reads = [listing(), failed];
  const { rerender } = render(<HorseDocumentsSection horseId="h1" />);
  expect(await screen.findByTestId("horse-documents-row-hdoc_1")).toBeInTheDocument();
  rerender(<HorseDocumentsSection horseId="h2" />);
  expect(await screen.findByTestId("horse-documents-read-failed")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-documents-row-hdoc_1")).toBeNull();
  expect(screen.queryByTestId("horse-documents-read-stale")).toBeNull();
});

test("a 404 still takes the whole section away (the viewer may not see this horse)", async () => {
  reads = [listing(), () => Promise.reject({ response: { status: 404 } })];
  const { container } = render(<HorseDocumentsSection horseId="h1" />);
  fireEvent.click(await screen.findByTestId("horse-documents-archive-hdoc_1"));
  fireEvent.click(screen.getByTestId("horse-documents-remove-confirm-confirm"));   // removing reloads: 404
  await waitFor(() => expect(container.querySelector('[data-testid="horse-documents"]')).toBeNull());
  expect(screen.queryByTestId("horse-documents-read-refused")).toBeNull();
});
