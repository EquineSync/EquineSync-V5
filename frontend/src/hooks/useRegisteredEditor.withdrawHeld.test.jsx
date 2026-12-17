// Two guards the other withdraw tests leave unproven. The button checks for itself that something is held, though every
// place that shows it has already checked. And an action sent again, then refused as different input, is settled from its
// recorded receipt rather than kept held, so that refusal must also leave a kept copy chosen meanwhile alone.
import React, { useState } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import WithdrawAction from "../components/WithdrawAction";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

const ADAPTER = "care_editor_profile";
let recovery, options, done, editorNow;

function Harness() {
  const [form, setForm] = useState({ name: "typed words" });
  const editor = useRegisteredEditor({ adapter: ADAPTER, subjectId: "horse-a", recordId: "feeding", sourceVersion: "v:1",
    form, setForm, emptyForm: {}, label: "Record", onSuccess: done, resendOnRecovery: true });
  editorNow = editor;
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p data-testid="line">{editor.error}</p>
    <button onClick={() => editor.execute("save", form)}>Submit</button><button onClick={editor.check}>Check</button></>;
}
const click = (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });

beforeEach(() => {
  done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation((value) => { options = value; return recovery; });
});

test("the withdraw button is not drawn with nothing held, even when a withdraw is offered", () => {
  const editor = { pending: true, canWithdraw: true, busy: false, locked: false, withdraw: jest.fn() };
  const button = () => screen.queryByRole("button", { name: "Withdraw this action" });
  const { rerender } = render(<WithdrawAction editor={editor} />);
  expect(button()).toBeEnabled();
  rerender(<WithdrawAction editor={{ ...editor, pending: null }} />);
  expect(button()).toBeNull();
});

test("a kept copy chosen before the action sent again is refused as different input keeps its own words and action", async () => {
  api.post.mockRejectedValueOnce(new Error("No answer"));
  render(<Harness />);
  await click("Submit");
  const id = api.post.mock.calls[0][1].request_id;
  // The check finds the action recorded, so it is sent again; the answer to that is still on its way.
  api.get.mockResolvedValue({ data: { request_id: id, adapter: ADAPTER, action: "save", state: "completed", result: { id: "row-1" } } });
  let refuse; api.post.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject; }));
  await click("Check");
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1].request_id).toBe(id);
  act(() => options.onRestore({ form: { name: "other words" }, baseVersion: "new",
    pendingCreate: { request_id: "other-command", action: "save", state: "unknown" } }));
  await act(async () => refuse({ response: { status: 409, data: { detail: { code: "editor_command_mismatch",
    message: "This request reference belongs to different input." } } } }));
  expect(screen.getByTestId("raw")).toHaveTextContent("other words");
  expect(editorNow.pendingAttempt?.request_id).toBe("other-command");
  expect(recovery.complete).not.toHaveBeenCalled();
  expect(done).not.toHaveBeenCalled();
  expect(screen.getByTestId("line").textContent).toBe("");
  expect(editorNow.busy).toBe(false);
});
