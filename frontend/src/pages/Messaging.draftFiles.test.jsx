// FF-28-R010 PR 1 (`draft_attachment_holds`, live): the staff composer's draft keeps the files its author chose. A
// chosen file that is no longer there shows as unavailable, and Send stays held until it is removed, so a message
// never goes without a file its author attached.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

let mockRestore = null;
const mockFiles = { initial: [], ready: true, error: "", calls: [] };
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  const React = require("react");
  React.useEffect(() => { if (mockRestore) options.onRestore({ form: mockRestore, pendingCreate: null }); }, []);
  return { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
} }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => {
  const React = require("react");
  const [files, setFiles] = React.useState(mockFiles.initial);
  mockFiles.setFiles = setFiles;
  return { files, ready: mockFiles.ready, error: mockFiles.error, busy: false, clearDisplay: () => setFiles([]),
    preserve: async (file) => { const row = { attachment_id: `id-${file.name}`, name: file.name, state: "ready" }; setFiles((old) => [...old, row]); return row; },
    remove: async (id) => { mockFiles.calls.push(["remove", id]); setFiles((old) => old.filter((f) => f.attachment_id !== id)); },
    messageAttachment: async (id) => { mockFiles.calls.push(["messageAttachment", id]); return { attachment_id: `msg-${id}` }; } };
} }));
jest.mock("../components/MessageCareRecipients", () => () => null);
jest.mock("../components/MessageOutcomes", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const row = (id, name) => ({ attachment_id: id, name, state: "ready" });
const UNAVAILABLE = "is no longer available. It may have been removed, already sent, or your access changed.";
const sends = () => api.post.mock.calls.filter(([url]) => url === "/messages");
const sendButton = () => screen.getByTestId("message-send");

beforeEach(() => {
  jest.clearAllMocks();
  mockRestore = null;
  Object.assign(mockFiles, { initial: [], ready: true, error: "", calls: [] });
  api.get.mockResolvedValue({ data: [] });
  api.post.mockResolvedValue({ data: { id: "m-new" } });
});

async function open() {
  await act(async () => { render(<Messaging />); });
  await screen.findByTestId("message-form");
}

test("a reopened draft shows a chosen file that is gone as unavailable, and holds Send", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  const held = await screen.findByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("1 file chosen for this message isn't available, so it can't be sent yet.");
  expect(held).toHaveTextContent(`A chosen file ${UNAVAILABLE}`);
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(mockFiles.calls).toEqual([]);
  expect(sends()).toEqual([]);
});

test("removing the unavailable file from the message releases Send, and only the files still there go", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  const held = await screen.findByTestId("message-attachments-unavailable");
  fireEvent.click(within(held).getByRole("button", { name: "Remove the unavailable file from this message" }));
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockFiles.calls).toEqual([["messageAttachment", "f1"]]);
  const body = sends()[0][1];
  expect(body.attachment_ids).toEqual(["msg-f1"]);
  expect(body).not.toHaveProperty("draft_attachment_ids");
});

test("a file chosen and then missing on this page is named", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf"), row("f2", "xray.png")];
  await open();
  await act(async () => { mockFiles.setFiles([row("f1", "report.pdf")]); });
  expect(await screen.findByTestId("message-attachments-unavailable")).toHaveTextContent(`xray.png ${UNAVAILABLE}`);
});

test("when the draft's files can't be checked, Send holds and says so", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  Object.assign(mockFiles, { ready: false, error: "Private file access has changed. Reopen after current access is confirmed." });
  await open();
  const held = await screen.findByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
});

test("adding a file records it in the draft, and removing it drops it", async () => {
  await open();
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Vet report" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Attached" } });
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "a.pdf", { type: "application/pdf" })] } }); });
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "b.pdf", { type: "application/pdf" })] } }); });
  await screen.findByText(/b\.pdf/);
  // Removing a.pdf through the list drops it from what the draft says it chose: nothing is held afterwards.
  await act(async () => { fireEvent.click(within(screen.getByTestId("message-attachment-names")).getAllByRole("button", { name: "Remove file" })[0]); });
  expect(mockFiles.calls).toEqual([["remove", "id-a.pdf"]]);
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockFiles.calls).toEqual([["remove", "id-a.pdf"], ["messageAttachment", "id-b.pdf"]]);
});

test("a file preserved on this page and then missing holds Send", async () => {
  await open();
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "a.pdf", { type: "application/pdf" })] } }); });
  await screen.findByText(/a\.pdf/);
  await act(async () => { mockFiles.setFiles([]); });   // e.g. discarded elsewhere, or access changed
  expect(await screen.findByTestId("message-attachments-unavailable")).toHaveTextContent(`a.pdf ${UNAVAILABLE}`);
  expect(sendButton()).toBeDisabled();
});

test("a draft saved before this change sends its listed files as before", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only" };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockFiles.calls).toEqual([["messageAttachment", "f1"]]);
  expect(sends()[0][1].attachment_ids).toEqual(["msg-f1"]);
});

test("a message keeps at most 20 files in its draft, and says so", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: Array.from({ length: 20 }, (_, i) => `f${i}`) };
  mockFiles.initial = Array.from({ length: 20 }, (_, i) => row(`f${i}`, `f${i}.pdf`));
  const { toast } = require("sonner");
  await open();
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "extra.pdf", { type: "application/pdf" })] } }); });
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
  expect(screen.queryByText(/extra\.pdf/)).not.toBeInTheDocument();
});
