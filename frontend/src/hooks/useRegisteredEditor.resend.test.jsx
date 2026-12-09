// #1888, Question 1 (approved 9 Dec 2026): an editor that opts in keeps its held attempt's exact input in the private
// draft, and once its receipt read finds the claim it sends the identical command once. The server never runs a
// claimed command again: it authorizes, repairs and records. Editors that do not opt in only read receipts.
import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
let mockUser = { id: "manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let recovery, options, done;
const ADAPTER = "care_editor_plan_change";
const DATA = { sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied in the big group", effective_date: null,
  notify_owner: true, owner_copy: "Care plan updated (turnout)", owner_reviewed_version: "v7", owner_audience_user_ids: ["own"] };
const CONTEXT = { subject_id: "horse-a", record_id: null, source_version: "everyday-editor:v1" };
const receipt = (id, state = "completed") => ({ state, request_id: id, adapter: ADAPTER, action: "save",
  ...(state === "completed" ? { result: { id: "cpc_1", owner_told: true } } : {}) });
function Harness({ resend = true }) {
  const [form, setForm] = useState({ reason: "Bullied in the big group" });
  const editor = useRegisteredEditor({ adapter: ADAPTER, subjectId: "horse-a", form, setForm, emptyForm: {}, label: "Care-plan change",
    onSuccess: done, ...(resend ? { resendOnRecovery: true } : {}) });
  return <><p>{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p>
    <button onClick={() => editor.execute("save", DATA)}>Submit</button><button onClick={editor.check}>Check</button></>;
}
const lastPending = () => recovery.preserve.mock.calls.at(-1)[0].pendingCreate;
beforeEach(() => {
  mockUser = { id: "manager", barn_id: "barn-a" }; done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(value => { options = value; return recovery; });
});

async function holdAnAttempt() {
  api.post.mockRejectedValueOnce(new Error("Lost response"));
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("pending");
  return api.post.mock.calls[0];
}

test.each([[true], [false]])("a held attempt keeps its exact input in the private draft only when the editor opts in (%s)", async resend => {
  render(<Harness resend={resend} />);
  await holdAnAttempt();
  const pending = lastPending();
  expect(pending.request_id).toBe(api.post.mock.calls[0][1].request_id);
  if (resend) expect(pending.data).toEqual(DATA);
  else expect(pending).not.toHaveProperty("data");
});

test.each(["completed", "pending"])("a receipt read that finds the claim (%s) is followed by the identical command, once", async state => {
  render(<Harness />);
  const [url, body, config] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: receipt(body.request_id, state) });
  api.post.mockResolvedValueOnce({ data: receipt(body.request_id) });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1]).toEqual([url, body, config]);
  expect(body).toEqual({ request_id: body.request_id, base_version: "new", context: CONTEXT, data: DATA });
  expect(api.get.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[1]);
  expect(recovery.complete).toHaveBeenCalledTimes(1);
  expect(screen.getByText("clear")).toBeInTheDocument();
});

test("a restored attempt sends again the input and base it was first sent with", async () => {
  render(<Harness />);
  act(() => options.onRestore({ form: { reason: "Bullied in the big group" }, baseVersion: "source-old",
    pendingCreate: { request_id: "prior-command-1", action: "save", state: "unknown", data: DATA } }));
  api.get.mockResolvedValue({ data: receipt("prior-command-1") });
  api.post.mockResolvedValue({ data: receipt("prior-command-1") });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(`/editor-commands/${ADAPTER}/save`,
    { request_id: "prior-command-1", base_version: "source-old", context: CONTEXT, data: DATA }, { _expectedUser: "manager", _expectedBarn: "barn-a" });
});

test("an attempt restored without its input (an older draft) completes from the receipt read alone", async () => {
  render(<Harness />);
  act(() => options.onRestore({ form: {}, baseVersion: "source-old", pendingCreate: { request_id: "prior-command-2", action: "save", state: "unknown" } }));
  api.get.mockResolvedValue({ data: receipt("prior-command-2") });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).not.toHaveBeenCalled();
});

test("an editor that does not opt in never sends the command again, even for an attempt carrying its input", async () => {
  render(<Harness resend={false} />);
  act(() => options.onRestore({ form: {}, baseVersion: "source-old", pendingCreate: { request_id: "prior-command-3", action: "save", state: "unknown", data: DATA } }));
  api.get.mockResolvedValue({ data: receipt("prior-command-3") });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).not.toHaveBeenCalled();
});

test("a receipt read that finds no claim sends nothing and keeps the attempt held", async () => {
  render(<Harness />);
  await holdAnAttempt();
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: { code: "editor_receipt_unknown", message: "The original action has no available receipt. Keep this input held." } } } });
  fireEvent.click(screen.getByText("Check"));
  await screen.findByText(/no available receipt/);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(screen.getByText("pending")).toBeInTheDocument();
  expect(done).not.toHaveBeenCalled();
});

test.each([["request_id", "another-command"], ["adapter", "care_editor_profile"], ["action", "delete"]])(
  "a receipt read naming another %s sends nothing", async (field, wrong) => {
    render(<Harness />);
    const [, body] = await holdAnAttempt();
    api.get.mockResolvedValue({ data: { ...receipt(body.request_id), [field]: wrong } });
    fireEvent.click(screen.getByText("Check"));
    await screen.findByText(/still awaiting a verified receipt/);
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(done).not.toHaveBeenCalled();
  });

test("a command sent again that fails keeps the attempt held, and a later check sends it once more", async () => {
  render(<Harness />);
  const [, body] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: receipt(body.request_id) });
  api.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: "owner_update_email_not_queued",
    message: "The owner update is saved, but its email could not be queued yet. Send the same save again." } } } });
  fireEvent.click(screen.getByText("Check"));
  await screen.findByText(/could not be queued yet/);
  expect(screen.getByText("pending")).toBeInTheDocument();
  expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
  api.post.mockResolvedValueOnce({ data: receipt(body.request_id) });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(3);
  expect(api.post.mock.calls[2][1]).toEqual(body);
});

// The independent review of 4f38e728.
const READ_ONLY = "This barn is read-only until the subscription payment is made. Viewing and exporting records still work.";
test.each([
  ["refused (a read-only barn)", { response: { status: 403, data: { detail: READ_ONLY } } }, "This barn is read-only until the subscription payment is made"],
  ["lost (no answer)", new Error("Network Error"), "Network Error"],
])("a recorded action whose second send is %s stays held and says it was recorded", async (_, failure, said) => {
  render(<Harness />);
  const [, body] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: receipt(body.request_id) });
  api.post.mockRejectedValueOnce(failure);
  fireEvent.click(screen.getByText("Check"));
  const message = await screen.findByText(/This action was recorded, but finishing it did not succeed/);
  expect(message).toHaveTextContent(said);
  expect(message).toHaveTextContent("Check it again later; do not submit it again.");
  expect(screen.getByText("pending")).toBeInTheDocument(); expect(done).not.toHaveBeenCalled();
  api.post.mockResolvedValueOnce({ data: receipt(body.request_id) });
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
});

test("a claim still pending whose second send is lost says only why, never that it was recorded", async () => {
  render(<Harness />);
  const [, body] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: receipt(body.request_id, "pending") });
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  fireEvent.click(screen.getByText("Check"));
  await screen.findByText("Network Error");
  expect(screen.queryByText(/was recorded/)).toBeNull();
  expect(screen.getByText("pending")).toBeInTheDocument();
});

test.each([["completed", 1], ["pending", 0]])("a second send refused as different input settles a %s claim only from its recorded receipt", async (state, settled) => {
  render(<Harness />);
  const [, body] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: receipt(body.request_id, state) });
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "editor_command_mismatch", message: "This request reference belongs to different input." } } } });
  fireEvent.click(screen.getByText("Check"));
  if (settled) await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  else await screen.findByText("This request reference belongs to different input.");
  expect(screen.getByText(settled ? "clear" : "pending")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(2);
});

test("a settled refusal read back for the claim is not sent again", async () => {
  render(<Harness />);
  const [, body] = await holdAnAttempt();
  api.get.mockResolvedValue({ data: { state: "rejected", request_id: body.request_id, adapter: ADAPTER, action: "save", rejection_code: "other" } });
  fireEvent.click(screen.getByText("Check"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an input that cannot be kept sends nothing and leaves the editor usable", async () => {
  function Bare() {
    const [form, setForm] = useState({});
    const editor = useRegisteredEditor({ adapter: ADAPTER, subjectId: "horse-a", form, setForm, emptyForm: {}, label: "Care-plan change",
      onSuccess: done, resendOnRecovery: true });
    return <><p>{editor.error}</p><button onClick={() => editor.execute("save", undefined)}>Submit nothing</button>
      <button onClick={() => editor.execute("save", DATA)}>Submit</button></>;
  }
  render(<Bare />);
  fireEvent.click(screen.getByText("Submit nothing"));
  await screen.findByText("This input could not be kept for recovery. Keep it open and try again.");
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.preserve).not.toHaveBeenCalled();
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id) }));
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
});

test("the first send carries the same copy of the input that the held attempt keeps", async () => {
  const input = JSON.parse(JSON.stringify(DATA));
  function Mutating() {
    const [form, setForm] = useState({});
    const editor = useRegisteredEditor({ adapter: ADAPTER, subjectId: "horse-a", form, setForm, emptyForm: {}, label: "Care-plan change",
      onSuccess: done, resendOnRecovery: true });
    return <button onClick={() => editor.execute("save", input)}>Submit</button>;
  }
  recovery.preserve.mockImplementation(async () => { input.reason = "changed while the draft was kept"; return true; });
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id) }));
  render(<Mutating />);
  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(recovery.preserve.mock.calls[0][0].pendingCreate.data).toEqual(DATA);
  expect(api.post.mock.calls[0][1].data).toEqual(DATA);
});
