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
const changeReply = (text) => fireEvent.change(screen.getByLabelText("Restored reply"), { target: { value: text } });

// Since the lead's word on #1700 (7862055514) a restored reply left unchanged leaves without asking, so these tests
// change it this visit before leaving, to see what the leave dialog offers.
function ReplyLeaveForm({ canReply = false, readCurrent = true, leave }) {
  const draft = useParticipantReply({ root: "root", parent: "original", sourceVersion: "original-source", readCurrent, canReply });
  return <><input aria-label="Restored reply" value={draft.form.body}
    onChange={(e) => draft.setForm({ ...draft.form, body: e.target.value })} />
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
    changeReply("Retained private input, changed this visit");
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
  changeReply("Separate private input, changed");
  fireEvent.click(screen.getByRole("button", { name: "Leave reply" }));
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
  view.rerender(<InputRecoveryProvider><ReplyLeaveForm canReply={false} leave={leave} /></InputRecoveryProvider>);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
  expect(screen.getByDisplayValue("Separate private input, changed")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  expect(leave).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
});
test("an open leave guard withdraws the pending receipt action during current-read refresh and keeps the draft", async () => {
  const value = { form: { body: "Retained original pending input", attachment_ids: [] }, pendingCreate: { request_id: "original-request", state: "unknown" } };
  mockOpen = async () => ({ restored: true, value });
  api.get = jest.fn(); api.post = jest.fn(); const leave = jest.fn();
  const view = render(<InputRecoveryProvider><ReplyLeaveForm leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(value.form.body);
  changeReply(`${value.form.body}, changed`);
  fireEvent.click(screen.getByRole("button", { name: "Leave reply" }));
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeEnabled();
  view.rerender(<InputRecoveryProvider><ReplyLeaveForm readCurrent={false} leave={leave} /></InputRecoveryProvider>);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  expect(screen.getByDisplayValue(`${value.form.body}, changed`)).toBeInTheDocument();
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

// FF-05-R006 (#1704): the AI draft review keeps its input at the top of its copy, beside the save it may hold, with no
// form of its own.
function ReviewForm() {
  const [edits, setEdits] = useState({}); const [held, setHeld] = useState(null);
  const recovery = useProtectedDraft({ adapter: "ai_review", label: "AI draft review", onRestore: (saved) => setEdits(saved.candidateEdits),
    value: { reviewNote: "", candidateEdits: edits, candidateDisposition: {}, pendingSave: held },
    isEmptyCopy: (saved) => !Object.keys(saved.candidateEdits).length && !saved.pendingSave });
  return <><button onClick={() => setEdits({ "0.1": { item_name: "Part 1" } })}>Split</button>
    <button onClick={() => setEdits({})}>Undo split</button>
    <button onClick={() => setHeld({ request_id: "save-1" })}>Hold save</button><button onClick={() => setHeld(null)}>Release save</button>
    <div>{recovery.status}</div></>;
}
const reviewWrites = () => mockSessions[0].write.mock.calls.map(([value]) =>
  `${Object.keys(value.candidateEdits).join(",") || "none"}/${value.pendingSave ? "held" : "-"}`);

test("a review taken back to how it opened is written over the copy kept before; a held save let go alone is not", async () => {
  render(<ReviewForm />); await screen.findByText("ready"); await act(async () => {});
  fireEvent.click(screen.getByText("Split")); fireEvent.click(screen.getByText("Undo split"));
  expect(reviewWrites()).toEqual(["0.1/-", "none/-"]);
  // Only the held save differs from the last copy: as with an editor's form, that render is not written over it.
  fireEvent.click(screen.getByText("Hold save")); fireEvent.click(screen.getByText("Release save"));
  expect(reviewWrites()).toEqual(["0.1/-", "none/-", "none/held"]);
});

test("a split restored from the kept copy and then undone is written over it, so a reload has nothing to bring back", async () => {
  mockOpen = async () => ({ restored: true, value: { reviewNote: "", candidateEdits: { "0.1": { item_name: "Part 1" } }, candidateDisposition: {}, pendingSave: null } });
  render(<ReviewForm />); await screen.findByText("ready"); await act(async () => {});
  fireEvent.click(screen.getByText("Undo split"));
  expect(reviewWrites()).toEqual(["none/-"]);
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

// FF-39-R001: the same for every editor, or a finished action comes back on the next visit as one still to check.
test("an editor that does not say what an empty copy is keeps a settled action settled too", async () => {
  const write = await held({ optIn: false });
  await act(async () => { await controls.preserve(settled); });
  await again();
  expect(write.mock.calls).toEqual([[settled]]);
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

// The lead on #2074 (7789010108): a retained copy chosen, then Save pressed while that choice resolves, could send the
// old save and then swap the form to the chosen copy mid-save. While a choice resolves, the draft is not ready and keeps
// no save; it is ready again once the choice is made, or has failed.
test("while a retained copy is being chosen, the draft is not ready and keeps no save", async () => {
  render(<Form />); await screen.findByText("ready");
  expect(controls.ready).toBe(true);
  let resolve; mockSessions[0].resolveConflict = () => new Promise(done => { resolve = done; });
  let pending; await act(async () => { pending = controls.chooseConflict("copy"); });
  expect(controls.ready).toBe(false);
  mockSessions[0].write.mockClear();
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("blocked")).toBeInTheDocument();
  expect(mockSessions[0].write).not.toHaveBeenCalled();
  await act(async () => { resolve({ text: "chosen copy" }); await pending; });
  expect(screen.getByLabelText("Private input")).toHaveValue("chosen copy");
  expect(controls.ready).toBe(true);
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("durable")).toBeInTheDocument();
});

test("a status change while a copy is being chosen keeps the draft not ready", async () => {
  render(<Form />); await screen.findByText("ready");
  let resolve; mockSessions[0].resolveConflict = () => new Promise(done => { resolve = done; });
  let pending; await act(async () => { pending = controls.chooseConflict("copy"); });
  await act(async () => { mockSessions[0].options.onState({ status: "account" }); });
  expect(controls.ready).toBe(false);
  await act(async () => { resolve({ text: "chosen copy" }); await pending; });
  expect(controls.ready).toBe(true);
});

test("a choice that fails gives the draft back its readiness and says why", async () => {
  render(<Form />); await screen.findByText("ready");
  let reject; mockSessions[0].resolveConflict = () => new Promise((_done, fail) => { reject = fail; });
  let pending; await act(async () => { pending = controls.chooseConflict("copy"); });
  expect(controls.ready).toBe(false);
  await act(async () => { reject(new Error("The retained copy could not be selected.")); await pending; });
  expect(controls.ready).toBe(true);
  expect(controls.error).toBe("The retained copy could not be selected.");
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("durable")).toBeInTheDocument();
});

// The independent review of this change.
test("a second choice while one is being made is ignored, so it can't end the hold early", async () => {
  render(<Form />); await screen.findByText("ready");
  const resolves = [];
  mockSessions[0].resolveConflict = jest.fn(() => new Promise(done => { resolves.push(done); }));
  let first, second;
  await act(async () => { first = controls.chooseConflict("one"); second = controls.chooseConflict("two"); });
  expect(mockSessions[0].resolveConflict).toHaveBeenCalledTimes(1);   // a double click starts one choice
  expect(controls.ready).toBe(false);
  await act(async () => { resolves[0]({ text: "copy one" }); await first; await second; });
  expect(screen.getByLabelText("Private input")).toHaveValue("copy one");
  expect(controls.ready).toBe(true);
});

test("a choice whose copy can't be written leaves the draft not ready, as any error does", async () => {
  render(<Form />); await screen.findByText("ready");
  mockSessions[0].resolveConflict = async () => {
    mockSessions[0].options.onState({ status: "error", error: "Changes need attention" });
    throw new Error("The retained copy could not be selected.");
  };
  await act(async () => { await controls.chooseConflict("copy"); });
  expect(controls.status).toBe("error");
  expect(controls.ready).toBe(false);
});

test("a save being kept when a choice starts is refused, not sent from the old copy", async () => {
  render(<Form />); await screen.findByText("ready");
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "old copy" } });
  let finish;
  mockSessions[0].flush = jest.fn(() => new Promise(done => { finish = done; }));
  await act(async () => { fireEvent.click(screen.getByText("Submit")); });   // the save waits on the durable commit
  mockSessions[0].resolveConflict = () => new Promise(() => {});
  await act(async () => { controls.chooseConflict("copy"); });
  await act(async () => { finish(true); });
  expect(await screen.findByText("blocked")).toBeInTheDocument();
});

// The lead on #2083 (7796926245): a choice that starts during the account wait, or starts and finishes during the durable
// commit, must still refuse the save that was being kept.
test("a choice started while the account confirms a save refuses that save", async () => {
  render(<Form />); await screen.findByText("ready");
  const session = mockSessions[0];
  session.write = jest.fn(async (value) => { session.latest = value; });
  session.record = { acknowledged: true };
  let confirm;
  session.synchronize = jest.fn(() => new Promise(done => { confirm = done; }));
  let outcome;
  await act(async () => { outcome = controls.preserve({ text: "old copy" }, { accountAcknowledgement: true }).then(() => "kept", () => "refused"); });
  session.resolveConflict = () => new Promise(() => {});
  await act(async () => { controls.chooseConflict("copy"); });
  await act(async () => { confirm(); });
  expect(await outcome).toBe("refused");
});

test("a choice that starts and finishes while a save is being kept still refuses that save", async () => {
  render(<Form />); await screen.findByText("ready");
  const session = mockSessions[0];
  let commit;
  session.flush = jest.fn(() => new Promise(done => { commit = done; }));
  let outcome;
  await act(async () => { outcome = controls.preserve({ text: "old copy" }).then(() => "kept", () => "refused"); });
  session.resolveConflict = async () => ({ text: "chosen copy" });
  await act(async () => { await controls.chooseConflict("copy"); });   // made and done before the save is handed back
  await act(async () => { commit(true); });
  expect(await outcome).toBe("refused");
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

// The lead on #2083: a save that keep refuses because a copy was chosen meanwhile is an ordinary refusal, so it holds
// nothing back either (#2057's holding): the form is saved at its next render, as after any other failed save.
test("a save refused because a choice began meanwhile holds nothing back, even when the choice fails", async () => {
  render(<SendingForm />); await screen.findByText("ready"); await act(async () => {});
  const session = mockSessions[0]; const { write } = session; write.mockClear();
  let commit;
  session.flush = jest.fn(() => new Promise((done) => { commit = done; }));
  let outcome;
  act(() => { outcome = controls.preserve(SENDING, { holdsAction: true }).then(() => "kept", () => "refused"); });
  // A choice that is made lets the chosen copy's restore clear the hold; one that fails leaves that to the refused save.
  session.resolveConflict = async () => { throw new Error("The retained copy could not be selected."); };
  await act(async () => { await controls.chooseConflict("copy"); });   // begun and failed during the commit
  await act(async () => { commit(true); });
  expect(await outcome).toBe("refused");
  await type("Oats");
  expect(write.mock.calls.map(([value]) => [value.form.text, value.pendingCreate])).toContainEqual(["Oats", null]);
});

// The lead on #1700 (19 Dec 2026, 7862055514): a draft restored from the account and left unchanged has nothing to
// lose, so leaving is silent. The guard counts only input changed since the draft was restored; with unsaved changes
// it still asks. A form may tell the hook its own idea of dirty (useRegisteredEditor's "restored ||"), or leave the
// hook to compare the form with its empty start.
function LeaveForm({ ownDirty, leave }) {
  const [value, setValue] = useState({ text: "" });
  const [restored, setRestored] = useState(false);
  const restore = (saved) => { setRestored(true); setValue(saved); };
  const draft = useProtectedDraft({ adapter: "ai_intake", value, onRestore: restore,
    ...(ownDirty ? { dirty: restored || value.text !== "" } : {}) });
  return <><input aria-label="Private input" value={value.text} onChange={(e) => setValue({ text: e.target.value })} />
    <button onClick={() => draft.guardLeave(leave).catch(() => {})}>Leave</button></>;
}
const browserAsks = () => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};
const KEPT = "Kept from yesterday";
const restoredForm = async (ownDirty, leave) => {
  mockOpen = async () => ({ restored: true, value: { text: KEPT } });
  render(<InputRecoveryProvider><LeaveForm ownDirty={ownDirty} leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(KEPT);
  await act(async () => {});
};
const kinds = [["the form compared with its empty start", false], ["the form's own idea of dirty", true]];

test.each(kinds)("a draft restored and left unchanged lets the page go without asking (%s)", async (_k, ownDirty) => {
  const leave = jest.fn();
  await restoredForm(ownDirty, leave);
  expect(browserAsks()).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  await waitFor(() => expect(leave).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole("button", { name: "Save draft" })).toBeNull();
});

test.each(kinds)("after one field of a restored draft is changed, leaving asks (%s)", async (_kind, ownDirty) => {
  const leave = jest.fn();
  await restoredForm(ownDirty, leave);
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: `${KEPT}, and today` } });
  expect(browserAsks()).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  expect(await screen.findByRole("button", { name: "Save draft" })).toBeInTheDocument();
  expect(leave).not.toHaveBeenCalled();
});

test("words changed back to the restored ones let the page go again", async () => {
  const leave = jest.fn();
  await restoredForm(false, leave);
  const input = screen.getByLabelText("Private input");
  fireEvent.change(input, { target: { value: `${KEPT}!` } });
  fireEvent.change(input, { target: { value: KEPT } });
  expect(browserAsks()).toBe(false);
});

test("a restored draft holding an action whose outcome is not known still asks on leaving", async () => {
  const held = { request_id: "held-request", state: "unknown" };
  mockOpen = async () => ({ restored: true, value: { text: KEPT, pendingCreate: held } });
  const leave = jest.fn();
  render(<InputRecoveryProvider><LeaveForm ownDirty={false} leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(KEPT);
  await act(async () => {});
  expect(browserAsks()).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  expect(leave).not.toHaveBeenCalled();
});

// The review of the leave guard: what the restored copy is, and the cases still asked about.
function ShapedForm({ leave }) {
  const [value, setValue] = useState({ text: "", shaped: false });
  const shape = (saved) => setValue({ ...saved, shaped: true });
  const draft = useProtectedDraft({ adapter: "ai_intake", value, onRestore: shape });
  shapedControls = draft;
  return <><input aria-label="Private input" value={value.text}
    onChange={(e) => setValue({ ...value, text: e.target.value })} />
    <button onClick={() => draft.guardLeave(leave).catch(() => {})}>Leave</button></>;
}
let shapedControls;
const shapedForm = async (saved = { text: KEPT }) => {
  mockOpen = async () => ({ restored: true, value: saved });
  render(<InputRecoveryProvider><ShapedForm leave={jest.fn()} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(saved.text);
  await act(async () => {});
};

test("the restored copy is the form as it holds it: a form shaping what it restores leaves silently", async () => {
  await shapedForm();
  expect(browserAsks()).toBe(false);
});

function IgnoringForm() {
  const [value, setValue] = useState({ text: "" });
  useProtectedDraft({ adapter: "ai_intake", value, onRestore: () => {} });   // takes nothing from the copy
  return <input aria-label="Private input" value={value.text} onChange={(e) => setValue({ text: e.target.value })} />;
}

test("a restore that leaves the form as it was does not take the first edit as the restored copy", async () => {
  mockOpen = async () => ({ restored: true, value: { text: "From elsewhere" } });
  render(<InputRecoveryProvider><IgnoringForm /></InputRecoveryProvider>);
  await act(async () => {}); await act(async () => {});
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "Typed this visit" } });
  expect(browserAsks()).toBe(true);
});

test("words changed back whose save failed still ask: the kept copies hold the change", async () => {
  await shapedForm();
  const input = screen.getByLabelText("Private input");
  fireEvent.change(input, { target: { value: `${KEPT}!` } });
  await act(async () => {});
  mockSessions[mockSessions.length - 1].write.mockRejectedValueOnce(new Error("offline"));
  fireEvent.change(input, { target: { value: KEPT } });
  await act(async () => {});
  expect(browserAsks()).toBe(true);
});

test("a copy chosen among retained ones that differs from the restored one asks on leaving", async () => {
  await shapedForm();
  mockSessions[mockSessions.length - 1].resolveConflict = async () => ({ text: "This device's copy", shaped: true });
  await act(async () => { await shapedControls.chooseConflict("device-copy"); });
  await screen.findByDisplayValue("This device's copy");
  expect(browserAsks()).toBe(true);
});

test("a restored copy holding a submitted check still asks on leaving, with nothing typed", async () => {
  await shapedForm({ text: KEPT, submission: { id: "check-1", kind: "daily_check", path: "/checks", body: {} } });
  expect(browserAsks()).toBe(true);
});

// Once the journal marks the session conflicted (another tab's unfinished copy, or a newer revision found on
// mirroring), the hook writes nothing more, so the last copy written stays the restored one and only the form shows
// the change.
test("a restored draft whose session stopped writing still asks once a field is changed", async () => {
  const leave = jest.fn();
  await restoredForm(false, leave);
  const session = mockSessions[mockSessions.length - 1];
  session.conflicted = true;   // as the journal marks it on finding a newer revision
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: `${KEPT}, typed while nothing saves` } });
  await act(async () => {});
  expect(session.write).not.toHaveBeenCalled();   // the change is held only by the form
  expect(browserAsks()).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  expect(leave).not.toHaveBeenCalled();
});

// Delete draft in the leave dialog, for a draft holding a submission. A daily check awaiting its queue handoff keeps
// the queued command as `submission`, with no state (CareLedgerTab). The server refuses to discard a stored copy
// holding any submission (recovery_submission_unresolved), so the hook refuses first, in words that fit, and sends
// nothing. Submitting again stays open: for the daily check it re-sends the same command.
let handoffSubmit, handoffCanSubmit = true;
function HandoffForm({ leave }) {
  const [value, setValue] = useState({ text: "" });
  const draft = useProtectedDraft({ adapter: "care_daily_check", value, onRestore: setValue, onSubmit: handoffSubmit,
    canSubmit: handoffCanSubmit });
  return <><input aria-label="Private input" value={value.text}
    onChange={(e) => setValue({ ...value, text: e.target.value })} />
    <button onClick={() => draft.guardLeave(leave).catch(() => {})}>Leave</button></>;
}
const AWAITING_HANDOFF = { text: KEPT, submission: { id: "check-1", kind: "daily_check",
  path: "/horse-ledger/h1/daily-checks", body: { status: "ok", client_write_id: "check-1" } } };
const NOT_QUEUED = "This draft holds an action that is not yet queued to send. Submit it again (the same details are "
  + "used) or save the draft. It can't be deleted until then.";
const UNRESOLVED = "A submitted action has an unresolved outcome. Reconcile it before deleting this draft.";
const deleteDraftOf = async (saved, hasId, canSubmit = true) => {
  const leave = jest.fn();
  handoffCanSubmit = canSubmit;
  handoffSubmit = jest.fn(async () => true);
  mockOpen = async () => ({ restored: true, value: saved });
  render(<InputRecoveryProvider><HandoffForm leave={leave} /></InputRecoveryProvider>);
  await screen.findByDisplayValue(KEPT);
  await act(async () => {});
  const session = mockSessions[mockSessions.length - 1];
  if (hasId) session.id = "draft-1";   // the real session always has one once open; the hook also has a branch without
  session.discard = jest.fn(async () => {   // what the server answers: a 409 the API client passes through unread
    throw Object.assign(new Error("Request failed with status code 409"), { response: { status: 409 } });
  });
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  fireEvent.click(await screen.findByRole("button", { name: "Delete draft" }));
  await act(async () => {}); await act(async () => {});
  return { leave, session };
};
test.each([["with a draft id", true], ["before the draft has an id", false]])(
  "Delete draft for a daily check awaiting its queue handoff is refused in words, and nothing is deleted (%s)",
  async (_where, hasId) => {
    const { leave, session } = await deleteDraftOf(AWAITING_HANDOFF, hasId);
    expect(leave).not.toHaveBeenCalled();
    expect(session.discard).not.toHaveBeenCalled();
    expect(screen.getByRole("alertdialog")).toHaveTextContent(NOT_QUEUED);
    expect(screen.getByDisplayValue(KEPT)).toBeInTheDocument();
  });

test("after Delete draft is refused for a daily check awaiting its handoff, Submit changes still sends it",
  async () => {
  const { leave } = await deleteDraftOf(AWAITING_HANDOFF, true);
  fireEvent.click(screen.getByRole("button", { name: "Submit changes" }));
  await waitFor(() => expect(leave).toHaveBeenCalledTimes(1));
  expect(handoffSubmit).toHaveBeenCalledTimes(1);
});

test("Delete draft for a submission whose outcome is not known is refused with the words to check it", async () => {
  const { leave, session } = await deleteDraftOf({ text: KEPT, submission: { state: "unknown", request_id: "req-1" } },
    true);
  expect(leave).not.toHaveBeenCalled();
  expect(session.discard).not.toHaveBeenCalled();
  expect(screen.getByRole("alertdialog")).toHaveTextContent(UNRESOLVED);
});

// The held check (#1700): a daily check whose command this device already sent or dismissed can't be sent again, so
// its form says it can't submit. Delete draft is still refused, and its words don't send the person to Submit.
const NOT_SENDABLE = "This draft holds an action that can't be sent again from here. Stay to review it. It can't be "
  + "deleted until then.";
test("Delete draft for a held action the form can't submit is refused with words that don't offer Submit", async () => {
  const { leave, session } = await deleteDraftOf(AWAITING_HANDOFF, true, false);
  expect(leave).not.toHaveBeenCalled();
  expect(session.discard).not.toHaveBeenCalled();
  expect(screen.getByRole("alertdialog")).toHaveTextContent(NOT_SENDABLE);
  expect(screen.getByRole("button", { name: "Submit changes" })).toBeDisabled();
});
