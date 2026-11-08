// Vet's names typed on AI drafts are offered, never applied, and using one links it so the server spends it on this document.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() }, fmtDate: (s) => s }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "author", barn_id: "barn", role: "horse_owner" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) }) }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => {
  const React = require("react"); const [files, setFiles] = React.useState([]);
  return { files, ready: true, busy: false, draftId: "private-draft", sync: async () => true, clearDisplay: () => setFiles([]), preserve: async (chosen) => { const item = { attachment_id: "a1", state: "ready", name: chosen.name }; setFiles([item]); return item; } };
} }));
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded", uploaded_by_role: "owner" };
const listing = (over = {}) => ({ data: { items: [doc], kinds: ["coggins_eia", "cvi", "vaccination_certificate"], kind_labels: { coggins_eia: "Coggins / EIA result", cvi: "Certificate of veterinary inspection" }, viewer: "owner", can_upload: true, can_archive: true, can_correct: true, ...over } });
const cvi = { job_id: "j1", veterinarian_name: "Dr. Pell", certificate_type: "health_certificate", typed_at: "2026-11-07" };
const coggins = { job_id: "j2", veterinarian_name: "Dr. First", certificate_type: "coggins", typed_at: "2026-11-06" };
const reads = (answers) => api.get.mockImplementation((url) => Promise.resolve(url.startsWith("/ai/") ? { data: { answers } } : listing()));
const draftReads = () => api.get.mock.calls.filter(([url]) => url.startsWith("/ai/"));
const show = () => render(<HorseDocumentsSection horseId="h1" />);
const file = () => fireEvent.change(screen.getByTestId("horse-documents-file"), { target: { files: [new File(["x"], "c.pdf", { type: "application/pdf" })] } });
const sent = () => api.post.mock.calls.map(([, body]) => body).find((body) => body?.data?.private_attachment_id).data;
const add = async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "hdoc_2" } } });
  file();
  await screen.findByTestId("horse-documents-held-files");
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  return sent();
};

beforeEach(() => { jest.clearAllMocks(); reads([cvi, coggins]); });

test("names are offered on an ordinary visit, and the form stays as it was until one is used", async () => {
  show();
  expect(await screen.findByTestId("horse-documents-typed-name-j1")).toHaveTextContent("Certificate of veterinary inspection: Dr. Pell, typed 2026-11-07");
  expect(screen.getByTestId("horse-documents-typed-names")).toHaveTextContent("Using one also sets the document type.");
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("");
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
  fireEvent.click(screen.getByTestId("horse-documents-typed-name-j1"));
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell");
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("cvi");
  expect(screen.queryByTestId("horse-documents-typed-name-j1")).toBeNull();
});

test("the document carries the link, so the server can spend the name", async () => {
  show();
  fireEvent.click(await screen.findByTestId("horse-documents-typed-name-j1"));
  expect(await add()).toMatchObject({ issuer: "Dr. Pell", kind: "cvi", certificate_job_id: "j1" });
});

test("a document with no name used sends no link", async () => {
  show();
  await screen.findByTestId("horse-documents-typed-name-j1");
  expect(await add()).not.toHaveProperty("certificate_job_id");
});

test("editing Issued by after using a name drops the link, and offers the name again", async () => {
  show();
  fireEvent.click(await screen.findByTestId("horse-documents-typed-name-j1"));
  fireEvent.change(screen.getByTestId("horse-documents-issuer"), { target: { value: "Dr. Bell" } });
  expect(screen.getByTestId("horse-documents-typed-name-j1")).toBeInTheDocument();
  expect(await add()).not.toHaveProperty("certificate_job_id");
});

test("using another replaces the first, in plain sight", async () => {
  show();
  fireEvent.click(await screen.findByTestId("horse-documents-typed-name-j1"));
  fireEvent.click(screen.getByTestId("horse-documents-typed-name-j2"));
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. First");
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
  expect(await add()).toMatchObject({ certificate_job_id: "j2" });
});

test("a correction offers only names for its kind, and keeps its kind when sent", async () => {
  show();
  fireEvent.click(await screen.findByTestId("horse-documents-correct-hdoc_1"));
  expect(screen.queryByTestId("horse-documents-typed-name-j1")).toBeNull();
  fireEvent.click(screen.getByTestId("horse-documents-typed-name-j2"));
  fireEvent.change(screen.getByTestId("horse-documents-correction-reason"), { target: { value: "Wrong date" } });
  expect(await add()).toMatchObject({ kind: "coggins_eia", supersedes_document_id: "hdoc_1", issuer: "Dr. First" });
});

test("a kind the form last held doesn't reach a correction of another", async () => {
  show();
  fireEvent.click(await screen.findByTestId("horse-documents-typed-name-j1"));
  fireEvent.click(screen.getByTestId("horse-documents-correct-hdoc_1"));
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
  fireEvent.change(screen.getByTestId("horse-documents-correction-reason"), { target: { value: "Wrong date" } });
  expect((await add()).kind).toBe("coggins_eia");
});

test("someone who can't add a document never asks", async () => {
  api.get.mockImplementation(() => Promise.resolve(listing({ can_upload: false, can_archive: false, can_correct: false })));
  show();
  await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(draftReads()).toHaveLength(0);
});

test.each([["none to offer", () => Promise.resolve({ data: { answers: [] } })], ["a failed read", () => Promise.reject(new Error("down"))]])("%s leaves the form as usual", async (_, read) => {
  api.get.mockImplementation((url) => (url.startsWith("/ai/") ? read() : Promise.resolve(listing())));
  show();
  await screen.findByTestId("horse-documents-form");
  await waitFor(() => expect(draftReads()).toHaveLength(1));
  expect(screen.queryByTestId("horse-documents-typed-names")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});
