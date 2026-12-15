import React, { StrictMode, useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import useRegisteredEditor from "./useRegisteredEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
import { sealRecovery } from "../lib/recoveryLifecycle";
let mockUser = { id: "manager", barn_id: "barn-a" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
let recovery, options, done;
const receipt = id => ({ state: "completed", request_id: id, adapter: "care_editor_profile", action: "save", result: { id: "owner-1" } });
function Harness({subject = "horse-a", record = "feeding"}) {
  const [form, setForm] = useState({ name: "unfinished" });
  const editor = useRegisteredEditor({ adapter: "care_editor_profile", subjectId: subject, recordId: record, form, setForm, emptyForm: {}, label: "Record", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p>{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p><p>{editor.locked ? "locked" : "open"}</p><button onClick={() => editor.execute("save", form)}>Submit</button><button onClick={editor.check}>Check</button></>;
}
beforeEach(() => {
  mockUser = { id: "manager", barn_id: "barn-a" }; done = jest.fn(); mockSetBase.mockReset(); mockRejected.mockReset(); api.get.mockReset(); api.post.mockReset();
  recovery = { preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), ready: true };
  useProtectedDraft.mockImplementation(value => { options = value; return recovery; });
});
test("StrictMode synchronous guard preserves input before one scoped command", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: receipt(body.request_id) })); render(<StrictMode><Harness /></StrictMode>);
  fireEvent.click(screen.getByText("Submit")); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.post).toHaveBeenCalledWith("/editor-commands/care_editor_profile/save", expect.objectContaining({ base_version: "new", data: { name: "unfinished" } }), { _expectedUser: "manager", _expectedBarn: "barn-a" });
  expect(recovery.preserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
});
test("lost response is reconciled by original scoped GET, never another POST", async () => {
  api.post.mockRejectedValue(new Error("Lost response")); api.get.mockImplementation(() => Promise.resolve({ data: receipt(api.post.mock.calls[0][1].request_id) })); render(<Harness />);
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("pending"); const id = api.post.mock.calls[0][1].request_id;
  fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get).toHaveBeenCalledWith(`/editor-commands/care_editor_profile/save/${id}`, { _expectedUser: "manager", _expectedBarn: "barn-a" });
});
test("restoring an uncertain command keeps input and never replays the action", async () => {
  render(<Harness />); act(() => options.onRestore({ form: { name: "retained invalid text" }, baseVersion: "new", pendingCreate: { request_id: "prior-command", action: "save", state: "unknown" } }));
  expect(screen.getByTestId("raw")).toHaveTextContent("retained invalid text"); expect(api.post).not.toHaveBeenCalled();
  api.get.mockResolvedValue({ data: { state: "pending" } }); fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/);
  expect(api.post).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test("only explicit guaranteed no-effect rejection clears pending input", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 422, data: { detail: { code: "editor_command_rejected", message: "Fix the input" } } } }).mockRejectedValue(new Error("Unknown write"));
  render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText("Fix the input"); expect(screen.getByText("clear")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("Unknown write"); expect(screen.getByText("pending")).toBeInTheDocument();
});
test("private preservation failure prevents official mutation", async () => {
  recovery.preserve.mockRejectedValue(new Error("Storage full")); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText("Storage full"); expect(api.post).not.toHaveBeenCalled();
});
test("late command cannot repaint after privacy lock", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  await act(async () => sealRecovery()); await act(async () => resolve({ data: { state: "completed", result: { id: "owner-1" } } }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(screen.getByTestId("raw")).not.toHaveTextContent("unfinished"); expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test("identity change prevents previous actor response from applying", async () => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); const view = render(<Harness />); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  mockUser = { id: "other", barn_id: "barn-b" }; view.rerender(<Harness />); await act(async () => resolve({ data: { state: "completed", result: { id: "owner-1" } } }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(done).not.toHaveBeenCalled();
});
test("malformed completed receipt cannot clear private input", async () => {
  api.post.mockResolvedValue({ data: { state: "completed", result: {} } }); render(<Harness />); fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/); expect(recovery.complete).not.toHaveBeenCalled();
});

test.each(["subject", "record"])("late action cannot repaint after %s change", async kind => {
  let resolve; api.post.mockReturnValue(new Promise(r => { resolve = r; })); const view = render(<Harness />); fireEvent.click(screen.getByText("Submit")); await waitFor(() => expect(api.post).toHaveBeenCalled());
  view.rerender(<Harness subject={kind === "subject" ? "horse-b" : "horse-a"} record={kind === "record" ? "turnout" : "feeding"} />);
  await act(async () => resolve({ data: receipt(api.post.mock.calls[0][1].request_id) }));
  expect(screen.getByText("locked")).toBeInTheDocument(); expect(screen.getByTestId("raw")).not.toHaveTextContent("unfinished"); expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});
test.each(["request_id", "adapter", "action"])("mismatched %s receipt cannot clear input", async field => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { ...receipt(body.request_id), [field]: "wrong" } })); render(<Harness />);
  fireEvent.click(screen.getByText("Submit")); await screen.findByText(/still awaiting a verified receipt/); expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test('a failed display refresh after acceptance cannot lead to a repeated exact command',async()=>{
  done.mockRejectedValue(new Error('display refresh failed'));
  api.post.mockImplementation((url,body)=>Promise.resolve({data:receipt(body.request_id)}));
  render(<Harness/>);fireEvent.click(screen.getByText('Submit'));
  await screen.findByText(/This action was recorded/);
  // Restore the identical raw input, mimicking an interrupted parent refresh.
  act(()=>options.onRestore({form:{name:'unfinished'},baseVersion:'new'}));
  fireEvent.click(screen.getByText('Submit'));await screen.findByText(/exact action was already recorded/);
  expect(api.post).toHaveBeenCalledTimes(1);
});

function PaymentHarness() {
  const [form, setForm] = useState({ evidence_reference: "check-already-recorded", amount_cents: "10000" });
  const [baseVersion, setBaseVersion] = useState("reviewed-before-race");
  const editor = useRegisteredEditor({ adapter: "financial_reconciliation", subjectId: "invoice-1", recordId: "invoice-1", form, setForm, baseVersion, setBaseVersion, emptyForm: {}, label: "Payment", onSuccess: done });
  return <><input aria-label="Payment evidence" value={form.evidence_reference || ""} onChange={event => setForm({ ...form, evidence_reference: event.target.value })} /><output>{form.amount_cents}</output><p>{editor.error}</p><p>{editor.pending ? "payment pending" : "payment clear"}</p><button onClick={() => editor.execute("adjust", form)}>Record payment</button><button onClick={editor.check}>Check payment</button></>;
}

test("duplicate payment rejection retains editable recovery input and corrected reference gets a fresh command", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "editor_command_rejected", message: "Payment evidence must identify one unique payment." } } } });
  api.post.mockImplementationOnce((url, body) => Promise.resolve({ data: { state: "completed", request_id: body.request_id, adapter: "financial_reconciliation", action: "adjust", result: { ok: true } } }));
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment"));
  await screen.findByText("Payment evidence must identify one unique payment.");
  expect(screen.getByText("payment clear")).toBeInTheDocument();
  expect(screen.getByLabelText("Payment evidence")).toHaveValue("check-already-recorded");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ form: { evidence_reference: "check-already-recorded", amount_cents: "10000" }, pendingCreate: null }));
  expect(recovery.complete).not.toHaveBeenCalled();
  const rejected = api.post.mock.calls[0][1].request_id;
  fireEvent.change(screen.getByLabelText("Payment evidence"), { target: { value: "different-check" } });
  fireEvent.click(screen.getByText("Record payment"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1].request_id).not.toBe(rejected);
  expect(api.post.mock.calls[1][1].data).toEqual({ evidence_reference: "different-check", amount_cents: "10000" });
  expect(api.get).not.toHaveBeenCalled();
});

test("duplicate rejection cannot clear an interrupted draft if preserving the cleared marker fails", async () => {
  recovery.preserve.mockResolvedValueOnce(true).mockRejectedValueOnce(new Error("Local storage interrupted"));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "editor_command_rejected", message: "Payment evidence must identify one unique payment." } } } });
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment"));
  await screen.findByText("Payment evidence must identify one unique payment.");
  expect(screen.getByText("payment pending")).toBeInTheDocument();
  expect(screen.getByLabelText("Payment evidence")).toHaveValue("check-already-recorded");
  api.get.mockRejectedValue({ response: { status: 404, data: { detail: { code: "editor_receipt_unknown", message: "Keep this input held." } } } });
  fireEvent.click(screen.getByText("Record payment")); await screen.findByText("Keep this input held.");
  expect(api.post).toHaveBeenCalledTimes(1); expect(recovery.complete).not.toHaveBeenCalled();
});

const rejectedPayment = id => ({ request_id: id, adapter: "financial_reconciliation", action: "adjust", state: "rejected", rejection_code: "invoice_claim_not_acquired", requires_source_review: true });

test("durable exact rejection retains input and requires source review before a fresh command", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: rejectedPayment(body.request_id) }));
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment"));
  await screen.findByText(/This payment was not recorded by this action/);
  expect(screen.getByText("payment clear")).toBeInTheDocument();
  expect(screen.getByLabelText("Payment evidence")).toHaveValue("check-already-recorded");
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null, baseVersion: "review-required-after-rejected-payment" }));
  fireEvent.click(screen.getByText("Record payment"));
  expect(api.post).toHaveBeenCalledTimes(1); expect(done).not.toHaveBeenCalled(); expect(recovery.complete).not.toHaveBeenCalled();
});

test("lost rejection reply is recovered by its exact receipt without repeating the write", async () => {
  api.post.mockRejectedValue(new Error("Lost reply"));
  api.get.mockImplementation(() => Promise.resolve({ data: rejectedPayment(api.post.mock.calls[0][1].request_id) }));
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment")); await screen.findByText("Lost reply");
  fireEvent.click(screen.getByText("Check payment")); await screen.findByText(/This payment was not recorded by this action/);
  expect(screen.getByText("payment clear")).toBeInTheDocument(); expect(api.post).toHaveBeenCalledTimes(1);
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();
});

test.each(["request_id", "adapter", "action", "rejection_code", "requires_source_review"])("wrong %s rejection proof cannot clear pending input", async field => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { ...rejectedPayment(body.request_id), [field]: "wrong" } }));
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment"));
  await screen.findByText(/still awaiting a verified receipt/); expect(screen.getByText("payment pending")).toBeInTheDocument();
  expect(recovery.preserve).toHaveBeenCalledTimes(1); expect(recovery.complete).not.toHaveBeenCalled();
});

test("local preservation failure keeps a rejected attempt held until its receipt can be preserved", async () => {
  recovery.preserve.mockResolvedValueOnce(true).mockRejectedValueOnce(new Error("Private save unavailable"));
  api.post.mockImplementation((url, body) => Promise.resolve({ data: rejectedPayment(body.request_id) }));
  api.get.mockImplementation(() => Promise.resolve({ data: rejectedPayment(api.post.mock.calls[0][1].request_id) }));
  render(<PaymentHarness />); fireEvent.click(screen.getByText("Record payment")); await screen.findByText("Private save unavailable");
  expect(screen.getByText("payment pending")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Check payment")); await screen.findByText(/This payment was not recorded by this action/);
  expect(screen.getByText("payment clear")).toBeInTheDocument(); expect(api.post).toHaveBeenCalledTimes(1);
});

function ModuleHarness({ adapter = "workspace_module" }) {
  const [form, setForm] = useState({ target_id: "b1", data: { status: "maintenance" } });
  const editor = useRegisteredEditor({ adapter, subjectId: "arena-schedule", form, setForm, emptyForm: {}, label: "Block", baseVersion: "v1", setBaseVersion: mockSetBase, onSuccess: done, onRejected: mockRejected });
  return <><p>{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p><button onClick={() => editor.execute("update", form)}>Submit</button></>;
}
const mockSetBase = jest.fn();
const mockRejected = jest.fn();
const notSaved = (body, adapter = "workspace_module") => ({ state: "rejected", request_id: body.request_id, adapter, action: "update",
  rejection_code: "module_action_not_applied", requires_source_review: true, message: "This overlaps another block in this arena." });
test("a workspace action the server proves saved nothing is released with its reason; the base stays as read and the page reloads", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: notSaved(body) }));
  render(<ModuleHarness />);
  fireEvent.click(screen.getByText("Submit"));
  await screen.findByText("This overlaps another block in this arena.");
  expect(screen.getByText("clear")).toBeInTheDocument();
  expect(mockSetBase).not.toHaveBeenCalled();  // a stale base is refused before any claim, never moved past unseen rows
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ baseVersion: "v1", pendingCreate: null }));
  expect(mockRejected).toHaveBeenCalledTimes(1);
  expect(done).not.toHaveBeenCalled();
});
test("the same receipt for another adapter is not trusted: the action stays held", async () => {
  api.post.mockImplementation((url, body) => Promise.resolve({ data: notSaved(body, "care_editor_profile") }));
  render(<ModuleHarness adapter="care_editor_profile" />);
  fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/still awaiting a verified receipt/);
  expect(screen.getByText("pending")).toBeInTheDocument();
});


// R1 (13 Nov 2026): a provider's client request refused by the shared mail limit before anything was written is
// released on the screen with the limit's words, not left "awaiting a verified receipt"; the typed address stays.
function ClientRequestHarness() {
  const [form, setForm] = useState({ email: "late@example.com", message: "" });
  const editor = useRegisteredEditor({ adapter: "provider_client_editor", subjectId: "provider-dashboard", form, setForm,
    emptyForm: { email: "", message: "" }, label: "Provider client request", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p>{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p>
    <button onClick={() => editor.execute("create", form)}>Submit</button></>;
}
test("a client request refused by the mail limit before any write is released with the limit's words", async () => {
  const words = "You've sent 20 invitation emails in the last 24 hours. You can send more later.";
  api.post.mockImplementation((url, body) => Promise.resolve({ data: { state: "rejected", request_id: body.request_id,
    adapter: "provider_client_editor", action: "create", rejection_code: "module_action_not_applied",
    requires_source_review: true, message: words } }));
  render(<ClientRequestHarness />);
  fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(words);
  expect(api.post).toHaveBeenCalledWith("/editor-commands/provider_client_editor/create", expect.any(Object), expect.any(Object));
  expect(screen.getByText("clear")).toBeInTheDocument();
  expect(screen.queryByText(/awaiting a verified receipt/)).not.toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("late@example.com");   // kept, to send later
  expect(recovery.preserve).toHaveBeenLastCalledWith(expect.objectContaining({ pendingCreate: null }));
  expect(done).not.toHaveBeenCalled();
});
test("a client request refused by the mail limit at its check is released, with the limit's words and the time", async () => {
  // The shape core/editor_commands sends for a refusal before the claim: the limit's words and its wait, nothing else.
  api.post.mockRejectedValue({ response: { status: 429, headers: { "retry-after": "3600" }, data: { detail: {
    code: "editor_command_rejected", retry_after_seconds: 3600,
    message: "You've sent 20 invitation emails in the last 24 hours. You can send more later." } } } });
  render(<ClientRequestHarness />);
  fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/^You've sent 20 invitation emails in the last 24 hours\. You can send more after .+\.$/);
  expect(screen.queryByText(/\[object Object\]/)).not.toBeInTheDocument();
  expect(screen.getByText("clear")).toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("late@example.com");
});

// The refusal in the shape core/audit.py sends it when the record of a request cannot be saved (code, message,
// action, action_id); the message is the server's own. The action name stands for a read's access row.
const auditRefusal = { response: { status: 503, data: { detail: {
  code: "audit_unavailable",
  message: "The audit store did not confirm this action's record, so it was not performed. Nothing was disclosed, charged or sent. Try again once audit is healthy.",
  action: "admin.read.access", action_id: "0123456789abcdef0123456789abcdef",
} } } };
function AdminHarness() {
  const [form, setForm] = useState({ note: "called the barn" });
  const editor = useRegisteredEditor({ adapter: "admin_support_editor", subjectId: "ticket-1", recordId: "note", form, setForm, emptyForm: {}, label: "Support note", onSuccess: done });
  return <><output data-testid="raw">{JSON.stringify(form)}</output><p data-testid="line">{editor.error}</p><p>{editor.pending ? "pending" : "clear"}</p><button onClick={() => editor.execute("note", form)}>Submit</button><button onClick={editor.check}>Check</button></>;
}

test("a receipt check refused by audit says the receipt was not returned, holds the change, and the next press reads again without a second submit", async () => {
  api.post.mockRejectedValue(new Error("Lost response")); render(<AdminHarness />);
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("pending");
  const id = api.post.mock.calls[0][1].request_id;
  api.get.mockRejectedValue(auditRefusal);
  fireEvent.click(screen.getByText("Check"));
  await screen.findByText("The receipt was not returned: the record of this check could not be saved. Your change stays held. Check again in a moment.");
  expect(screen.getByTestId("line")).not.toHaveTextContent(/not performed/);
  expect(screen.queryByText(/\[object Object\]/)).not.toBeInTheDocument();
  expect(screen.getByText("pending")).toBeInTheDocument();
  expect(screen.getByTestId("raw")).toHaveTextContent("called the barn");
  expect(recovery.complete).not.toHaveBeenCalled(); expect(done).not.toHaveBeenCalled();

  fireEvent.click(screen.getByText("Submit"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
  await screen.findByText(/The receipt was not returned/);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.get.mock.calls.map(call => call[0])).toEqual(Array(2).fill(`/editor-commands/admin_support_editor/note/${id}`));
  expect(screen.getByText("pending")).toBeInTheDocument();

  api.get.mockResolvedValue({ data: { state: "completed", request_id: id, adapter: "admin_support_editor", action: "note", result: { id: "ticket-1" } } });
  fireEvent.click(screen.getByText("Check")); await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.get).toHaveBeenCalledTimes(3);
  expect(screen.getByText("clear")).toBeInTheDocument();
});

test("the same refusal on the submit itself keeps the server's sentence: for an action it is the right one", async () => {
  api.post.mockRejectedValue(auditRefusal); render(<AdminHarness />);
  fireEvent.click(screen.getByText("Submit"));
  await screen.findByText(/so it was not performed\. Nothing was disclosed, charged or sent/);
  expect(screen.getByTestId("line")).not.toHaveTextContent(/receipt was not returned/);
  expect(api.get).not.toHaveBeenCalled();
});

test("any other refused receipt check keeps the line it had", async () => {
  api.post.mockRejectedValue(new Error("Lost response")); render(<AdminHarness />);
  fireEvent.click(screen.getByText("Submit")); await screen.findByText("pending");
  api.get.mockRejectedValue({ response: { status: 503, data: { detail: { code: "service_unavailable", message: "The receipt store is busy." } } } });
  fireEvent.click(screen.getByText("Check")); await screen.findByText("The receipt store is busy.");
  api.get.mockRejectedValue(new Error("Network Error"));
  fireEvent.click(screen.getByText("Check")); await screen.findByText("Network Error");
  expect(screen.getByText("pending")).toBeInTheDocument(); expect(api.post).toHaveBeenCalledTimes(1);
});
