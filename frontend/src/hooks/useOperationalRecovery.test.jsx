import React, { StrictMode, useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useOperationalRecovery from "./useOperationalRecovery";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
let mockUser = { id: "manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let recovery, options, done;
function Harness() {
  const [form, setForm] = useState({ name: "unfinished" });
  const editor = useOperationalRecovery({ adapter: "onboarding_records", subjectId: "owners", action: "owners", form, setForm, emptyForm: {}, label: "Record", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p>{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p><p>{editor.locked ? "locked" : "open"}</p><button onClick={() => editor.submit(form)}>Submit</button><button onClick={editor.check}>Check</button></>;
}
beforeEach(() => {
  mockUser = { id: "manager", barn_id: "barn-a" }; done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(value => { options = value; return recovery; });
});
test("StrictMode synchronous guard preserves input before one scoped command", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { id: "owner-1" } } }); render(<StrictMode><Harness /></StrictMode>);
  fireEvent.click(screen.getByText("Submit")); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.post).toHaveBeenCalledWith("/onboarding/commands/owners", expect.objectContaining({ base_version: "new", data: { name: "unfinished" } }), { _expectedUser: "manager", _expectedBarn: "barn-a" });
  expect(recovery.preserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
});
test("lost response is reconciled by original scoped GET, never another POST", async () => {
  api.post.mockRejectedValue(new Error("Lost response")); api.get.mockResolvedValue({ data: { state: "completed", result: { id: "owner-1" } } }); render(<Harness />);
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("pending"); const id = api.post.mock.calls[0][1].request_id;
  fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get).toHaveBeenCalledWith(`/onboarding/receipts/owners/${id}`, { _expectedUser: "manager", _expectedBarn: "barn-a" });
});
test("restoring an uncertain command keeps input and never replays the action", async () => {
  render(<Harness />); act(() => options.onRestore({ form: { name: "retained invalid text" }, baseVersion: "new", pendingCreate: { request_id: "prior" } }));
  expect(screen.getByTestId("raw")).toHaveTextContent("retained invalid text"); expect(api.post).not.toHaveBeenCalled();
  api.get.mockResolvedValue({ data: { state: "pending" } }); fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/);
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test("only explicit guaranteed no-effect rejection clears pending input", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: { code: "onboarding_command_rejected", message: "Fix the input" } } } }).mockRejectedValue(new Error("Unknown write"));
  render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText("Fix the input"); expect(screen.getByText("clear")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("Unknown write"); expect(screen.getByText("pending")).toBeInTheDocument();
});
test("private preservation failure prevents official mutation", async () => {
  recovery.preserve.mockRejectedValue(new Error("Storage full")); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText("Storage full"); expect(api.post).not.toHaveBeenCalled();
});
test("late command cannot repaint after privacy lock", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  await act(async () => sealRecovery()); await act(async () => resolve({ data: { state: "completed", result: { id: "owner-1" } } }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(screen.getByTestId("raw")).not.toHaveTextContent("unfinished"); expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test("identity change prevents previous actor response from applying", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); const view = render(<Harness />); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  mockUser = { id: "other", barn_id: "barn-b" }; view.rerender(<Harness />); await act(async () => resolve({ data: { state: "completed", result: { id: "owner-1" } } }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(done).not.toHaveBeenCalled();
});
test("malformed completed receipt cannot clear private input", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: {} } }); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/); expect(recovery.complete).not.toHaveBeenCalled();
});
