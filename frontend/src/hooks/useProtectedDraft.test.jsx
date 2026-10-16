import React, { useState } from "react";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import useProtectedDraft from "./useProtectedDraft";
import { sealRecovery } from "../lib/recoveryLifecycle";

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
