// The provider dashboard's document upload (ServiceProviderDashboard: useWorkspaceEditor with provider_document_editor)
// attaches a preserved file with the "attach" command. When the file is discarded between the command's check and its
// write, the server refuses before writing anything and records that on the receipt (core/provider_editor_commands
// register_documents: module_action_not_applied). The attempt is then released with the server's words, not held
// "awaiting a verified receipt" until the draft is discarded.
import React, { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "vet", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

const WORDS = "Preserve the complete file in this provider editor first";
let recovery, done;
function AttachHarness({ adapter }) {
  const [form, setForm] = useState({ horse_id: "h1", kind: "vet_report", title: "Trim notes" });
  const editor = useRegisteredEditor({ adapter, subjectId: "provider-dashboard", form, setForm, emptyForm: {},
    label: "Provider document", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p>{editor.error}</p>
    <p>{editor.pending ? "pending" : "clear"}</p><button onClick={() => editor.execute("attach", form)}>Attach</button></>;
}
const savedNothing = (adapter) => (url, body) => Promise.resolve({ data: { state: "rejected", request_id: body.request_id,
  adapter, action: "attach", rejection_code: "module_action_not_applied", requires_source_review: true, message: WORDS } });

beforeEach(() => {
  done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(() => recovery);
});

test("an attach the server proves saved nothing is released with the server's words, and the typed fields stay", async () => {
  api.post.mockImplementation(savedNothing("provider_document_editor"));
  render(<AttachHarness adapter="provider_document_editor" />);
  fireEvent.click(screen.getByText("Attach"));
  await screen.findByText(WORDS);
  expect(api.post).toHaveBeenCalledWith("/editor-commands/provider_document_editor/attach", expect.any(Object), expect.any(Object));
  expect(screen.getByText("clear")).toBeInTheDocument();
  expect(screen.queryByText(/awaiting a verified receipt/)).not.toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("Trim notes");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null }));
  expect(done).not.toHaveBeenCalled();
});

test("the same receipt from another provider editor is not trusted: the attempt stays held", async () => {
  api.post.mockImplementation(savedNothing("provider_message_editor"));
  render(<AttachHarness adapter="provider_message_editor" />);
  fireEvent.click(screen.getByText("Attach"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(screen.getByText("pending")).toBeInTheDocument();
  expect(done).not.toHaveBeenCalled();
});
