import React, { useState } from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import useProtectedDraft from "./useProtectedDraft";
import { sealRecovery } from "../lib/recoveryLifecycle";
import useParticipantReply from "./useParticipantReply";
import { InputRecoveryProvider } from "../context/InputRecoveryContext";
import { api } from "../lib/api";

const mockSessions = [];
let mockOpen;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "person", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: {}, activeBarn: { get: () => null } }));
jest.mock("../lib/protectedDraftJournal", () => ({
  recoveryError: () => "Recovery unavailable",
  ProtectedDraftSession: class {
    constructor(options) { this.options = options; this.write = jest.fn(async () => {}); this.flush = jest.fn(async () => true); this.mirror = jest.fn(); this.retryMirror = jest.fn(async () => true); mockSessions.push(this); }
    async open() { const result = await mockOpen(); if (!this.locked) { this.key = {}; this.options.onState({ status: "ready" }); } return result; }
    async seal() { this.locked = true; this.key = null; return true; }
  },
}));
let controls;
function Form({ resetToken = 0, initialValue = { text: "" } }) {
  const [value, setValue] = useState(initialValue);
  const [outcome, setOutcome] = useState("");
  controls = useProtectedDraft({ adapter: "ai_intake", resetToken, value, onRestore: setValue, onLock: () => setValue({ text: "" }) });
  return <><input aria-label="Private input" value={value.text} onChange={(e) => setValue({ text: e.target.value })} />
    <div>{controls.status}</div><div>{outcome}</div>
    <button onClick={async () => { try { await controls.preserve(value); setOutcome("durable"); } catch { setOutcome("blocked"); } }}>Submit</button></>;
}
beforeEach(() => { mockSessions.length = 0; mockOpen = async () => ({ restored: false }); });

function ReplyLeaveForm({ canReply = false, readCurrent = true, leave }) {
  const draft = useParticipantReply({ root: "root", parent: "original", sourceVersion: "original-source", readCurrent, canReply });
  return <><input aria-label="Restored reply" value={draft.form.body} readOnly />
    <button onClick={() => draft.recovery.guardLeave(leave).catch(() => {})}>Leave reply</button></>;
}
test.each([[false, null, false], [true, null, true], [false, { request_id: "original-request", state: "unknown" }, true]])(
  "restored reply canReply=%s pending=%s preserves input and current submission/check availability",
  async (canReply, pendingCreate, available) => {
    mockOpen = async () => ({ restored: true, value: { form: { body: "Retained private input", attachment_ids: [] }, pendingCreate } });
    api.get = jest.fn(async () => { throw { response: { status: 404 } }; }); api.post = jest.fn();
    const leave = jest.fn();
    render(<InputRecoveryProvider><ReplyLeaveForm canReply={canReply} leave={leave} /></InputRecoveryProvider>);
    await screen.findByDisplayValue("Retained private input");
    await act(async () => {});
    fireEvent.click(screen.getByRole("button", { name: "Leave reply" }));
    const button = screen.getByRole("button", { name: "Submit changes" });
    expect(button.disabled).toBe(!available);
    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    expect(leave).not.toHaveBeenCalled();
    if (available) {
      fireEvent.click(button);
      await screen.findByRole("alert");
      expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    }
    if (pendingCreate) expect(api.get).toHaveBeenCalledWith("/messages/conversation/reply-receipts", expect.objectContaining({ params: { conversation_id: "root", request_id: "original-request" } }));
    expect(api.post).not.toHaveBeenCalled();
    expect(mockSessions[0].locked).not.toBe(true);
  },
);

test("an open reply leave guard withdraws submit when its current context becomes read-only", async () => {
  mockOpen = async () => ({ restored: true, value: { form: { body: "Separate private input", attachment_ids: [] }, pendingCreate: null } });
  api.post = jest.fn(); const leave = jest.fn();
  const view = render(<InputRecoveryProvider><ReplyLeaveForm canReply leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue("Separate private input");
  fireEvent.click(screen.getByRole("button", { name: "Leave reply" }));
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
  view.rerender(<InputRecoveryProvider><ReplyLeaveForm canReply={false} leave={leave} /></InputRecoveryProvider>);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
  expect(screen.getByDisplayValue("Separate private input")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  expect(leave).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});
test("an open leave guard withdraws the pending receipt action during current-read refresh and keeps the draft", async () => {
  const value = { form: { body: "Retained original pending input", attachment_ids: [] }, pendingCreate: { request_id: "original-request", state: "unknown" } };
  mockOpen = async () => ({ restored: true, value });
  api.get = jest.fn(); api.post = jest.fn(); const leave = jest.fn();
  const view = render(<InputRecoveryProvider><ReplyLeaveForm leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(value.form.body);
  fireEvent.click(screen.getByRole("button", { name: "Leave reply" }));
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
  view.rerender(<InputRecoveryProvider><ReplyLeaveForm readCurrent={false} leave={leave} /></InputRecoveryProvider>);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  expect(screen.getByDisplayValue(value.form.body)).toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled(); expect(leave).not.toHaveBeenCalled();
  view.rerender(<InputRecoveryProvider><ReplyLeaveForm leave={leave} /></InputRecoveryProvider>);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
});
test("an unresolved billing confirmation can be privately flushed but cannot be discarded", async () => {
  render(<Form initialValue={{ text: "", pendingConfirmation: { request_id: "existing-request", state: "unknown" } }} />);
  await screen.findByText("ready");
  await expect(controls.flush()).resolves.toBe(true);
  await expect(controls.discard()).rejects.toThrow(/unresolved outcome/);
});
test("preserve fails closed before the current key is authorized", async () => {
  mockOpen = () => new Promise(() => {});
  render(<Form />);
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "new input" } });
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("blocked")).toBeInTheDocument();
  expect(mockSessions[0].write).not.toHaveBeenCalled();
});
test("early typing waits for the existing-copy scan even after the key is imported", async () => {
  let resolve; mockOpen = () => new Promise(done => { resolve = done; });
  render(<Form />);
  // Real open imports a key before its asynchronous IndexedDB lookup finishes.
  mockSessions[0].key = {};
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "typed during opening" } });
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("blocked");
  expect(mockSessions[0].write).not.toHaveBeenCalled();
  await expect(controls.flush()).rejects.toThrow(/preparing/);
  await expect(controls.discard()).rejects.toThrow(/preparing/);
  fireEvent(window, new Event("online")); expect(mockSessions[0].retryMirror).not.toHaveBeenCalled();
  await act(async () => resolve({ restored: false }));
  await waitFor(() => expect(mockSessions[0].write).toHaveBeenCalledWith({ text: "typed during opening" }));
  expect(mockSessions[0].write).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText("Private input")).toHaveValue("typed during opening");
  expect(screen.queryByText("conflict")).not.toBeInTheDocument();
});
test("preserve waits for durable commit and never hides storage failure", async () => {
  render(<Form />); await screen.findByText("ready");
  let reject;
  mockSessions[0].write.mockImplementation(() => new Promise((_resolve, fail) => { reject = fail; }));
  fireEvent.click(screen.getByText("Submit"));
  expect(screen.queryByText("durable")).not.toBeInTheDocument();
  await act(async () => reject(new Error("quota")));
  expect(await screen.findByText("blocked")).toBeInTheDocument();
  expect(mockSessions[0].flush).not.toHaveBeenCalled();
});
// An editor that says what an empty copy is (isEmptyCopy) builds its value at every render, as here.
function EditorForm() {
  const [text, setText] = useState(""); const [version, setVersion] = useState("v1");
  const recovery = useProtectedDraft({ adapter: "care_editor_x", value: { form: { text }, baseVersion: version, pendingCreate: null },
    dirty: Boolean(text), isEmptyCopy: (saved) => !saved.form.text });
  return <><input aria-label="Words" value={text} onChange={(e) => setText(e.target.value)} />
    <button onClick={() => setVersion("v2")}>Newer version</button><div>{recovery.status}</div></>;
}

test("words taken out again are written over the kept ones once; a newer version of the record alone writes nothing", async () => {
  render(<EditorForm />); await screen.findByText("ready"); await act(async () => {});
  const words = (text) => fireEvent.change(screen.getByLabelText("Words"), { target: { value: text } });
  const written = () => mockSessions[0].write.mock.calls.map(([value]) => `${value.form.text}/${value.baseVersion}`);
  words("Hay"); words("");
  expect(written()).toEqual(["Hay/v1", "/v1"]);
  fireEvent.click(screen.getByText("Newer version")); await act(async () => {});
  expect(written()).toHaveLength(2);
});

// The same editor while it holds an action that was sent. It knows the outcome only after saving it.
const HELD = { request_id: "one" };
function HeldForm({ optIn = true }) {
  const [renders, setRenders] = useState(0);
  controls = useProtectedDraft({ adapter: "care_editor_x", value: { form: { text: "" }, renders, pendingCreate: HELD },
    dirty: true, ...(optIn ? { isEmptyCopy: (saved) => !saved.form.text && !saved.pendingCreate } : {}) });
  return <><button onClick={() => setRenders((n) => n + 1)}>Render again</button><div>{controls.status}</div></>;
}
const held = async (props) => {
  render(<HeldForm {...props} />); await screen.findByText("ready"); await act(async () => {});
  const { write } = mockSessions[0];
  expect(write.mock.calls.map(([value]) => value.pendingCreate)).toEqual([HELD]); write.mockClear();
  return write;
};
const again = () => act(async () => { fireEvent.click(screen.getByText("Render again")); });
const settled = { form: { text: "" }, renders: 0, pendingCreate: null };

test("once an action's outcome is being saved, a render that still holds the action is not saved after it", async () => {
  const write = await held();
  let saved; write.mockImplementationOnce(() => new Promise((done) => { saved = done; }));
  let saving; act(() => { saving = controls.preserve(settled); });
  await again();
  await act(async () => { saved(); await saving; });
  await again();
  expect(write.mock.calls).toEqual([[settled]]);
});

test("an action whose outcome could not be saved is still saved as held", async () => {
  const write = await held();
  write.mockRejectedValueOnce(new Error("quota"));
  await act(async () => { await expect(controls.preserve(settled)).rejects.toThrow("quota"); });
  await again();
  await act(async () => { await controls.preserve({ ...settled, pendingCreate: HELD }); });   // the editor keeps it held
  await again();
  expect(write.mock.calls.map(([value]) => value.pendingCreate)).toEqual([null, HELD, HELD, HELD]);
});

test("an action that is held again after its outcome was saved is saved as held", async () => {
  const write = await held();
  await act(async () => { await controls.preserve(settled); });
  await act(async () => { await controls.preserve({ ...settled, pendingCreate: HELD }); });
  await again();
  expect(write.mock.calls.map(([value]) => value.pendingCreate)).toEqual([null, HELD, HELD]);
});

test("an editor that does not say what an empty copy is saves every render, as before", async () => {
  const write = await held({ optIn: false });
  await act(async () => { await controls.preserve(settled); });
  await again();
  expect(write.mock.calls.map(([value]) => value.pendingCreate)).toEqual([null, HELD]);
});

test("input typed before key loading is not overwritten by a restored draft", async () => {
  let resolve; mockOpen = () => new Promise((done) => { resolve = done; });
  render(<Form />);
  mockSessions[0].key = {};
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "new local text" } });
  expect(mockSessions[0].write).not.toHaveBeenCalled();
  mockSessions[0].state = (status, error) => mockSessions[0].options.onState({ status, error });
  await act(async () => resolve({ restored: true, value: { text: "earlier draft" } }));
  expect(screen.getByLabelText("Private input")).toHaveValue("new local text");
  expect(await screen.findByText("conflict")).toBeInTheDocument();
});
test("forced session sealing clears component plaintext and blocks later writes", async () => {
  render(<Form />); await screen.findByText("ready");
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "private note" } });
  await act(async () => { await sealRecovery(); });
  await waitFor(() => expect(screen.getByLabelText("Private input")).toHaveValue(""));
  expect(screen.getByText("locked")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("blocked")).toBeInTheDocument();
});
test("a late opening result cannot restore plaintext after a lock", async () => {
  let resolve; mockOpen = () => new Promise(done => { resolve = done; });
  render(<Form />); mockSessions[0].key = {};
  await act(async () => { await sealRecovery(); resolve({ restored: true, value: { text: "locked private copy" } }); });
  expect(screen.getByLabelText("Private input")).toHaveValue("");
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(controls.ready).toBe(false);
});
test.each(["loadConflicts", "chooseConflict"])("late %s cannot expose copies after a lock", async method => {
  render(<Form />); await screen.findByText("ready");
  let resolve; mockSessions[0][method === "loadConflicts" ? "readConflicts" : "resolveConflict"] = () => new Promise(done => { resolve = done; });
  let pending; await act(async () => { pending = controls[method]("copy"); });
  await act(async () => { await sealRecovery(); resolve({ text: "locked copy" }); await pending; });
  expect(screen.getByLabelText("Private input")).toHaveValue(""); expect(controls.conflicts).toBeNull();
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(controls.ready).toBe(false);
});
test("a late chosen copy cannot replace input in a new recovery session", async () => {
  const view = render(<Form />); await screen.findByText("ready");
  let resolve; mockSessions[0].resolveConflict = () => new Promise(done => { resolve = done; });
  let pending; await act(async () => { pending = controls.chooseConflict("copy"); });
  view.rerender(<Form resetToken={1} />); await waitFor(() => expect(mockSessions).toHaveLength(2));
  await act(async () => { resolve({ text: "previous session copy" }); await pending; });
  expect(screen.getByLabelText("Private input")).toHaveValue(""); expect(controls.restored).toBe(false);
});

test("reconnect retries only the active authorized private mirror and unregisters on unmount", async () => {
  const view = render(<Form />); await screen.findByText("ready");
  fireEvent(window, new Event("online"));
  expect(mockSessions[0].retryMirror).toHaveBeenCalledTimes(1);
  expect(mockSessions[0].write).not.toHaveBeenCalled();
  await act(async () => { await sealRecovery(); });
  fireEvent(window, new Event("online"));
  expect(mockSessions[0].retryMirror).toHaveBeenCalledTimes(1);
  view.unmount(); fireEvent(window, new Event("online"));
  expect(mockSessions[0].retryMirror).toHaveBeenCalledTimes(1);
});

// #1888, the lead's ruling on 4015cd75 (item 2): a refused open keeps the refusal's code, so a form can offer the way
// out that refusal has (the care plan's held-save exit, for plan_fields_only). Other failures carry none.
test.each([
  [{ response: { status: 403, data: { detail: { code: "plan_fields_only", message: "Ask a barn manager to tell the owner about this change." } } } }, "plan_fields_only"],
  [{ response: { status: 503 } }, null],
])("a refused open keeps its refusal's code (%#)", async (failure, code) => {
  mockOpen = async () => { throw failure; };
  render(<Form />);
  await waitFor(() => expect(controls.openFailed).toBe(true));
  expect(controls.status).toBe("unavailable");
  expect(controls.code).toBe(code);
});

// An action about to be sent: the copy that holds it is saved first, and the page takes it up after. A render from
// before that, kept afterwards, took the action out of the copy, and the next visit did not know it had been sent.
let hold;
function SendingForm({ resetToken = 0, asksOnlyWhileHeld = false }) {
  const [renders, setRenders] = useState(0); const [text, setText] = useState("Hay"); const [pendingCreate, setPending] = useState(null);
  const value = { form: { text }, renders, pendingCreate };
  controls = useProtectedDraft({ adapter: "care_editor_x", resetToken, value, dirty: asksOnlyWhileHeld ? Boolean(pendingCreate) : true, onRestore: () => {} });
  hold = (action) => setPending(action);
  return <><input aria-label="Words" value={text} onChange={(e) => setText(e.target.value)} />
    <button onClick={() => setRenders((n) => n + 1)}>Render again</button><div>{controls.status}</div></>;
}
const SENDING = { form: { text: "Hay" }, renders: 0, pendingCreate: HELD };
const sending = async (how = { holdsAction: true }, props = {}) => {
  const view = render(<SendingForm {...props} />); await screen.findByText("ready"); await act(async () => {});
  const { write } = mockSessions[0]; write.mockClear();
  let saved; write.mockImplementationOnce(() => new Promise((done) => { saved = done; }));
  let saving; act(() => { saving = controls.preserve(SENDING, how); });
  return { view, write, kept: () => write.mock.calls.map(([value]) => `${value.form.text}/${value.pendingCreate?.request_id || "none"}`),
    saved: () => act(async () => { saved(); await saving; }) };
};
const type = (text) => act(async () => { fireEvent.change(screen.getByLabelText("Words"), { target: { value: text } }); });

test("while an action is taken up, no render without it is saved over the copy that holds it", async () => {
  const { kept, saved } = await sending();
  await again();                 // while the copy is being saved
  await saved();
  await again();                 // saved, and the page has not taken the action up yet
  expect(kept()).toEqual(["Hay/one"]);
});

test("words typed meanwhile are saved with the action, by the first render that holds it", async () => {
  const { kept, saved } = await sending();
  await type("Hay, two flakes"); await saved();
  expect(kept()).toEqual(["Hay/one"]);
  expect(controls.dirty).toBe(true);
  await act(async () => hold(HELD));
  expect(kept()).toEqual(["Hay/one", "Hay, two flakes/one"]);
  await act(async () => hold(null));   // released: saved as any render again
  expect(kept()).toEqual(["Hay/one", "Hay, two flakes/one", "Hay, two flakes/none"]);
});

test("a copy that could not be saved holds nothing back: the form is saved as before", async () => {
  render(<SendingForm />); await screen.findByText("ready"); await act(async () => {});
  const { write } = mockSessions[0]; write.mockClear(); write.mockRejectedValueOnce(new Error("quota"));
  await act(async () => { await expect(controls.preserve(SENDING, { holdsAction: true })).rejects.toThrow("quota"); });
  await type("Oats");
  expect(write.mock.calls.map(([value]) => [value.form.text, value.pendingCreate])).toEqual([["Hay", HELD], ["Oats", null]]);
});

test("a form that does not say it is taking up an action is saved at every render, as before", async () => {
  const { kept, saved } = await sending({});
  await saved(); await type("Oats");
  expect(kept()).toEqual(["Hay/one", "Oats/none"]);
});

test("a form with nothing typed still counts as held until the action is taken up", async () => {
  const { saved } = await sending({ holdsAction: true }, { asksOnlyWhileHeld: true });
  await saved(); await again(); await again();
  expect(controls.dirty).toBe(true);
});

test("a form opened again while an action was being taken up is saved as before", async () => {
  const { view, saved } = await sending();
  await saved();
  view.rerender(<SendingForm resetToken={1} />); await act(async () => {});
  mockSessions[1].write.mockClear(); await type("Oats");
  expect(mockSessions[1].write.mock.calls.map(([value]) => value.form.text)).toEqual(["Oats"]);
});

test("a form put away while an action was being taken up counts new words again", async () => {
  const { saved } = await sending();
  await saved();
  mockSessions[0].id = "copy"; mockSessions[0].discard = jest.fn(async () => true);
  await act(async () => { await controls.discard(); });
  await type("Oats"); await again();
  expect(controls.dirty).toBe(true);
});

test("a kept copy chosen while an action was being taken up is saved as before", async () => {
  const { write, saved } = await sending();
  await saved();
  mockSessions[0].resolveConflict = jest.fn(async () => ({ form: { text: "Kept" }, renders: 0, pendingCreate: null }));
  await act(async () => { await controls.chooseConflict("copy"); });
  write.mockClear(); await type("Oats");
  expect(write.mock.calls.map(([value]) => value.form.text)).toEqual(["Oats"]);
});
