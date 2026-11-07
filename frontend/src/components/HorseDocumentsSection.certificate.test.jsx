// The typed vet name is offered, never applied: the form may hold a restored draft, a correction or another certificate.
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
import { toast } from "sonner";
import { api } from "../lib/api";
import HorseDocumentsSection from "./HorseDocumentsSection";

const doc = { id: "hdoc_1", kind: "coggins_eia", kind_label: "Coggins / EIA result", title: "Coggins 2026", status: "uploaded", uploaded_by_role: "owner" };
const listing = (over = {}) => ({ data: { items: [doc], kinds: ["coggins_eia", "cvi", "vaccination_certificate"], kind_labels: {}, viewer: "owner", can_upload: true, can_archive: true, can_correct: true, ...over } });
const answered = { data: { job: { certificate_answer: { veterinarian_name: "Dr. Pell" }, draft_result: { care_evidence: { certificate: { type: "health_certificate" } } } } } };
const draftReads = () => api.get.mock.calls.filter(([url]) => url.startsWith("/ai/"));
const show = () => render(<HorseDocumentsSection horseId="h1" />);

beforeEach(() => {
  jest.clearAllMocks();
  window.history.pushState({}, "", "/owner/horses/h1?certificate_job=job%2F1#owner-horse-documents");
  api.get.mockImplementation((url) => Promise.resolve(url.startsWith("/ai/") ? answered : listing()));
});
afterEach(() => window.history.pushState({}, "", "/"));

test("the name is offered and the form stays as it was until the person uses it", async () => {
  show();
  expect(await screen.findByTestId("horse-documents-from-draft")).toHaveTextContent("Dr. Pell");
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("");
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
  expect(draftReads()).toEqual([["/ai/draft-jobs/job%2F1", expect.anything()]]);
  fireEvent.click(screen.getByTestId("horse-documents-from-draft-use"));
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell");
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("cvi");
  expect(screen.queryByTestId("horse-documents-from-draft")).toBeNull();
});

test("using it replaces what the form held, in plain sight", async () => {
  show();
  await screen.findByTestId("horse-documents-from-draft");
  fireEvent.change(screen.getByTestId("horse-documents-issuer"), { target: { value: "Dr. First" } });
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. First");
  fireEvent.click(screen.getByTestId("horse-documents-from-draft-use"));
  expect(screen.getByTestId("horse-documents-issuer")).toHaveValue("Dr. Pell");
});

test("a correction can't take the name, and keeps its own kind when sent", async () => {
  show();
  await screen.findByTestId("horse-documents-from-draft");
  fireEvent.click(screen.getByTestId("horse-documents-from-draft-use"));
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("cvi");
  fireEvent.click(screen.getByTestId("horse-documents-correct-hdoc_1"));
  expect(screen.getByTestId("horse-documents-kind")).toHaveValue("coggins_eia");
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "hdoc_2" } } });
  fireEvent.change(screen.getByTestId("horse-documents-correction-reason"), { target: { value: "Wrong date" } });
  fireEvent.change(screen.getByTestId("horse-documents-file"), { target: { files: [new File(["x"], "c.pdf", { type: "application/pdf" })] } });
  await waitFor(() => expect(screen.getByTestId("horse-documents-held-files")).toBeInTheDocument());
  fireEvent.click(screen.getByTestId("horse-documents-upload"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const body = api.post.mock.calls.map(([, sent]) => sent).find((sent) => sent?.data?.supersedes_document_id);
  expect(body.data.kind).toBe("coggins_eia");
});

test("while correcting, the name asks them to finish first", async () => {
  show();
  await screen.findByTestId("horse-documents-from-draft");
  fireEvent.click(screen.getByTestId("horse-documents-correct-hdoc_1"));
  expect(screen.getByTestId("horse-documents-from-draft")).toHaveTextContent("Finish or cancel this correction first.");
  expect(screen.queryByTestId("horse-documents-from-draft-use")).toBeNull();
});

test("someone who can't add a document is told so, and the draft isn't read", async () => {
  api.get.mockImplementation(() => Promise.resolve(listing({ viewer: "minor_owner", can_upload: false, can_archive: false })));
  show();
  expect(await screen.findByTestId("horse-documents-from-draft-refused")).toHaveTextContent("stays on your AI draft");
  expect(draftReads()).toHaveLength(0);
});

test.each([["no saved name", () => Promise.resolve({ data: { job: {} } })], ["an unreadable draft", () => Promise.reject(new Error("gone"))]])("%s says so and offers nothing", async (_, read) => {
  api.get.mockImplementation((url) => (url.startsWith("/ai/") ? read() : Promise.resolve(listing())));
  show();
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Type it here")));
  expect(screen.queryByTestId("horse-documents-from-draft")).toBeNull();
});

test("an ordinary visit neither reads a draft nor says anything", async () => {
  window.history.pushState({}, "", "/owner/horses/h1");
  show();
  await screen.findByTestId("horse-documents-row-hdoc_1");
  expect(draftReads()).toHaveLength(0);
  expect(screen.queryByTestId("horse-documents-from-draft-refused")).toBeNull();
});
