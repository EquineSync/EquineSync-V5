// FF-07-R009 (h): after a recorded action a care editor keeps its private copy, unless the editor says otherwise. One
// that opts out of an action completes the copy and opens empty once that action is recorded, so nothing it sent
// comes back as a draft. Every other action, and every editor that names no choice, keeps its copy as before.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import useCareEditor from "./useCareEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let options, preserve, complete;
const EMPTY = { note: "" };
function Harness({ retainOnSuccess }) {
  const [form, setForm] = useState(EMPTY);
  const editor = useCareEditor({ name: "profile", subjectId: "horse", form, setForm, emptyForm: EMPTY, label: "Care",
    ...(retainOnSuccess ? { retainOnSuccess } : {}) });
  return <>
    <input aria-label="note" value={form.note} onChange={(e) => setForm({ note: e.target.value })} />
    <p data-testid="error">{editor.error}</p>
    <button disabled={editor.disabled} onClick={() => editor.execute("create", { note: form.note })}>Create</button>
    <button disabled={editor.disabled} onClick={() => editor.execute("revoke", { note: form.note })}>Revoke</button>
  </>;
}
const lastPreserved = () => preserve.mock.calls[preserve.mock.calls.length - 1][0];
async function send(button, words) {
  await waitFor(() => expect(screen.getByText(button)).not.toBeDisabled());
  fireEvent.change(screen.getByLabelText("note"), { target: { value: words } });
  fireEvent.click(screen.getByText(button));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
}
beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  preserve = jest.fn().mockResolvedValue(true); complete = jest.fn().mockResolvedValue(true);
  useProtectedDraft.mockImplementation((value) => { options = value; return { ready: true, preserve, complete, guardLeave: (action) => action() }; });
  api.get.mockResolvedValue({ data: { source_version: "source-1" } });
  api.post.mockImplementation((path, body) => Promise.resolve({ data: { state: "completed", adapter: "care_editor_profile",
    action: path.split("/").pop(), request_id: body.request_id, result: { ok: true } } }));
});

test("an editor that names no choice keeps its copy after a recorded action, as before", async () => {
  render(<Harness />);
  await send("Create", "kept words");
  await waitFor(() => expect(lastPreserved()).toEqual(expect.objectContaining({ form: { note: "kept words" }, pendingCreate: null })));
  expect(complete).not.toHaveBeenCalled();
  expect(screen.getByLabelText("note")).toHaveValue("kept words");
});

test("an editor that opts out of an action completes its copy and opens empty once that action is recorded", async () => {
  render(<Harness retainOnSuccess={(result, action) => action !== "create"} />);
  await send("Create", "sent words");
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  expect(screen.getByLabelText("note")).toHaveValue("");
  // The only copy saved is the one held while the action was sent, and it is completed after that.
  expect(preserve).toHaveBeenCalledTimes(1);
  expect(preserve.mock.calls[0][0].pendingCreate).toEqual(expect.objectContaining({ action: "create" }));
  expect(complete.mock.invocationCallOrder[0]).toBeGreaterThan(preserve.mock.invocationCallOrder[0]);
  expect(options.dirty).toBe(false);                                                 // nothing is left to keep on leave
  expect(screen.getByTestId("error")).toHaveTextContent("");
});

test("a copy that is not kept takes its fingerprints with it, so the next copy carries nothing of what was sent", async () => {
  render(<Harness retainOnSuccess={(result, action) => action !== "create"} />);
  await send("Create", "sent words");
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByLabelText("note"), { target: { value: "new words" } });
  expect(options.value).toEqual(expect.objectContaining({ form: { note: "new words" }, acknowledged: null, submittedAction: null }));
});

test("a copy that is not kept also drops the fingerprint of the kept action before it", async () => {
  render(<Harness retainOnSuccess={(result, action) => action !== "create"} />);
  await send("Revoke", "reason words");
  await waitFor(() => expect(options.value.acknowledged).toEqual(expect.objectContaining({ action: "revoke" })));
  await send("Create", "sent words");
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByLabelText("note"), { target: { value: "new words" } });
  expect(options.value).toEqual(expect.objectContaining({ form: { note: "new words" }, acknowledged: null, submittedAction: null }));
});

test("the same editor keeps its copy for an action it does not opt out of", async () => {
  render(<Harness retainOnSuccess={(result, action) => action !== "create"} />);
  await send("Revoke", "reason words");
  await waitFor(() => expect(lastPreserved()).toEqual(expect.objectContaining({ form: { note: "reason words" }, pendingCreate: null })));
  expect(complete).not.toHaveBeenCalled();
  expect(screen.getByLabelText("note")).toHaveValue("reason words");
});

test("the editor's choice is asked with the recorded result and the action's name", async () => {
  const choice = jest.fn(() => true);
  render(<Harness retainOnSuccess={choice} />);
  await send("Revoke", "reason words");
  await waitFor(() => expect(choice).toHaveBeenCalledWith({ ok: true }, "revoke"));
});
