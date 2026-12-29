// An action the server never received: once Check finds no receipt for it, the person can withdraw it and have the form
// back. The server closes the action's own claim, and the page lets go only after the private copy says so too.
import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import WithdrawAction from "../components/WithdrawAction";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));

let recovery, options, done, editorNow;
const ADAPTER = "care_editor_profile";
const SCOPE = { _expectedUser: "manager", _expectedBarn: "barn-a" };
const NOT_SENT = "This action was not sent. Your input is still here.";
const UNKNOWN = "The original action has no available receipt. Keep this input held.";   // the server's words
const OFFERED = "The original action has no available receipt.";                          // the page's, beside the button
const base = (id) => ({ request_id: id, adapter: ADAPTER, action: "save" });
const withdrawn = (id) => ({ ...base(id), state: "withdrawn", rejection_code: "withdrawn_before_claim", message: NOT_SENT });
const completed = (id) => ({ ...base(id), state: "completed", result: { id: "row-1" } });
const refusal = (status, detail) => ({ response: { status, data: { detail } } });
const unknown = (more = { can_withdraw: true }) => refusal(404, { code: "editor_receipt_unknown", message: UNKNOWN, ...more });

function Harness({ recordId = "feeding", resend = false }) {
  const [form, setForm] = useState({ name: "typed words" });
  const editor = useRegisteredEditor({ adapter: ADAPTER, subjectId: "horse-a", recordId, sourceVersion: "v:1",
    form, setForm, emptyForm: {}, label: "Record", onSuccess: done, resendOnRecovery: resend });
  editorNow = editor;
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p data-testid="line">{editor.error}</p>
    <p>{editor.pending ? "held" : "free"}</p><p>{editor.locked ? "locked" : "open"}</p>
    <button onClick={() => editor.execute("save", form)}>Submit</button><button onClick={editor.check}>Check</button>
    <WithdrawAction editor={editor} /></>;
}
const click = (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });
const button = () => screen.queryByRole("button", { name: "Withdraw This Action" });
const line = () => screen.getByTestId("line").textContent;
const posts = () => api.post.mock.calls.map(([url]) => url);
const sentId = () => api.post.mock.calls[0][1].request_id;

beforeEach(() => {
  mockUser = { id: "manager", barn_id: "barn-a" }; done = jest.fn();
  api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation((value) => { options = value; return recovery; });
});

// Sent, with no answer; then Check finds nothing.
async function lost(answer = unknown()) {
  api.post.mockRejectedValueOnce(new Error("No answer"));
  api.get.mockRejectedValue(answer);
  const view = render(<Harness />);
  await click("Submit");
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(button()).toBeNull();          // not before the server has been asked
  await click("Check");
  return view;
}

test("offered once Check finds no receipt, and not before", async () => {
  await lost();
  expect(line()).toBe(OFFERED);
  expect(button()).toBeEnabled();
  expect(screen.getByText("held")).toBeInTheDocument();
});

test.each([
  ["the server says this editor has none", unknown({ can_withdraw: false }), UNKNOWN],
  ["the server does not say", unknown({}), UNKNOWN],
  ["the check itself got no answer", new Error("Network Error"), "Network Error"],
  ["the check was refused", refusal(403, { code: "no_access", message: "No access.", can_withdraw: true }), "No access."],
])("not offered when %s", async (_name, answer, words) => {
  await lost(answer);
  expect(button()).toBeNull();
  expect(line()).toBe(words);
  expect(screen.getByText("held")).toBeInTheDocument();
});

test("not offered on a receipt that is still pending, and taken away when a later check finds one", async () => {
  await lost();
  expect(button()).toBeEnabled();
  api.get.mockResolvedValue({ data: { ...base(sentId()), state: "pending", message: "Not yet confirmed." } });
  await click("Check");
  expect(button()).toBeNull();
  expect(screen.getByText("held")).toBeInTheDocument();
});

test("not offered on an action brought back from the private copy until it has been checked", async () => {
  render(<Harness />);
  act(() => options.onRestore({ form: { name: "kept words" }, baseVersion: "new", pendingCreate: { request_id: "prior-command", action: "save", state: "unknown" } }));
  expect(button()).toBeNull();
  api.get.mockRejectedValue(unknown());
  await click("Check");
  expect(button()).toBeEnabled();
  api.post.mockResolvedValue({ data: withdrawn("prior-command") });
  await click("Withdraw This Action");
  expect(screen.getByText("free")).toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("kept words");
});

test("withdrawing names the action, its barn and its record, and gives the form back with its words", async () => {
  await lost();
  const id = sentId();
  api.post.mockResolvedValue({ data: withdrawn(id) });
  await click("Withdraw This Action");
  expect(api.post).toHaveBeenLastCalledWith(`/editor-commands/${ADAPTER}/save/withdraw`,
    { request_id: id, barn_id: "barn-a", context: { subject_id: "horse-a", record_id: "feeding", source_version: "v:1" } }, SCOPE);
  expect(line()).toBe(NOT_SENT);
  expect(screen.getByText("free")).toBeInTheDocument();
  expect(button()).toBeNull();
  expect(screen.getByTestId("raw")).toHaveTextContent("typed words");
  expect(done).not.toHaveBeenCalled();
  expect(recovery.complete).not.toHaveBeenCalled();
  // Sending it again is a new action, not the closed one.
  api.post.mockImplementation((_url, body) => Promise.resolve({ data: completed(body.request_id) }));
  await click("Submit");
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[2][1].request_id).not.toBe(id);
  expect(posts()).toEqual([`/editor-commands/${ADAPTER}/save`, `/editor-commands/${ADAPTER}/save/withdraw`, `/editor-commands/${ADAPTER}/save`]);
});

test("the form stays held until the private copy without the action is saved", async () => {
  await lost();
  let saved; recovery.preserve.mockImplementationOnce(() => new Promise((resolve) => { saved = resolve; }));
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Withdraw This Action");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ form: { name: "typed words" }, pendingCreate: null }));
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(line()).toBe("");
  await act(async () => saved(true));
  expect(screen.getByText("free")).toBeInTheDocument();
  expect(line()).toBe(NOT_SENT);
});

test("a copy that cannot be saved keeps the action held; the next check lets it go", async () => {
  await lost();
  recovery.preserve.mockRejectedValueOnce(new Error("Storage full"));
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Withdraw This Action");
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(line()).toBe("Storage full");
  expect(button()).toBeNull();          // it is closed now: Check says so
  api.get.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Check");
  expect(screen.getByText("free")).toBeInTheDocument();
  expect(line()).toBe(NOT_SENT);
  expect(screen.getByTestId("raw")).toHaveTextContent("typed words");
});

test("no answer to the withdraw keeps it held, and it can be asked again", async () => {
  await lost();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await click("Withdraw This Action");
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(line()).toBe("Network Error");
  expect(button()).toBeEnabled();
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Withdraw This Action");
  expect(screen.getByText("free")).toBeInTheDocument();
});

test("an action that arrived first stays held while its outcome is unknown", async () => {
  await lost();
  api.post.mockResolvedValue({ data: { ...base(sentId()), state: "pending", message: "Not yet confirmed." } });
  await click("Withdraw This Action");
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(line()).toMatch(/still awaiting a verified receipt/);
  expect(line()).not.toMatch(/not sent/);
  expect(button()).toBeNull();
  expect(recovery.preserve).toHaveBeenCalledTimes(1);   // only the copy made before it was sent
});

test("an action that arrived first and finished is shown as done", async () => {
  await lost();
  api.post.mockResolvedValue({ data: completed(sentId()) });
  await click("Withdraw This Action");
  await waitFor(() => expect(done).toHaveBeenCalledWith({ id: "row-1" }, "save"));
  expect(line()).not.toMatch(/not sent/);
  expect(recovery.complete).toHaveBeenCalledTimes(1);
});

test("refused from another barn, it stays held with the server's reason", async () => {
  await lost();
  const words = "This action was sent from another barn. Switch back to that barn, then check it again.";
  api.post.mockRejectedValue(refusal(409, { code: "editor_withdraw_other_barn", message: words }));
  await click("Withdraw This Action");
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(line()).toBe(words);
});

test.each([["request_id", "another-request"], ["adapter", "another_editor"], ["action", "another"], ["rejection_code", "something_else"]])(
  "a closed receipt with another %s lets nothing go", async (field, other) => {
    await lost();
    api.post.mockResolvedValue({ data: { ...withdrawn(sentId()), [field]: other } });
    await click("Withdraw This Action");
    expect(screen.getByText("held")).toBeInTheDocument();
    expect(line()).toMatch(/still awaiting a verified receipt/);
  });

test("pressed twice, it asks once", async () => {
  await lost();
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  const press = button();
  await act(async () => { fireEvent.click(press); fireEvent.click(press); });
  expect(posts().filter((url) => url.endsWith("/withdraw"))).toHaveLength(1);
});

test.each(["signing out", "another account", "another record", "the page closes"])("an answer that arrives after %s changes nothing", async (how) => {
  const view = await lost();
  let answer; api.post.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  await click("Withdraw This Action");
  if (how === "signing out") await act(async () => sealRecovery());
  else if (how === "another record") view.rerender(<Harness recordId="turnout" />);
  else if (how === "the page closes") view.unmount();
  else { mockUser = { id: "other", barn_id: "barn-b" }; view.rerender(<Harness />); }
  await act(async () => answer({ data: withdrawn(sentId()) }));
  expect(recovery.preserve).toHaveBeenCalledTimes(1);
  if (how === "the page closes") return;
  expect(screen.getByText("locked")).toBeInTheDocument();
  expect(line()).toBe("");
});

test("signing out while the copy is being saved leaves nothing on screen", async () => {
  await lost();
  let saved; recovery.preserve.mockImplementationOnce(() => new Promise((resolve) => { saved = resolve; }));
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Withdraw This Action");
  await act(async () => sealRecovery());
  await act(async () => saved(true));
  expect(screen.getByText("locked")).toBeInTheDocument();
  expect(line()).toBe("");
});

// A kept copy can be chosen while an answer is on its way. It brings its own words and its own action.
const choose = () => act(() => options.onRestore({ form: { name: "other words" }, baseVersion: "new", pendingCreate: { request_id: "other-command", action: "save", state: "unknown" } }));
const otherCopyIsHeld = (said = "") => {
  expect(screen.getByText("held")).toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("other words");
  expect(editorNow.pendingAttempt.request_id).toBe("other-command");
  expect(editorNow.busy).toBe(false);
  expect(line()).toBe(said);
  expect(button()).toBeNull();
  expect(done).not.toHaveBeenCalled();
  expect(recovery.complete).not.toHaveBeenCalled();
};

test.each([
  ["Check", "finds it finished", completed], ["Check", "finds nothing", null], ["Check", "finds it withdrawn", withdrawn],
  ["Withdraw This Action", "finds it finished", completed], ["Withdraw This Action", "gets no answer", null], ["Withdraw This Action", "withdraws it", withdrawn],
])("a kept copy chosen before %s %s keeps its own words and action", async (name, _what, receipt) => {
  await lost();
  let answer, fail;
  (name === "Check" ? api.get : api.post).mockReturnValue(new Promise((resolve, reject) => { answer = resolve; fail = reject; }));
  await click(name);
  choose();
  expect(button()).toBeNull();          // the offer was for the other action
  await act(async () => (receipt ? answer({ data: receipt(sentId()) }) : fail(unknown())));
  otherCopyIsHeld();
  expect(recovery.preserve).toHaveBeenCalledTimes(1);
});

test("a kept copy chosen while the withdrawn one is being saved keeps its own words and action", async () => {
  await lost();
  let saved; recovery.preserve.mockImplementationOnce(() => new Promise((resolve) => { saved = resolve; }));
  api.post.mockResolvedValue({ data: withdrawn(sentId()) });
  await click("Withdraw This Action");
  choose();
  await act(async () => saved(true));
  otherCopyIsHeld();
});

// An editor that sends its action again once the check finds it: the answer to that is as late as any other.
test.each([["finishes", true], ["is refused", false]])("a kept copy chosen before the action sent again %s keeps its own words and action", async (_what, ok) => {
  api.post.mockRejectedValueOnce(new Error("No answer"));
  render(<Harness resend />);
  await click("Submit");
  api.get.mockResolvedValue({ data: { ...base(sentId()), state: "pending" } });
  let answer, fail; api.post.mockReturnValue(new Promise((resolve, reject) => { answer = resolve; fail = reject; }));
  await click("Check");
  expect(api.post).toHaveBeenCalledTimes(2);
  choose();
  await act(async () => (ok ? answer({ data: completed(sentId()) }) : fail(refusal(503, { code: "later", message: "Try later." }))));
  otherCopyIsHeld();
});

// A refusal says its own action was never sent. It says nothing about the action a chosen copy brings.
const REFUSED = refusal(422, { code: "editor_command_rejected", message: "Fix the input" });
test("a kept copy chosen before its save is refused keeps its own words and action", async () => {
  let fail; api.post.mockReturnValue(new Promise((_resolve, reject) => { fail = reject; }));
  render(<Harness />);
  await click("Submit");
  choose();
  await act(async () => fail(REFUSED));
  otherCopyIsHeld("Fix the input");
  expect(recovery.preserve).toHaveBeenCalledTimes(1);   // only the copy made before it was sent
});

test("a kept copy chosen while a refused save is being let go keeps its own words and action", async () => {
  api.post.mockRejectedValue(REFUSED);
  render(<Harness />);
  let saved; recovery.preserve.mockResolvedValueOnce(true).mockImplementationOnce(() => new Promise((resolve) => { saved = resolve; }));
  await click("Submit");
  choose();
  await act(async () => saved(true));
  otherCopyIsHeld("Fix the input");
});

test("asked for with nothing held, it does nothing", async () => {
  render(<Harness />);
  await act(async () => { await editorNow.withdraw(); });
  expect(api.post).not.toHaveBeenCalled();
  expect(line()).toBe("");
});

test("asked for without an offer, it sends nothing", async () => {
  await lost(unknown({ can_withdraw: false }));
  await act(async () => { await editorNow.withdraw(); });
  expect(posts()).toEqual([`/editor-commands/${ADAPTER}/save`]);
});

test("the copy made before sending is the only one that says the page is about to hold an action", async () => {
  api.post.mockRejectedValue(refusal(422, { code: "editor_command_rejected", message: "Fix the input" }));
  render(<Harness />);
  await click("Submit");
  expect(recovery.preserve.mock.calls.map(([copy, how]) => [copy.pendingCreate?.request_id || null, how])).toEqual([
    [sentId(), { holdsAction: true }], [null, undefined]]);
});
