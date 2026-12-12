// FF-28-R010 PR 1 (`draft_attachment_holds`, live): the staff composer's draft keeps the files its author chose. A
// chosen file that is no longer there shows as unavailable, and Send stays held until it is removed, so a message
// never goes without a file its author attached.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

let mockRestore = null, mockPending = null;
const mockSaved = {}, mockRecovery = { deferred: false, stuck: null, preserve: jest.fn(), copies: [], retained: false, writing: null };
const mockFiles = { initial: [], ready: true, error: "", calls: [] };
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "me", role: "barn_manager" } }) }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => {
  const React = require("react");
  mockSaved.value = options.value;   // what the draft would preserve
  const [ready, setReady] = React.useState(!mockRecovery.deferred);
  const [later, setLater] = React.useState(null);   // a state the draft moves to after it opened
  const [stuck, setStuck] = React.useState(mockRecovery.stuck);
  const [conflicts, setConflicts] = React.useState(null);
  const [chose, setChose] = React.useState(false);
  mockRecovery.finish = () => { if (mockRestore) options.onRestore({ form: mockRestore, pendingCreate: mockPending }); setReady(true); };
  mockRecovery.become = setLater;
  // As the real hook: a draft stuck in conflict, unavailable or error at open never restores its saved form.
  React.useEffect(() => { if (!mockRecovery.deferred && !mockRecovery.stuck && mockRestore) options.onRestore({ form: mockRestore, pendingCreate: mockPending }); }, []);
  // Review retained copies -> Continue with this copy, in the real hook's order: it reports ready while it writes the
  // chosen copy (mockRecovery.writing holds that moment open), and only then restores the copy's form.
  const copies = { conflicts, retainedCopies: mockRecovery.retained, loadConflicts: () => setConflicts(mockRecovery.copies),
    chooseConflict: async (id) => {
      mockRecovery.chooseCalls += 1;
      const copy = mockRecovery.copies.find((c) => c.id === id);
      // As the real hook: it first reads the account copy and archives the others, still in conflict
      // (mockRecovery.fetching holds that moment open). A failed choice restores nothing and leaves the conflict (the
      // hook reports the error itself).
      await mockRecovery.fetching;
      if (mockRecovery.chooseFails) return;
      setStuck(null); setLater("preserving");
      await mockRecovery.writing;
      options.onRestore({ form: copy.value.form, pendingCreate: null });
      setConflicts(null); setLater(null); setReady(true); setChose(true);
    } };
  if (stuck) return { ...copies, ready: false, restored: false, status: stuck, preserve: jest.fn().mockRejectedValue(new Error("unavailable")), complete: jest.fn() };
  const restored = (ready && Boolean(mockRestore)) || chose;
  // As the real hook: ready unless the state blocks it (it reports ready while it writes, e.g. "preserving").
  if (later) return { ...copies, ready: !["preparing", "unavailable", "error", "conflict", "locked", "completed"].includes(later), restored, status: later, preserve: later === "conflict" ? jest.fn().mockRejectedValue(new Error("Private recovery is unavailable.")) : mockRecovery.preserve, complete: jest.fn().mockResolvedValue(true) };
  return { ...copies, ready, restored, status: ready ? "ready" : "preparing", preserve: mockRecovery.preserve, complete: jest.fn().mockResolvedValue(true) };
} }));
jest.mock("../hooks/usePrivateAttachments", () => ({ __esModule: true, default: () => {
  const React = require("react");
  const [files, setFilesState] = React.useState(mockFiles.initial);
  const [reads, setReads] = React.useState(mockFiles.ready ? 1 : 0);
  const [busy, setBusy] = React.useState(mockFiles.busy);
  const [error, setError] = React.useState(mockFiles.error);
  const setFiles = (next) => { setFilesState(next); setReads((n) => n + 1); };   // a list in a test is a list read
  mockFiles.setFiles = setFiles; mockFiles.setBusy = setBusy;
  return { files, reads, ready: mockFiles.ready, error: error || mockFiles.error, offline: mockFiles.offline, busy, clearDisplay: () => setFilesState([]),
    // refresh reads the list again, as the real one does: busy at once, the list (what `server` holds, or the same one)
    // a moment later.
    refresh: async () => { mockFiles.refreshes += 1; setBusy(true);
      if (mockFiles.refreshGate) await mockFiles.refreshGate;   // a read still on its way
      if (mockFiles.refreshFails) return Promise.resolve().then(() => { setError(mockFiles.refreshFails); setBusy(false); throw new Error(mockFiles.refreshFails); });
      return Promise.resolve().then(() => { setFiles(mockFiles.server || ((old) => old)); setBusy(false); }); },
    // listLater: the file list hasn't re-rendered with a new file yet when the next one is checked.
    // preserveGate: an upload still running.
    preserve: async (file) => { if (mockFiles.preserveGate) await mockFiles.preserveGate; const row = { attachment_id: `id-${file.name}`, name: file.name, state: "ready" }; if (!mockFiles.listLater) setFiles((old) => [...old, row]); return row; },
    // retryReads: Try again reopens the list and reads it.
    retry: () => { mockFiles.calls.push(["retry"]); if (mockFiles.retryReads) { setError(""); setFiles(mockFiles.server || ((old) => old)); } },
    remove: async (id) => { mockFiles.calls.push(["remove", id]); setFiles((old) => old.filter((f) => f.attachment_id !== id)); },
    messageAttachment: async (id) => { mockFiles.calls.push(["messageAttachment", id]); return { attachment_id: `msg-${id}` }; } };
} }));
jest.mock("../components/MessageCareRecipients", () => () => null);
jest.mock("../components/MessageOutcomes", () => () => null);

import { api } from "../lib/api";
import Messaging from "./Messaging";

const row = (id, name) => ({ attachment_id: id, name, state: "ready" });
const UNAVAILABLE = "isn't available here. It may have been removed or already sent, your access may have changed, or it may still be saving from another device.";
const sends = () => api.post.mock.calls.filter(([url]) => url === "/messages");
const sendButton = () => screen.getByTestId("message-send");

beforeEach(() => {
  jest.clearAllMocks();
  mockRestore = null; mockPending = null; mockSaved.value = undefined; mockRecovery.deferred = false; mockRecovery.stuck = null;
  mockRecovery.preserve = jest.fn().mockResolvedValue(true);
  Object.assign(mockRecovery, { copies: [], retained: false, writing: Promise.resolve(), fetching: Promise.resolve(), chooseCalls: 0, chooseFails: false });
  Object.assign(mockFiles, { initial: [], ready: true, error: "", calls: [], listLater: false, offline: false, busy: false, refreshes: 0, server: null, refreshFails: "", retryReads: false, preserveGate: null, refreshGate: null });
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

test("while the draft's files are still being checked, Send holds and says so quietly", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  Object.assign(mockFiles, { ready: false, error: "" });
  await open();
  const held = await screen.findByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  expect(within(held).queryByRole("alert")).not.toBeInTheDocument();
  expect(sendButton()).toBeDisabled();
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
  expect(mockSaved.value.form.draft_attachment_ids).toEqual(["id-a.pdf", "id-b.pdf"]);
  // Removing a.pdf through the list drops it from what the draft says it chose: nothing is held afterwards.
  await act(async () => { fireEvent.click(within(screen.getByTestId("message-attachment-names")).getAllByRole("button", { name: "Remove file" })[0]); });
  expect(mockFiles.calls).toEqual([["remove", "id-a.pdf"]]);
  expect(mockSaved.value.form.draft_attachment_ids).toEqual(["id-b.pdf"]);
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

test("a draft saved before this change asks once: each listed file waits to be added", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only" };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  expect(screen.getByTestId("message-attachment-names")).toHaveTextContent("report.pdf · Not part of this message");
  expect(sendButton()).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Add report.pdf to this message" }));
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

test("picking several files at once never takes the draft past 20", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: Array.from({ length: 19 }, (_, i) => `f${i}`) };
  mockFiles.initial = Array.from({ length: 19 }, (_, i) => row(`f${i}`, `f${i}.pdf`));
  const { toast } = require("sonner");
  await open();
  const picked = ["x.pdf", "y.pdf", "z.pdf"].map((name) => new File(["%PDF"], name, { type: "application/pdf" }));
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: picked } }); });
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
  expect(mockSaved.value.form.draft_attachment_ids).toHaveLength(20);
  expect(mockSaved.value.form.draft_attachment_ids).toContain("id-x.pdf");
  expect(screen.queryByText(/y\.pdf/)).not.toBeInTheDocument();
});

async function leftOut() {
  // f2 is removed from the message while it is unavailable, then comes back (back online, say).
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  fireEvent.click(within(await screen.findByTestId("message-attachments-unavailable")).getByRole("button", { name: "Remove the unavailable file from this message" }));
  await act(async () => { mockFiles.setFiles([row("f1", "report.pdf"), row("f2", "xray.png")]); });
}

test("a file in the draft that isn't part of the message holds Send until the author decides", async () => {
  await leftOut();
  expect(screen.getByTestId("message-attachment-names")).toHaveTextContent("xray.png · Not part of this message");
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("1 file in this draft isn't part of the message. Add it to the message or remove it before sending.");
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
});

test("removing the left-out file sends the rest, and nothing is left to go with the next message", async () => {
  await leftOut();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Remove xray.png" })); });
  expect(mockFiles.calls).toEqual([["remove", "f2"]]);
  expect(sendButton()).not.toBeDisabled();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockFiles.calls).toEqual([["remove", "f2"], ["messageAttachment", "f1"]]);
});

test("a left-out file can be added back to the message", async () => {
  await leftOut();
  fireEvent.click(screen.getByRole("button", { name: "Add xray.png to this message" }));
  expect(mockSaved.value.form.draft_attachment_ids).toEqual(["f1", "f2"]);
  expect(sendButton()).not.toBeDisabled();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockFiles.calls).toEqual([["messageAttachment", "f1"], ["messageAttachment", "f2"]]);
});

test("the cap counts every file the draft holds, as the server does", async () => {
  // 19 chosen and one left out: the draft holds 20 active files, so a 21st isn't preserved.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: Array.from({ length: 19 }, (_, i) => `f${i}`) };
  mockFiles.initial = [...Array.from({ length: 19 }, (_, i) => row(`f${i}`, `f${i}.pdf`)), row("left", "left.pdf")];
  const { toast } = require("sonner");
  await open();
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "extra.pdf", { type: "application/pdf" })] } }); });
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
  expect(screen.queryByText(/extra\.pdf/)).not.toBeInTheDocument();
});

test("while a sent message is being checked, files it used up don't hold Check message", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockPending = { request_id: "msg-request-1" };
  mockFiles.initial = [];   // the created message consumed f1
  await open();
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).toHaveTextContent("Check message");
  expect(sendButton()).not.toBeDisabled();
});

test("several unavailable files without names each have their own Remove button", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  await open();
  const held = await screen.findByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("button", { name: "Remove unavailable file 1 from this message" })).toBeInTheDocument();
  expect(within(held).getByRole("button", { name: "Remove unavailable file 2 from this message" })).toBeInTheDocument();
});

test("a fresh composer carries nothing it didn't choose, so a file left in the draft store can't go unseen", async () => {
  // Nothing restored (a new page, or the form after a send): a file still in the draft's store waits to be added.
  mockFiles.initial = [row("left", "xray.png")];
  await open();
  expect(mockSaved.value.form.draft_attachment_ids).toEqual([]);
  expect(screen.getByTestId("message-attachment-names")).toHaveTextContent("xray.png · Not part of this message");
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Unrelated" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Hello" } });
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
});

test("after Add or Remove, focus stays with the files instead of falling to the page", async () => {
  await leftOut();
  fireEvent.click(screen.getByRole("button", { name: "Add xray.png to this message" }));
  expect(screen.getByTestId("message-files")).toHaveFocus();
});

test("a held Send says why to assistive technology", async () => {
  await leftOut();
  expect(sendButton()).toHaveAccessibleDescription("1 file in this draft isn't part of the message. Add it to the message or remove it before sending.");
});

test("a held Send's description is the reason, without the names of the buttons beside it", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  expect(sendButton()).toHaveAccessibleDescription("1 file chosen for this message isn't available, so it can't be sent yet.");
});

test("until the saved draft has restored, its files are only being checked: no Add or Remove, Send held", async () => {
  mockRecovery.deferred = true;
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  expect(screen.getByTestId("message-attachment-names")).not.toHaveTextContent("Not part of this message");
  expect(screen.queryByRole("button", { name: "Add report.pdf to this message" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove file" })).not.toBeInTheDocument();
  expect(screen.getByTestId("message-attachments")).toBeDisabled();
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  expect(sendButton()).toBeDisabled();
  await act(async () => { mockRecovery.finish(); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("after Remove file, focus stays with the files", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Remove file" })); });
  expect(screen.getByTestId("message-files")).toHaveFocus();
  expect(screen.getByRole("group", { name: "Files for this message" })).toBe(screen.getByTestId("message-files"));
});

test("Add keeps to the cap too, when another device has left the draft holding more", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: Array.from({ length: 20 }, (_, i) => `f${i}`) };
  mockFiles.initial = [...Array.from({ length: 20 }, (_, i) => row(`f${i}`, `f${i}.pdf`)), row("extra", "extra.pdf")];
  const { toast } = require("sonner");
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Add extra.pdf to this message" }));
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
  expect(mockSaved.value.form.draft_attachment_ids).toHaveLength(20);
});

test.each(["conflict", "unavailable", "error"])("while the private draft is in %s, no file is judged against a draft that never restored", async (status) => {
  // The saved draft chose f1, but the hook never restores it in this state, so the form's list is still empty: nothing
  // may call f1 left out, or remove it. The draft is the problem here, not the file list, so there is no Try again.
  mockRecovery.stuck = status;
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  expect(screen.getByTestId("message-attachment-names")).not.toHaveTextContent("Not part of this message");
  expect(mockSaved.value.form.draft_attachment_ids).toEqual([]);
  expect(screen.queryByRole("button", { name: /report\.pdf|Remove file|Try again/ })).not.toBeInTheDocument();
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(sendButton()).toBeDisabled();
});

test("picking several files at once never takes the draft past 20, even before the file list shows them", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: Array.from({ length: 19 }, (_, i) => `f${i}`) };
  mockFiles.initial = Array.from({ length: 19 }, (_, i) => row(`f${i}`, `f${i}.pdf`));
  mockFiles.listLater = true;
  const { toast } = require("sonner");
  await open();
  const picked = ["x.pdf", "y.pdf", "z.pdf"].map((name) => new File(["%PDF"], name, { type: "application/pdf" }));
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: picked } }); });
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
  expect(mockSaved.value.form.draft_attachment_ids).toHaveLength(20);
});

test.each(["error"])("a later %s state, after the draft opened, leaves its files judged, so Send isn't trapped", async (status) => {
  // A failed write after the restore: the form on this page is still the author's, and Send preserves it again.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become(status); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove file" })).toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("after a failed write, Send tries the draft again and sends the chosen files", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("error"); });
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(mockRecovery.preserve).toHaveBeenCalled();
  expect(mockFiles.calls).toEqual([["messageAttachment", "f1"]]);
});

test("a restored draft waits for its file list, so a draft saved before this change can't go without its files", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only" };
  Object.assign(mockFiles, { ready: false, initial: [] });
  await open();
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
  await act(async () => { mockFiles.ready = true; mockFiles.setFiles([row("f1", "report.pdf")]); });
  expect(screen.getByTestId("message-attachment-names")).toHaveTextContent("report.pdf · Not part of this message");
  expect(sendButton()).toBeDisabled();
});

test("a fresh composer doesn't wait for the file list: it can't carry a file it didn't choose", async () => {
  Object.assign(mockFiles, { ready: false, initial: [] });
  await open();
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Farrier Friday" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Bring Comet in" } });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("when a restored draft's file list can't be read, Send holds and Try again reads it again", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only" };
  Object.assign(mockFiles, { ready: false, error: "The private files couldn't be opened.", initial: [] });
  await open();
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(sendButton()).toBeDisabled();
  fireEvent.click(within(held).getByRole("button", { name: "Try again" }));
  expect(mockFiles.calls).toEqual([["retry"]]);
  expect(screen.getByTestId("message-files")).toHaveFocus();
  await act(async () => { Object.assign(mockFiles, { ready: true, error: "" }); mockFiles.setFiles([]); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("a file list read offline can't say a chosen file is gone: it can't be checked, and Try again reads it again", async () => {
  // Offline, the list holds only this device's copies; f2 may still be on the account.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [{ ...row("f1", "report.pdf"), offline: true }];
  await open();
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(held).not.toHaveTextContent(UNAVAILABLE);
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(within(held).queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
  expect(sendButton()).toBeDisabled();
  fireEvent.click(within(held).getByRole("button", { name: "Try again" }));
  expect(mockFiles.calls).toEqual([["retry"]]);
});

test("a saved copy under review shows how many files it chose, not their ids", () => {
  const { RecoveryStatus } = require("../context/InputRecoveryContext");
  render(<RecoveryStatus recovery={{ status: "conflict", loadConflicts: jest.fn(), chooseConflict: jest.fn(),
    conflicts: [{ id: "c1", label: "Saved copy", value: { form: { subject: "Vet report", draft_attachment_ids: ["3f2a-uuid", "9b1c-uuid"] } } }] }} />);
  expect(screen.getByText("form · files chosen: 2")).toBeInTheDocument();
  expect(screen.queryByText(/3f2a-uuid/)).not.toBeInTheDocument();
});

test("when the draft reopens, its files wait for it again", async () => {
  // E.g. the barn changes: until the draft restores again, the form on the page isn't the one to judge files against.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("preparing"); });
  await act(async () => { mockFiles.setFiles([row("f2", "xray.png")]); });
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  expect(held).not.toHaveTextContent(UNAVAILABLE);
  expect(screen.getByTestId("message-attachment-names")).not.toHaveTextContent("Not part of this message");
  expect(sendButton()).toBeDisabled();
});

test("once the draft is done, a restored draft with no files holds nothing", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only" };
  await open();
  await act(async () => { mockRecovery.become("completed"); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
});

test("a conflict after the draft opened holds Send until a copy is chosen, then reads the file list again", async () => {
  // Another tab's copy may have chosen files this page hasn't listed; until a copy is chosen nothing can be saved.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(screen.queryByRole("button", { name: /Remove|Add|Try again/ })).not.toBeInTheDocument();
  expect(sendButton()).toBeDisabled();
  const before = mockFiles.refreshes;
  mockFiles.server = [row("f1", "report.pdf"), row("f9", "xray.png")];
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f9"] });
  expect(mockFiles.refreshes).toBe(before + 1);
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("a file list read offline with no copies on this device can't say a chosen file is gone", async () => {
  // The files were kept on another device; this one holds none, so the offline list is empty.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  Object.assign(mockFiles, { initial: [], offline: true });
  await open();
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(held).not.toHaveTextContent(UNAVAILABLE);
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(within(held).queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
  expect(within(held).getByRole("button", { name: "Try again" })).toBeInTheDocument();
});

test("Try again waits while a file is still being preserved", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  Object.assign(mockFiles, { initial: [{ ...row("f1", "report.pdf"), offline: true }], busy: true });
  await open();
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("button", { name: "Try again" })).toBeDisabled();
});

test("a saved copy that chose no files says nothing about files", () => {
  const { RecoveryStatus } = require("../context/InputRecoveryContext");
  render(<RecoveryStatus recovery={{ status: "conflict", loadConflicts: jest.fn(), chooseConflict: jest.fn(),
    conflicts: [{ id: "c1", label: "Saved copy", value: { form: { subject: "Vet report", draft_attachment_ids: [] } } }] }} />);
  expect(screen.getByText("form · subject: Vet report")).toBeInTheDocument();
  expect(screen.queryByText(/files chosen/)).not.toBeInTheDocument();
});

// Review retained copies -> Continue with this copy, through the page.
async function chooseCopy(form) {
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
}

// Records whether a file was ever judged unavailable or left out on the page, even for a moment between two renders.
function watchUnavailable() {
  const seen = { unavailable: false, notPart: false };
  const observer = new MutationObserver((records) => {
    for (const r of records) {
      const texts = r.type === "characterData" ? [r.target.data] : [...r.addedNodes].map((n) => n.textContent || "");
      if (texts.some((t) => t.includes("isn't available"))) seen.unavailable = true;
      if (texts.some((t) => t.includes("Not part of this message"))) seen.notPart = true;
    }
  });
  observer.observe(document.body, { subtree: true, childList: true, characterData: true });
  return { seen, stop: () => observer.disconnect() };
}

test("a restore while the draft is ready reads the file list again before judging its files", async () => {
  // A restored copy (here chosen while ready) may carry f9, which another tab chose after this page read its list.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  mockRecovery.retained = true;
  await open();
  const before = mockFiles.refreshes;
  mockFiles.server = [row("f1", "report.pdf"), row("f9", "xray.png")];
  let read;
  mockFiles.refreshGate = new Promise((resolve) => { read = resolve; });
  const watch = watchUnavailable();
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f9"] });
  // The read after the restore is on its way: f9 is only being checked, never called unavailable.
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  await act(async () => { read(); });
  watch.stop();
  expect(watch.seen.unavailable).toBe(false);
  expect(mockFiles.refreshes).toBe(before + 1);
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("a restore after a conflict at open is never judged against the list read before it", async () => {
  mockRecovery.stuck = "conflict";
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  mockFiles.server = [row("f1", "report.pdf"), row("f9", "xray.png")];
  let written;
  mockRecovery.writing = new Promise((resolve) => { written = resolve; });
  const watch = watchUnavailable();
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f9"] });
  // The copy is being written; the form on the page is still the empty one, and f1 isn't judged against it.
  expect(screen.getByTestId("message-attachment-names")).not.toHaveTextContent("Not part of this message");
  await act(async () => { written(); });
  watch.stop();
  expect(watch.seen.unavailable).toBe(false);
  expect(watch.seen.notPart).toBe(false);   // not even while the chosen copy is written, before its form is restored
  expect(screen.getByTestId("message-attachment-names")).not.toHaveTextContent("Not part of this message");
  expect(sendButton()).not.toBeDisabled();
});

test("a conflict that ends without a restore judges the page's own files again, never Checking for good", async () => {
  // E.g. the journal reports "device" after a mirror lands while another tab's copy conflicted: no copy was chosen, so
  // the form on the page is still the author's.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  await act(async () => { mockRecovery.become("device"); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove file" })).toBeInTheDocument();
});

test("the list is read again only once nothing is being preserved", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  mockRecovery.retained = true;
  await open();
  const before = mockFiles.refreshes;
  await act(async () => { mockFiles.setBusy(true); });
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] });
  expect(mockFiles.refreshes).toBe(before);
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  await act(async () => { mockFiles.setBusy(false); });
  expect(mockFiles.refreshes).toBe(before + 1);
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
});

test("a fresh composer whose file list was read offline and empty says files can't be added yet, and offers Try again", async () => {
  Object.assign(mockFiles, { initial: [], offline: true });
  await open();
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Farrier Friday" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Bring Comet in" } });
  expect(sendButton()).not.toBeDisabled();   // nothing chosen, so nothing holds a text-only message
  const notice = screen.getByTestId("message-files-unreadable");
  expect(within(notice).getByRole("status")).toHaveTextContent("The file list can't be read right now, so files can't be added yet.");
  fireEvent.click(within(notice).getByRole("button", { name: "Try again" }));
  expect(mockFiles.calls).toEqual([["retry"]]);
  expect(screen.getByTestId("message-files")).toHaveFocus();
});

test("a draft that reopens after a conflict judges its files again once it opens", async () => {
  // E.g. the barn changes while a conflict is open: the new open has no saved draft to restore.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  await act(async () => { mockRecovery.become("preparing"); });
  await act(async () => { mockRecovery.become("ready"); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove file" })).toBeInTheDocument();
});

test("a draft restored before its file list arrives reads the list once", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  Object.assign(mockFiles, { ready: false, initial: [] });
  await open();
  await act(async () => { mockFiles.ready = true; mockFiles.setFiles([row("f1", "report.pdf")]); });
  expect(mockFiles.refreshes).toBe(0);   // the first read came after the restore
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("when the read after a restore fails, the files can't be checked, and Try again reads them", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  Object.assign(mockFiles, { initial: [row("f1", "report.pdf")], refreshFails: "The private files couldn't be read.", retryReads: true });
  await open();
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.click(within(held).getByRole("button", { name: "Try again" })); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("while a chosen copy is being written, Send holds, so the form it replaces can't go", async () => {
  // The hook reports ready while it writes the copy, a moment before the copy's form reaches the page.
  mockRestore = { subject: "Old", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  let written;
  mockRecovery.writing = new Promise((resolve) => { written = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
  await act(async () => { written(); });
  expect(sendButton()).not.toBeDisabled();
  fireEvent.click(sendButton());
  await waitFor(() => expect(sends()).toHaveLength(1));
  expect(sends()[0][1].subject).toBe("New");
});

test("a copy chosen while a file is still being preserved never takes the draft past 20", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  mockRecovery.retained = true;
  let uploaded;
  mockFiles.preserveGate = new Promise((resolve) => { uploaded = resolve; });
  const { toast } = require("sonner");
  await open();
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: [new File(["%PDF"], "x.pdf", { type: "application/pdf" })] } }); });
  const twenty = Array.from({ length: 20 }, (_, i) => `f${i}`);
  mockFiles.server = twenty.map((id) => row(id, `${id}.pdf`));
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: twenty });
  await act(async () => { uploaded(); });
  expect(mockSaved.value.form.draft_attachment_ids).toHaveLength(20);
  expect(mockSaved.value.form.draft_attachment_ids).not.toContain("id-x.pdf");
  expect(toast.error).toHaveBeenCalledWith("A message can carry at most 20 files.");
});

test("a chosen file this page can't find isn't called gone, and Check again reads the list again", async () => {
  // It may still be saving from another device that was offline.
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1", "f2"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(held).toHaveTextContent(`A chosen file ${UNAVAILABLE}`);
  expect(held).not.toHaveTextContent("no longer available");
  const before = mockFiles.refreshes;
  mockFiles.server = [row("f1", "report.pdf"), row("f2", "xray.png")];
  await act(async () => { fireEvent.click(within(held).getByRole("button", { name: "Check again" })); });
  expect(mockFiles.refreshes).toBe(before + 1);
  expect(screen.getByTestId("message-files")).toHaveFocus();
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("while a chosen copy is written, a form with no files can't be sent either", async () => {
  // Nothing chosen or listed, so no file holds Send: only the copy choice does.
  await open();
  fireEvent.change(screen.getByLabelText("Subject"), { target: { value: "Typed" } });
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: "Being replaced" } });
  await act(async () => { mockRecovery.become("conflict"); });
  let written;
  mockRecovery.writing = new Promise((resolve) => { written = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Chosen", visibility: "staff_only", draft_attachment_ids: [] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(sendButton()).toBeDisabled();
  await act(async () => { fireEvent.submit(screen.getByTestId("message-form")); });
  expect(sends()).toEqual([]);
  await act(async () => { written(); });
  expect(sendButton()).not.toBeDisabled();
});

test("a second click while a copy is written changes nothing, and the hold lasts until the copy arrives", async () => {
  mockRestore = { subject: "Old", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  let written;
  mockRecovery.writing = new Promise((resolve) => { written = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  const choose = screen.getByRole("button", { name: "Continue with this copy" });
  await act(async () => { fireEvent.click(choose); });
  await act(async () => { fireEvent.click(choose); });
  expect(mockRecovery.chooseCalls).toBe(1);
  expect(sendButton()).toBeDisabled();
  // Files hold Send too (f1 is chosen, and isn't judged while the copy is written): their notice is the one Send points
  // to, and the copy notice isn't shown beside it.
  expect(sendButton()).toHaveAccessibleDescription("Checking the files chosen for this message…");
  expect(screen.queryByText("Opening the chosen copy…")).not.toBeInTheDocument();
  await act(async () => { written(); });
  expect(sendButton()).not.toBeDisabled();
});

test("a copy choice that fails returns to the conflict hold, with the copies still there to review", async () => {
  mockRestore = { subject: "Old", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  mockRecovery.chooseFails = true;
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(within(screen.getByTestId("message-attachments-unavailable")).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(screen.getByRole("button", { name: "Continue with this copy" })).toBeInTheDocument();
  expect(sendButton()).toBeDisabled();
  mockRecovery.chooseFails = false;
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(mockRecovery.chooseCalls).toBe(2);   // the failed choice left nothing holding the next one
  expect(sendButton()).not.toBeDisabled();
});

test("files picked together that reach the cap during a restore say so once, and stop", async () => {
  mockRestore = { subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  mockRecovery.retained = true;
  let uploaded;
  mockFiles.preserveGate = new Promise((resolve) => { uploaded = resolve; });
  const { toast } = require("sonner");
  await open();
  const picked = ["x.pdf", "y.pdf"].map((name) => new File(["%PDF"], name, { type: "application/pdf" }));
  await act(async () => { fireEvent.change(screen.getByTestId("message-attachments"), { target: { files: picked } }); });
  const twenty = Array.from({ length: 20 }, (_, i) => `f${i}`);
  mockFiles.server = twenty.map((id) => row(id, `${id}.pdf`));
  await chooseCopy({ subject: "Vet report", body: "Attached", visibility: "staff_only", draft_attachment_ids: twenty });
  await act(async () => { uploaded(); });
  expect(toast.error.mock.calls.filter(([m]) => m === "A message can carry at most 20 files.")).toHaveLength(1);
  expect(screen.queryByText(/y\.pdf/)).not.toBeInTheDocument();
  expect(screen.getByTestId("message-attachment-names")).toHaveTextContent("x.pdf · Not part of this message");
  expect(sendButton()).toBeDisabled();
});

test("while a chosen copy is written, Send says why it is held", async () => {
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  let written;
  mockRecovery.writing = new Promise((resolve) => { written = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Chosen", visibility: "staff_only", draft_attachment_ids: [] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(sendButton()).toHaveAccessibleDescription("Opening the chosen copy…");
  await act(async () => { written(); });
  expect(screen.queryByText("Opening the chosen copy…")).not.toBeInTheDocument();
});

test("after a copy choice fails, a form with no files is released, and its notice is gone", async () => {
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  mockRecovery.chooseFails = true;
  let fetched;
  mockRecovery.fetching = new Promise((resolve) => { fetched = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Chosen", visibility: "staff_only", draft_attachment_ids: [] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(sendButton()).toHaveAccessibleDescription("Opening the chosen copy…");   // held while the choice runs
  await act(async () => { fetched(); });   // the choice fails
  expect(screen.queryByText("Opening the chosen copy…")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("while a chosen copy is being read, before it is written, the files are being checked: no alert", async () => {
  // The draft is still in conflict while the hook reads the account copy; that is no reason to alarm.
  mockRestore = { subject: "Old", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  let fetched;
  mockRecovery.fetching = new Promise((resolve) => { fetched = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("status")).toHaveTextContent("Checking the files chosen for this message…");
  expect(within(held).queryByRole("alert")).not.toBeInTheDocument();
  expect(sendButton()).toBeDisabled();
  await act(async () => { fetched(); });
  expect(screen.queryByTestId("message-attachments-unavailable")).not.toBeInTheDocument();
  expect(sendButton()).not.toBeDisabled();
});

test("a file list that can't be read while a copy is opened still says so, with Try again", async () => {
  mockRestore = { subject: "Old", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] };
  mockFiles.initial = [row("f1", "report.pdf")];
  await open();
  await act(async () => { mockRecovery.become("conflict"); });
  let fetched;
  mockRecovery.fetching = new Promise((resolve) => { fetched = resolve; });
  mockRecovery.copies = [{ id: "c1", label: "Saved copy", value: { form: { subject: "New", body: "Attached", visibility: "staff_only", draft_attachment_ids: ["f1"] } } }];
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Review retained copies" })); });
  mockFiles.offline = true;   // the list was read offline when the copy is chosen
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Continue with this copy" })); });
  expect(screen.getByLabelText("Subject")).toHaveValue("Old");   // the copy is still being opened
  const held = screen.getByTestId("message-attachments-unavailable");
  expect(within(held).getByRole("alert")).toHaveTextContent("The files chosen for this message can't be checked right now, so it can't be sent yet.");
  expect(within(held).queryByRole("status")).not.toBeInTheDocument();
  expect(within(held).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  await act(async () => { fetched(); });
});
