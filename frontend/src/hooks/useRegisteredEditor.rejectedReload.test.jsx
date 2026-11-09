// A released attempt's page reload (onRejected) is waited for: the action stays busy, with its controls off, until the
// page has read the version and its rows again. Before, the controls came back while that read was still running, so
// for a moment the base could be newer than the rows shown (Add People has no loading state to cover it).
import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor, { REVIEW_REQUIRED } from "./useRegisteredEditor";
import useFinanceEditor from "./useFinanceEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

let recovery;
beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(() => recovery);
});

const rejectedReceipt = (body, adapter, action, code, message) => ({ state: "rejected", request_id: body.request_id, adapter, action,
  rejection_code: code, requires_source_review: true, ...(message ? { message } : {}) });

function Harness({ adapter, action, onRejected }) {
  const [form, setForm] = useState({ target_id: "r1" });
  const [base, setBase] = useState("v1");
  const editor = useRegisteredEditor({ adapter, subjectId: "subject", form, setForm, emptyForm: {}, label: "Record",
    baseVersion: base, setBaseVersion: setBase, onRejected });
  return <><p data-testid="error">{editor.error}</p><p data-testid="busy">{editor.busy ? "busy" : "idle"}</p>
    <p data-testid="pending">{editor.pending ? "pending" : "clear"}</p>
    <button disabled={editor.disabled} onClick={() => editor.execute(action, form)}>Act</button></>;
}

const deferred = () => { let resolve, reject; const promise = new Promise((y, n) => { resolve = y; reject = n; }); return { promise, resolve, reject }; };

test.each([
  ["workspace_module", "update", "module_action_not_applied", "Nothing was saved; the module changed."],
  ["workspace_invite_action", "resend", "module_action_not_applied", "Invitations changed."],
  // The lesson completion branch, with an async callback here. In the app, Lessons passes useFinanceEditor's
  // synchronous onRejected, so nothing there waits; the branch itself is what this pins.
  ["lesson_completion", "complete", "lesson_completion_not_applied", "Completion not recorded."],
])("%s: the controls stay off until the page has reloaded, then the reason shows", async (adapter, action, code, message) => {
  const reload = deferred();
  const onRejected = jest.fn(() => reload.promise);
  api.post.mockImplementation((url, body) => Promise.resolve({ data: rejectedReceipt(body, adapter, action, code, message) }));
  render(<Harness adapter={adapter} action={action} onRejected={onRejected} />);
  fireEvent.click(screen.getByText("Act"));
  await waitFor(() => expect(onRejected).toHaveBeenCalledTimes(1));
  expect(screen.getByTestId("busy")).toHaveTextContent("busy");     // still working: the rows aren't back yet
  expect(screen.getByText("Act")).toBeDisabled();
  expect(screen.getByTestId("error")).toHaveTextContent("");
  expect(screen.getByTestId("pending")).toHaveTextContent("clear"); // released, not held
  await act(async () => { reload.resolve(); });
  expect(screen.getByTestId("busy")).toHaveTextContent("idle");
  expect(screen.getByTestId("error")).toHaveTextContent(message);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a reload that fails does not undo the release: the reason still shows and nothing is held", async () => {
  const onRejected = jest.fn(() => Promise.reject(new Error("offline")));
  api.post.mockImplementation((url, body) => Promise.resolve({ data: rejectedReceipt(body, "workspace_module", "update", "module_action_not_applied", "Nothing was saved.") }));
  render(<Harness adapter="workspace_module" action="update" onRejected={onRejected} />);
  fireEvent.click(screen.getByText("Act"));
  await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("Nothing was saved."));
  expect(screen.getByTestId("pending")).toHaveTextContent("clear");
  expect(screen.getByTestId("busy")).toHaveTextContent("idle");
});

// The finance editor, outside Facilities, passes a synchronous onRejected: waiting for it changes nothing it sees.
function FinanceHarness({ onRestore }) {
  const [form, setForm] = useState({ amount_cents: 500 });
  const editor = useFinanceEditor({ adapter: "financial_reconciliation", subjectId: "inv-1", form, setForm, emptyForm: {}, label: "Adjustment", onRestore });
  return <><p data-testid="error">{editor.error}</p><p data-testid="base">{editor.baseVersion}</p>
    <button disabled={editor.disabled} onClick={() => editor.execute("adjust", form)}>Adjust</button></>;
}

test("a finance adjustment refused before its claim still asks for review, as before", async () => {
  const onRestore = jest.fn();
  api.get.mockResolvedValue({ data: { source_version: "f1" } });
  api.post.mockImplementation((url, body) => Promise.resolve({ data: rejectedReceipt(body, "financial_reconciliation", "adjust", "invoice_claim_not_acquired") }));
  render(<FinanceHarness onRestore={onRestore} />);
  await waitFor(() => expect(screen.getByText("Adjust")).toBeEnabled());
  fireEvent.click(screen.getByText("Adjust"));
  await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("This payment was not recorded by this action."));
  expect(screen.getByTestId("base")).toHaveTextContent(REVIEW_REQUIRED);
  expect(onRestore).toHaveBeenCalledWith(expect.objectContaining({ baseVersion: REVIEW_REQUIRED }));
  expect(screen.getByText("Adjust")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
});
