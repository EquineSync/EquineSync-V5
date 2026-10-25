// P01-E (D-08, R-420-03): a completed editor command whose outcome-audit row was not confirmed is
// still completed; the hook shows the gap (toast + auditNotice) and never repeats the action.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
import { toast } from "sonner";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "operator", barn_id: "hq", platform_role: "super_admin" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("sonner", () => ({ toast: { warning: jest.fn(), error: jest.fn(), success: jest.fn() } }));
let done;
function Harness() {
  const [form, setForm] = useState({});
  const editor = useRegisteredEditor({ adapter: "admin_user_action_editor", subjectId: "u1", recordId: "suspend", form, setForm, emptyForm: {}, label: "Account action", onSuccess: done });
  return <><p data-testid="notice">{editor.auditNotice ? editor.auditNotice.message : "none"}</p><button onClick={() => editor.execute("suspend", {})}>Submit</button></>;
}
beforeEach(() => {
  done = jest.fn(); api.get.mockReset(); api.post.mockReset(); toast.warning.mockReset();
  useProtectedDraft.mockImplementation(() => ({ preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true }));
});
const receipt = (id, result) => ({ state: "completed", request_id: id, adapter: "admin_user_action_editor", action: "suspend", result });
test("a lost outcome audit is shown as a warning and the action still completes once", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id, { id: "u1", ok: true, audit_action_id: "a1b2", audit_outcome: "success", audit_outcome_recorded: false }) }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(toast.warning).toHaveBeenCalledTimes(1);
  expect(toast.warning.mock.calls[0][0]).toMatch(/audit outcome row was not confirmed/);
  expect(toast.warning.mock.calls[0][0]).toMatch(/a1b2/);
  expect(screen.getByTestId("notice")).toHaveTextContent("The effect stands; the audit gap is recorded");
});
test("an uncertain outcome says so and does not repeat", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id, { id: "u1", ok: true, audit_action_id: "c3d4", audit_outcome: "uncertain", audit_outcome_recorded: true }) }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(toast.warning).toHaveBeenCalledTimes(1));
  expect(toast.warning.mock.calls[0][0]).toMatch(/uncertain/);
  expect(screen.getByTestId("notice")).toHaveTextContent("Do not repeat it");
  expect(api.post).toHaveBeenCalledTimes(1);
});
test("a confirmed outcome shows no notice", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id, { id: "u1", ok: true, audit_action_id: "e5f6", audit_outcome: "success", audit_outcome_recorded: true }) }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(toast.warning).not.toHaveBeenCalled();
  expect(screen.getByTestId("notice")).toHaveTextContent("none");
});

test("an unknown audit verification (explicit null) is shown as unknown, not hidden and not called a failure", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id, { id: "u1", ok: true, audit_action_id: "recovered-action", audit_outcome_recorded: null }) }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(toast.warning).toHaveBeenCalledTimes(1);
  expect(toast.warning.mock.calls[0][0]).toMatch(/not yet verified: the audit evidence is pending or the audit store could not be read/);
  expect(toast.warning.mock.calls[0][0]).toMatch(/recovered-action/);
  expect(screen.getByTestId("notice")).toHaveTextContent("The effect stands; do not repeat it; the verification is pending");
  expect(screen.getByTestId("notice")).not.toHaveTextContent("not confirmed");
});

test("a receipt that carries no audit fields at all claims nothing", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id, { id: "u1", ok: true }) }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(toast.warning).not.toHaveBeenCalled();
  expect(screen.getByTestId("notice")).toHaveTextContent("none");
});
