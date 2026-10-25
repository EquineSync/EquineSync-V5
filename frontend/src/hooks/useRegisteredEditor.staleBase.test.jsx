// FF-39-R013: a concurrent official edit changed the source after this
// editor loaded it. Preflight's editor_source_changed reaches the client as
// editor_command_rejected (backend/core/editor_commands.py): nothing was
// applied, so the attempt is released and the input stays. A change caught
// inside execution (care_source_conflict, after the receipt claim) is not
// known to be effect-free, so the attempt stays and is only read back.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn-a" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

let recovery, done;
function Harness() {
  const [form, setForm] = useState({ name: "my unfinished edit" });
  const editor = useRegisteredEditor({ adapter: "care_editor_profile", subjectId: "horse-a", recordId: "feeding", form, setForm,
    emptyForm: {}, baseVersion: "v1", label: "Record", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p data-testid="error">{editor.error}</p>
    <p>{editor.pending ? "pending" : "clear"}</p><button onClick={() => editor.execute("save", form)}>Submit</button></>;
}
beforeEach(() => {
  done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(() => recovery);
});

test("a preflight refusal for a newer version keeps the input and applies nothing", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "editor_command_rejected", message: "The source changed. Keep your private input and review the current record before submitting." } } } });
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent(/The source changed/));
  expect(screen.getByText("clear")).toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("my unfinished edit");
  expect(api.post.mock.calls[0][1]).toMatchObject({ base_version: "v1" });
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("a conflict caught during execution is read back by its receipt and never re-posted", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "care_source_conflict", message: "The record changed before this action could be applied. Check its saved action." } } } });
  api.get.mockImplementation(async () => ({ data: { state: "pending", request_id: api.post.mock.calls[0][1].request_id, adapter: "care_editor_profile", action: "save" } }));
  render(<Harness />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent(/record changed before this action/));
  expect(screen.getByText("pending")).toBeInTheDocument();
  const id = api.post.mock.calls[0][1].request_id;
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(`/editor-commands/care_editor_profile/save/${id}`, expect.anything()));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("raw")).toHaveTextContent("my unfinished edit");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});
