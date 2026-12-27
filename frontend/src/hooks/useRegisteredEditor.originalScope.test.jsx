import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";

let mockActor = "actor-a", mockBarn = "barn-a";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { warning: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
// Transport generation fixture only; this is not authentication or permission.
jest.mock("./useOperationalRecovery", () => {
  const React = require("react");
  return {
    operationError: failure => failure?.response?.data?.detail?.message || failure.message || "Unavailable",
    useOperationalContext: onLock => {
      const [locked, setLocked] = React.useState(false);
      const initial = React.useRef(JSON.stringify([mockActor, mockBarn]));
      const callback = React.useRef(onLock); callback.current = onLock;
      const lock = React.useCallback(() => { setLocked(true); callback.current(); }, []);
      const key = JSON.stringify([mockActor, mockBarn]);
      React.useEffect(() => { if (key !== initial.current && !locked) lock(); }, [key, lock, locked]);
      return { user: { id: mockActor }, barnId: mockBarn, locked, lock,
        requestConfig: { _expectedUser: mockActor, _expectedBarn: mockBarn },
        capture: () => () => !locked && key === JSON.stringify([mockActor, mockBarn]),
      };
    },
  };
});

let recovery, options, done, validate;
const closedResult = { id: "effect-a", outcome: "committed" };
const domainReceipt = () => ({ state: "completed", result: { ...closedResult } });
const pending = (changes = {}) => ({ request_id: "original-operation", action: "accept", state: "unknown",
  original_scope: { actor_id: "actor-a", barn_id: "barn-a" }, ...changes });
const restored = attempt => ({ form: { reason: "reviewed input" }, baseVersion: "review-a", pendingCreate: attempt });

function Harness({ retain = true, validator, subject = "horse-a", settles = false, rejectedRead }) {
  const [form, setForm] = useState({ reason: "reviewed input" });
  const editor = useRegisteredEditor({ adapter: "synthetic_domain", subjectId: subject, recordId: "request-a",
    sourceVersion: "review:v1", baseVersion: "review-a", form, setForm, emptyForm: {},
    retainOriginalScope: retain, validateDomainResult: validator, onSuccess: done,
    ...(settles ? { settlesRejected: true, onRejected: rejectedRead } : {}) });
  return <><output data-testid="pending">{JSON.stringify(editor.pendingAttempt)}</output>
    <output data-testid="form">{JSON.stringify(form)}</output><p data-testid="error">{editor.error}</p>
    <p>{editor.locked ? "locked" : "open"}</p><p data-testid="held">{String(editor.pending && editor.disabled)}</p>
    <button onClick={() => editor.execute("accept", form)}>Submit</button>
    <button onClick={editor.check}>Check</button></>;
}

beforeEach(() => {
  mockActor = "actor-a"; mockBarn = "barn-a"; done = jest.fn();
  validate = jest.fn(result => Object.keys(result).sort().join(",") === "id,outcome"
    && result.id === "effect-a" && result.outcome === "committed");
  api.get.mockReset(); api.post.mockReset();
  recovery = { ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(value => { options = value; return recovery; });
});

test("opt-in preserves initiating selectors before POST and accepts the closed P0 envelope", async () => {
  api.post.mockResolvedValue({ data: domainReceipt() });
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  const attempt = recovery.preserve.mock.calls[0][0].pendingCreate;
  expect(attempt.original_scope).toEqual({ actor_id: "actor-a", barn_id: "barn-a" });
  expect(Object.keys(attempt).sort()).toEqual(["action", "original_scope", "request_id", "state"]);
  expect(recovery.preserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
  expect(api.post).toHaveBeenCalledWith("/editor-commands/synthetic_domain/accept", expect.objectContaining({
    request_id: attempt.request_id, original_scope: attempt.original_scope,
    base_version: "review-a", context: { subject_id: "horse-a", record_id: "request-a", source_version: "review:v1" },
  }), { _expectedUser: "actor-a", _expectedBarn: "barn-a" });
  expect(validate).toHaveBeenCalledWith(closedResult, expect.objectContaining({ request_id: attempt.request_id }));
  expect(validate.mock.invocationCallOrder[0]).toBeLessThan(recovery.complete.mock.invocationCallOrder[0]);
  expect(done).toHaveBeenCalledWith(closedResult, "accept");
});

test("reload with a different current reader keeps the original selectors for GET", async () => {
  const first = render(<Harness validator={validate} />);
  const saved = restored(pending()); first.unmount();
  mockActor = "reader-b"; mockBarn = "barn-b";
  render(<Harness validator={validate} />);
  act(() => options.onRestore(saved));
  saved.pendingCreate.original_scope.actor_id = "changed-after-restore";
  api.get.mockResolvedValue({ data: domainReceipt() }); fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledWith("/editor-commands/synthetic_domain/accept/original-operation", {
    _expectedUser: "reader-b", _expectedBarn: "barn-b",
    params: { original_actor_id: "actor-a", original_barn_id: "barn-a" },
  });
  expect(api.post).not.toHaveBeenCalled();
});

test("current read denial retains the original pending attempt and cannot authorize a write", async () => {
  mockActor = "reader-b"; mockBarn = "barn-b";
  render(<Harness validator={validate} />); act(() => options.onRestore(restored(pending())));
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: { message: "Current read denied" } } } });
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("Current read denied");
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(screen.getByTestId("pending")).toHaveTextContent("original-operation");
  expect(validate).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test.each([undefined, null, {}, "actor-a", { actor_id: "actor-a" },
  { actor_id: "actor-a", barn_id: "barn-a", extra: true },
  { actor_id: 1, barn_id: "barn-a" }, { actor_id: " ", barn_id: "barn-a" },
  { actor_id: "a".repeat(257), barn_id: "barn-a" }])("unusable restored selectors hold without repair: %p", async original_scope => {
  render(<Harness validator={validate} />);
  act(() => options.onRestore(restored(pending({ original_scope }))));
  fireEvent.click(screen.getByText("Submit")); fireEvent.click(screen.getByText("Check"));
  expect(screen.getByTestId("error")).toHaveTextContent("original context is unavailable");
  expect(api.post).not.toHaveBeenCalled(); expect(api.get).not.toHaveBeenCalled();
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("missing initiating actor or domain validator cannot start a new command", () => {
  const view = render(<Harness />); fireEvent.click(screen.getByText("Submit"));
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.preserve).not.toHaveBeenCalled();
  view.unmount(); mockActor = undefined;
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.preserve).not.toHaveBeenCalled();
});

test.each([false, 0, ""])("malformed falsy pending marker stays held: %p", marker => {
  render(<Harness validator={validate} />);
  act(() => options.onRestore(restored(marker)));
  expect(screen.getByTestId("held")).toHaveTextContent("true");
  expect(options.dirty).toBe(true);
  fireEvent.click(screen.getByText("Submit")); fireEvent.click(screen.getByText("Check"));
  expect(screen.getByTestId("error")).toHaveTextContent("original context is unavailable");
  expect(api.get).not.toHaveBeenCalled(); expect(api.post).not.toHaveBeenCalled();
  expect(recovery.preserve).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(done).not.toHaveBeenCalled();
});

test("lost response reconciles the same original operation without a second POST", async () => {
  api.post.mockRejectedValue(new Error("Lost response"));
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText("Lost response"); const original = api.post.mock.calls[0][1];
  api.get.mockResolvedValue({ data: domainReceipt() }); fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get).toHaveBeenCalledWith(`/editor-commands/synthetic_domain/accept/${original.request_id}`,
    expect.objectContaining({ params: { original_actor_id: "actor-a", original_barn_id: "barn-a" } }));
});

test.each(["pending", "unknown", "rejected", "conflict"])("%s keeps the attempt held without replay", async state => {
  render(<Harness validator={validate} />); act(() => options.onRestore(restored(pending())));
  api.get.mockResolvedValue({ data: { state } });
  fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/);
  fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(done).not.toHaveBeenCalled();
});

test("a command whose rejected receipt is certain releases the attempt and keeps the input", async () => {
  const reread = jest.fn();
  render(<Harness validator={validate} settles rejectedRead={reread} />);
  api.post.mockResolvedValue({ data: { state: "rejected" } });
  fireEvent.click(screen.getByText("Submit"));
  expect(await screen.findByText("Nothing was saved. What you entered is still here.")).toBeInTheDocument();
  expect(screen.getByTestId("pending").textContent).toBe("null");
  expect(screen.getByTestId("form")).toHaveTextContent("reviewed input");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null, form: { reason: "reviewed input" } }));
  expect(reread).toHaveBeenCalledTimes(1);
  expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled(); expect(validate).not.toHaveBeenCalled();
});

test.each([[{ state: "rejected", result: { id: "x" } }], [{ state: "rejected", reason: "x" }], [{ state: "unknown" }]])(
  "with that option any other answer still keeps the attempt held: %j", async receipt => {
    render(<Harness validator={validate} settles />); act(() => options.onRestore(restored(pending())));
    api.get.mockResolvedValue({ data: receipt });
    fireEvent.click(screen.getByText("Check")); await screen.findByText(/still awaiting a verified receipt/);
    expect(screen.getByTestId("pending")).toHaveTextContent("original-operation");
    expect(done).not.toHaveBeenCalled();
  });

test("a new restored attempt cannot consume an older in-flight POST result", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; }));
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  act(() => options.onRestore(restored(pending({ request_id: "replacement-operation" }))));
  await act(async () => resolve({ data: domainReceipt() }));
  expect(screen.getByTestId("pending")).toHaveTextContent("replacement-operation");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled(); expect(validate).not.toHaveBeenCalled();
});

test("a stale GET cannot complete a different restored attempt", async () => {
  let resolve; api.get.mockReturnValue(new Promise(r => { resolve = r; }));
  render(<Harness validator={validate} />); act(() => options.onRestore(restored(pending())));
  fireEvent.click(screen.getByText("Check")); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(1));
  act(() => options.onRestore(restored(pending({ request_id: "replacement-operation" }))));
  await act(async () => resolve({ data: domainReceipt() }));
  expect(screen.getByTestId("pending")).toHaveTextContent("replacement-operation");
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  expect(validate).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("late private preservation cannot replace another restored attempt or send", async () => {
  let resolve; recovery.preserve.mockReturnValue(new Promise(r => { resolve = r; }));
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  act(() => options.onRestore(restored(pending({ request_id: "replacement-operation" }))));
  await act(async () => resolve(true));
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByTestId("pending")).toHaveTextContent("replacement-operation");
});

test("context change invalidates an in-flight result without rebranding the saved selectors", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; }));
  const view = render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const saved = recovery.preserve.mock.calls[0][0]; mockBarn = "barn-b";
  view.rerender(<Harness validator={validate} />);
  await act(async () => resolve({ data: domainReceipt() }));
  expect(screen.getByText("locked")).toBeInTheDocument();
  expect(saved.pendingCreate.original_scope.barn_id).toBe("barn-a");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test.each([true, false])("protocol mode cannot change on a reused instance starting at %s", async retain => {
  const view = render(<Harness retain={retain} validator={validate} />);
  view.rerender(<Harness retain={!retain} validator={validate} />);
  await screen.findByText("locked"); fireEvent.click(screen.getByText("Submit"));
  expect(api.post).not.toHaveBeenCalled(); expect(api.get).not.toHaveBeenCalled();
});

test.each([false, Promise.resolve(true)])("validator must return synchronous true before completion: %p", async verdict => {
  validate.mockReturnValue(verdict); api.post.mockResolvedValue({ data: domainReceipt() });
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("domain result allowlist rejects extra fields before any visible success", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: { ...closedResult, private: "not permitted" } } });
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("a throwing domain validator leaves the attempt held without visible success", async () => {
  validate.mockImplementation(() => { throw new Error("Domain receipt rejected"); });
  api.post.mockResolvedValue({ data: domainReceipt() });
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText("Domain receipt rejected");
  expect(screen.getByTestId("held")).toHaveTextContent("true");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("domain mode does not accept fabricated identity echoes", async () => {
  api.post.mockResolvedValue({ data: { ...domainReceipt(), request_id: "fabricated", adapter: "synthetic_domain", action: "accept" } });
  render(<Harness validator={validate} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test("legacy mode retains three-field pending and original POST/GET and echo checks", async () => {
  api.post.mockRejectedValue(new Error("Lost legacy reply"));
  render(<Harness retain={false} />); fireEvent.click(screen.getByText("Submit"));
  await screen.findByText("Lost legacy reply");
  const attempt = recovery.preserve.mock.calls[0][0].pendingCreate;
  expect(Object.keys(attempt).sort()).toEqual(["action", "request_id", "state"]);
  expect(api.post.mock.calls[0][1]).not.toHaveProperty("original_scope");
  api.get.mockResolvedValue({ data: domainReceipt() }); fireEvent.click(screen.getByText("Check"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(done).not.toHaveBeenCalled();
  api.get.mockResolvedValue({ data: { ...domainReceipt(), request_id: attempt.request_id, adapter: "synthetic_domain", action: "accept" } });
  fireEvent.click(screen.getByText("Check")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenLastCalledWith(`/editor-commands/synthetic_domain/accept/${attempt.request_id}`,
    { _expectedUser: "actor-a", _expectedBarn: "barn-a" });
});
