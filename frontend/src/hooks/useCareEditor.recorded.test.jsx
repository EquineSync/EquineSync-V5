// FF-39-R001/R002: what a care editor leaves behind once its action is recorded, on the real draft hooks and leave guard.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { InputRecoveryProvider, useInputRecovery } from "../context/InputRecoveryContext";
import useCareEditor from "./useCareEditor";
import { api } from "../lib/api";
import { emptyStore, kept, settle } from "../testSupport/keptDraftStore";
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", role: "barn_manager", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("../lib/protectedDraftJournal", () => require("../testSupport/keptDraftStore").journal);

const left = jest.fn();
function Screen({ first, options }) {
  const [form, setForm] = useState(first);
  const { requestLeave } = useInputRecovery();
  const editor = useCareEditor({ name: "profile", subjectId: "horse", form, setForm, label: "Care", ...options?.(setForm) });
  return <>
    {Object.keys(first).map((key) => <input key={key} aria-label={key} value={form[key] || ""} onChange={(e) => setForm({ ...form, [key]: e.target.value })} />)}
    <button disabled={editor.disabled} onClick={() => editor.execute("save", { note: form.note })}>Save</button>
    <button onClick={() => requestLeave(async () => { left(); return true; })}>Leave</button>
    <p data-testid="error">{editor.error}</p>
  </>;
}
const show = (props) => render(<MemoryRouter><InputRecoveryProvider><Screen {...props} /></InputRecoveryProvider></MemoryRouter>);
const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const save = async (times = 1) => {
  await waitFor(() => expect(screen.getByText("Save")).toBeEnabled());
  fireEvent.click(screen.getByText("Save"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(times)); await settle();
};
const leave = async () => { fireEvent.click(screen.getByText("Leave")); await settle(); return Boolean(screen.queryByRole("alertdialog")); };

beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  emptyStore(); left.mockReset(); api.get.mockReset(); api.post.mockReset();
  api.get.mockResolvedValue({ data: { source_version: "source-1" } });
  api.post.mockImplementation(async (path, body) => ({ data: { state: "completed", adapter: "care_editor_profile", action: "save", request_id: body.request_id, result: { ok: true } } }));
});

test("a form that shows the saved record stays on screen, is not a draft, and a later change to it is", async () => {
  const props = { first: { note: "" } };
  const view = show(props); await settle();
  type("note", "Hay at six"); await save();
  expect(screen.getByLabelText("note")).toHaveValue("Hay at six");
  expect(kept.size).toBe(0);
  expect(await leave()).toBe(false); expect(left).toHaveBeenCalledTimes(1);
  type("note", "Hay at seven"); await settle();
  expect(await leave()).toBe(true);
  view.unmount(); show(props); await settle();
  expect(screen.getByLabelText("note")).toHaveValue("Hay at seven");
});

test("the same press again on a form left on screen is refused, not sent twice", async () => {
  show({ first: { note: "" } }); await settle();
  type("note", "Hay at six"); await save();
  api.get.mockResolvedValue({ data: { source_version: "source-2" } });
  await waitFor(() => expect(screen.getByText("Save")).toBeEnabled());
  fireEvent.click(screen.getByText("Save")); await settle();
  expect(screen.getByTestId("error")).toHaveTextContent("already been recorded");
  expect(api.post).toHaveBeenCalledTimes(1);
  type("note", "Hay at seven"); await save(2);
});

test("what onSuccess clears counts as clear, not as a change", async () => {
  show({ first: { note: "" }, options: (setForm) => ({ onSuccess: () => { setForm({ note: "" }); } }) }); await settle();
  type("note", "Hay at six"); await save();
  expect(screen.getByLabelText("note")).toHaveValue("");
  expect(kept.size).toBe(0);
  expect(await leave()).toBe(false);
});

test("leaving while the page still refreshes after a recorded action asks nothing", async () => {
  let refreshed;
  show({ first: { note: "" }, options: () => ({ onSuccess: () => new Promise((done) => { refreshed = done; }) }) }); await settle();
  type("note", "Hay at six"); await save();
  expect(await leave()).toBe(false); expect(left).toHaveBeenCalledTimes(1);
  refreshed(); await settle();
});

test("with several forms in one copy, what was typed in the others is still kept and asked about", async () => {
  const props = { first: { note: "", other: "" }, options: (setForm) => ({ holdsInput: (saved) => Boolean(saved.note || saved.other),
    onSuccess: () => { setForm((form) => ({ ...form, note: "" })); } }) };
  const view = show(props); await settle();
  type("note", "Sent words"); type("other", "Not sent yet"); await save();
  expect(JSON.parse(kept.get("care_editor_profile:horse"))).toEqual(expect.objectContaining({ form: { note: "", other: "Not sent yet" }, pendingCreate: null }));
  expect(await leave()).toBe(true);
  view.unmount(); show(props); await settle();
  expect(screen.getByLabelText("note")).toHaveValue("");
  expect(screen.getByLabelText("other")).toHaveValue("Not sent yet");
});

test("with several forms in one copy and nothing left in any, leaving asks nothing", async () => {
  show({ first: { note: "", other: "" }, options: (setForm) => ({ holdsInput: (saved) => Boolean(saved.note || saved.other),
    onSuccess: () => { setForm((form) => ({ ...form, note: "" })); } }) }); await settle();
  type("note", "Sent words"); await save();
  expect([...kept.values()].join()).not.toContain("Sent words");
  expect(await leave()).toBe(false);
});
