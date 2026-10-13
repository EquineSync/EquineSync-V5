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
function Form() {
  const [value, setValue] = useState({ text: "" });
  const [outcome, setOutcome] = useState("");
  controls = useProtectedDraft({ adapter: "ai_intake", value, onRestore: setValue, onLock: () => setValue({ text: "" }) });
  return <><input aria-label="Private input" value={value.text} onChange={(e) => setValue({ text: e.target.value })} />
    <div>{controls.status}</div><div>{outcome}</div>
    <button onClick={async () => { try { await controls.preserve(value); setOutcome("durable"); } catch { setOutcome("blocked"); } }}>Submit</button></>;
}
beforeEach(() => { mockSessions.length = 0; mockOpen = async () => ({ restored: false }); });
test("preserve fails closed before the current key is authorized", async () => {
  mockOpen = () => new Promise(() => {});
  render(<Form />);
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "new input" } });
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("blocked")).toBeInTheDocument();
  expect(mockSessions[0].write).not.toHaveBeenCalled();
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
  fireEvent.change(screen.getByLabelText("Private input"), { target: { value: "new local text" } });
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
