import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom";
import AiWorkflowPanel from "./AiWorkflowPanel";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockRecovery; let mockReady = true;
const mockPreserve = jest.fn(); const mockComplete = jest.fn();
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: (options) => { mockRecovery = options; return { ready: mockReady, status: "saved", preserve: mockPreserve, complete: mockComplete, guardLeave: (fn) => fn() }; } }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => <p>Private recovery available</p> }));
const deferred = () => { let resolve; let reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const unit = (id, state = "reviewed", lane = "inventory_supply") => ({ id, source_slot_id: "source1", job_id: "job1", output_version: "output1", version: `version-${id}`, lane, fields: { name: id, quantity: null, category: "feed", review_status: state }, state, receipt: null, capabilities: { can_review: true, can_confirm: state === "reviewed", can_cancel: true } });
const source = (extra = {}) => ({ id: "source1", client_id: "client1", label: "Feed room", source_type: "photo_inventory", version: "source-v1", state: "empty", attempt_count: 0, cleanup: { status: "not_applicable" }, capabilities: { can_generate: true, can_cancel: true }, ...extra });
const workflow = (extra = {}) => ({ id: "w1", title: "Barn transition", revision: 1, state: "needs_review", sources: [source()], units: [unit("A"), unit("B")], commands: [], capabilities: { can_review: true, can_confirm: true }, limits: {}, ...extra });
const result = (body, w, state = "completed") => ({ data: { workflow: w, command: { request_id: body.request_id, action: body.action || "create", state, outcomes: [] } } });
let current;
async function open() { render(<AiWorkflowPanel />); fireEvent.click(screen.getByText("Open Private Workflows")); fireEvent.click(await screen.findByRole("button", { name: /Open Barn transition/ })); await screen.findByRole("heading", { name: "Barn transition" }); }
function select(name) { fireEvent.click(screen.getByLabelText(`Select ${name} for official save`)); }
function confirm() { fireEvent.click(screen.getByText("Review Selected Items")); fireEvent.click(screen.getByLabelText(/I reviewed these exact items/)); fireEvent.click(screen.getByText("Confirm Selected Official Saves")); }
beforeEach(() => { jest.clearAllMocks(); mockReady = true; current = workflow(); mockPreserve.mockResolvedValue(true); mockComplete.mockResolvedValue(true); api.get.mockImplementation(async (path) => path === "/ai/workflows" ? { data: { workflows: [current] } } : { data: { workflow: current } }); api.post.mockImplementation(async (_path, body) => result(body, { ...current, revision: current.revision + 1 })); });

test("a workflow in the list is a button that names its title and its state", async () => {
  api.get.mockResolvedValue({ data: { workflows: [current, workflow({ id: "w2", title: "", state: "private" }), workflow({ id: "w3", title: "Spring move", state: "waiting_on_staff" })] } });
  render(<AiWorkflowPanel />); fireEvent.click(screen.getByText("Open Private Workflows"));
  expect(await screen.findByRole("button", { name: "Open Barn transition — Needs Review" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open Private Workflow — Private" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Open Spring move — Waiting on Staff" })).toBeInTheDocument();
});

test("opening is read-only and recovery identity stays stable across revisions", async () => {
  await open(); expect(api.post).not.toHaveBeenCalled(); expect(mockRecovery).toMatchObject({ adapter: "ai_workflow", recordId: "w1", sourceVersion: "ai-workflow-v1" });
  current = workflow({ revision: 5 }); fireEvent.click(screen.getByText("Refresh Workflow")); await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3)); expect(mockRecovery.sourceVersion).toBe("ai-workflow-v1");
});
test("private unit review preserves unknown quantity and exact version without official save", async () => {
  current = workflow({ units: [unit("A", "needs_review")] }); await open(); fireEvent.click(screen.getByText("Save Private Review for A")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0]).toEqual(["/ai/workflows/w1/commands", expect.objectContaining({ action: "review_units", payload: { items: [expect.objectContaining({ unit_id: "A", expected_unit_version: "version-A", fields: expect.objectContaining({ quantity: null, review_status: "reviewed" }) })] } })]); expect(mockPreserve.mock.invocationCallOrder[0]).toBeLessThan(api.post.mock.invocationCallOrder[0]);
});
test("confirmation starts unchecked and submits only selected permitted items at exact versions", async () => {
  current = workflow({ units: [unit("A"), unit("B"), unit("C", "reviewed", "invoice")] }); await open(); expect(screen.getByLabelText("Select C for official save")).toBeDisabled(); select("A"); fireEvent.click(screen.getByText("Review Selected Items")); expect(screen.getByText("Confirm Selected Official Saves")).toBeDisabled(); fireEvent.click(screen.getByLabelText(/I reviewed these exact items/)); fireEvent.click(screen.getByText("Confirm Selected Official Saves")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); expect(api.post.mock.calls[0][1].payload.items).toEqual([{ unit_id: "A", expected_unit_version: "version-A", expected_output_version: "output1" }]);
});
test("editing removes selection and acknowledgment while invalid raw input remains recoverable", async () => {
  await open(); select("A"); fireEvent.click(screen.getByText("Review Selected Items")); fireEvent.click(screen.getByLabelText(/I reviewed these exact items/)); fireEvent.change(within(screen.getByRole("region", { name: "Item A" })).getByLabelText("Current quantity (blank means unknown)"), { target: { value: "-bad" } }); expect(screen.queryByRole("region", { name: "Confirm selected items" })).not.toBeInTheDocument(); expect(screen.getByLabelText("Select A for official save")).not.toBeChecked(); fireEvent.click(screen.getByText("Save Private Review for A")); expect(api.post).not.toHaveBeenCalled(); expect(mockRecovery.value.edits.A.fields.quantity).toBe("-bad"); expect(screen.getByRole("status")).toHaveTextContent("valid nonnegative quantity");
});
test("private recovery failure prevents submission", async () => {
  await open(); mockPreserve.mockRejectedValueOnce(new Error("storage unavailable")); select("A"); confirm(); await screen.findByText(/Nothing was submitted/); expect(api.post).not.toHaveBeenCalled();
});
test("stale whole selection rejection never auto-saves an unchanged subset", async () => {
  await open(); select("A"); select("B"); api.post.mockImplementation(async (_path, body) => result(body, workflow({ revision: 2, units: [unit("A"), { ...unit("B"), version: "B-new" }] }), "rejected")); confirm(); await screen.findByText(/This request was rejected/); expect(api.post).toHaveBeenCalledTimes(1); expect(screen.queryByText("Confirm Selected Official Saves")).not.toBeInTheDocument(); expect(screen.getByLabelText("Select A for official save")).not.toBeChecked(); expect(screen.getByLabelText("Select B for official save")).not.toBeChecked();
});
test("partial result shows completed receipt and failed remainder without automatic retry", async () => {
  await open(); select("A"); select("B"); api.post.mockImplementation(async (_path, body) => result(body, workflow({ revision: 2, state: "partial", units: [{ ...unit("A", "completed"), capabilities: {}, receipt: { saved_record: { id: "record-A" } } }, { ...unit("B", "conflict"), capabilities: { can_review: true, can_confirm: false, can_cancel: true } }] }), "partial")); confirm(); await screen.findByText(/Part of this request completed/); expect(screen.getByText(/1 saved; 0 duplicates skipped/)).toBeInTheDocument(); expect(screen.getByRole("link", { name: "View Recorded A" })).toHaveAttribute("href", "#ai-official-record-record-A"); expect(screen.getByLabelText("Select A for official save")).toBeDisabled(); expect(api.post).toHaveBeenCalledTimes(1);
});
test("lost response, restore and receipt404 keep the exact body with GET-only recovery", async () => {
  await open(); api.post.mockRejectedValueOnce(new Error("lost response")); select("A"); confirm(); await screen.findByText(/outcome could not be confirmed/); const saved = JSON.parse(JSON.stringify(mockRecovery.value)); const original = api.post.mock.calls[0][1]; expect(saved.attempts.confirm.body).toEqual(original); act(() => mockRecovery.onRestore(saved)); api.get.mockRejectedValueOnce({ response: { status: 404 } }); fireEvent.click(screen.getByText("Check Confirm Receipt")); await screen.findByText(/original receipt is unavailable/); expect(api.post).toHaveBeenCalledTimes(1); expect(mockRecovery.value.attempts.confirm.body).toEqual(original); expect(screen.queryByText("Confirm Selected Official Saves")).not.toBeInTheDocument();
});
test("recorded partial result resolves through GET without repeating POST", async () => {
  await open(); api.post.mockRejectedValueOnce(new Error("lost")); select("A"); confirm(); await screen.findByText(/outcome could not be confirmed/); const body = api.post.mock.calls[0][1]; api.get.mockResolvedValueOnce(result(body, workflow({ revision: 2 }), "partial")); fireEvent.click(screen.getByText("Check Confirm Receipt")); await screen.findByText(/Part of this request completed/); expect(mockRecovery.value.attempts).toEqual({}); expect(api.post).toHaveBeenCalledTimes(1);
});
test("cancel and in-flight generate keep separate identities; late old result cannot revive source", async () => {
  current = workflow({ units: [] }); await open(); const gen = deferred(); const cancel = deferred(); api.post.mockImplementation((_path, body) => body.action === "generate" ? gen.promise : cancel.promise); fireEvent.change(screen.getByLabelText("Source text for Feed room"), { target: { value: "Two feed bins" } }); fireEvent.click(screen.getByText("Request Extraction")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); const gb = api.post.mock.calls[0][1]; current = workflow({ revision: 2, units: [], sources: [source({ state: "running", version: "source-v2", generation_request_id: gb.request_id, capabilities: { can_generate: false, can_cancel: true } })] }); fireEvent.click(screen.getByText("Refresh Workflow")); await screen.findByText(/photo inventory · running/i); fireEvent.click(screen.getByText("Cancel Remaining Work for Feed room")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2)); const cb = api.post.mock.calls[1][1]; expect(Object.keys(mockRecovery.value.attempts).sort()).toEqual(["cancel_source:source1", "generate:source1"]); expect(cb.payload.sources[0]).toEqual({ source_slot_id: "source1", expected_source_version: "source-v2", generation_request_id: gb.request_id }); await act(async () => cancel.resolve(result(cb, workflow({ revision: 4, units: [], sources: [source({ state: "cancelled", capabilities: {}, cleanup: { status: "held" } })] })))); expect(mockRecovery.value.attempts["generate:source1"].body).toEqual(gb); await act(async () => gen.resolve(result(gb, workflow({ revision: 3, sources: [source({ state: "ready" })] })))); expect(screen.getByText(/photo inventory · cancelled/i)).toBeInTheDocument(); expect(screen.queryByRole("region", { name: "Item A" })).not.toBeInTheDocument(); expect(api.post).toHaveBeenCalledTimes(2);
});
test("restored simultaneous commands stay GET-only and preserve missing receipts", async () => {
  await open(); const a = { request_id: "known_generate", action: "generate", workflow_id: "w1", body: { request_id: "known_generate", action: "generate", payload: { source_slot_id: "source1", expected_source_version: "v1", source_text: "source" } } }; const b = { request_id: "known_cancel", action: "cancel", workflow_id: "w1", body: { request_id: "known_cancel", action: "cancel", payload: { sources: [], units: [{ unit_id: "A", expected_unit_version: "vA" }] } } }; act(() => mockRecovery.onRestore({ ...mockRecovery.value, attempts: { generate: a, cancel: b } })); expect(api.post).not.toHaveBeenCalled(); api.get.mockRejectedValue({ response: { status: 404 } }); fireEvent.click(screen.getByText("Check Generate Receipt")); fireEvent.click(screen.getByText("Check Cancel Receipt")); await screen.findByText(/original receipt is unavailable/); expect(mockRecovery.value.attempts).toEqual({ generate: a, cancel: b }); expect(api.post).not.toHaveBeenCalled();
});
test("privacy lock clears input and ignores late response", async () => {
  await open(); const pending = deferred(); api.post.mockReturnValue(pending.promise); fireEvent.change(screen.getByLabelText("Source text for Feed room"), { target: { value: "private feed note" } }); fireEvent.click(screen.getByText("Request Extraction")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); const body = api.post.mock.calls[0][1]; act(() => mockRecovery.onLock()); await act(async () => pending.resolve(result(body, workflow({ title: "late private result" })))); expect(screen.getByText(/private workflow is locked/)).toBeInTheDocument(); expect(screen.queryByText("private feed note")).not.toBeInTheDocument(); expect(screen.queryByText("late private result")).not.toBeInTheDocument(); expect(mockRecovery.value.attempts).toEqual({});
});
test("failed sources remain visible and cleanup scheduling is not inferred", async () => {
  current = workflow({ sources: [source({ state: "upload_failed", cleanup: { status: "requested" } }), source({ id: "source2", client_id: "client2", label: "Barn PDF", state: "cancelled", cleanup: { status: "scheduled" }, capabilities: {} })] }); await open(); expect(within(screen.getByRole("region", { name: "Source Feed room" })).getByText(/Scheduling and deletion are not yet confirmed/)).toBeInTheDocument(); expect(within(screen.getByRole("region", { name: "Source Barn PDF" })).getByText(/cleanup is scheduled/)).toBeInTheDocument(); expect(api.post).not.toHaveBeenCalled();
});
test("new multi-source workflow retains create identity without requesting generation", async () => {
  render(<AiWorkflowPanel />); fireEvent.click(screen.getByText("Open Private Workflows")); fireEvent.click(await screen.findByText("New Workflow")); fireEvent.change(screen.getByLabelText("Workflow name"), { target: { value: "New onboarding" } }); fireEvent.change(screen.getAllByLabelText("Source label")[0], { target: { value: "Photo" } }); fireEvent.click(screen.getByText("Add Source")); fireEvent.change(screen.getAllByLabelText("Source label")[1], { target: { value: "Invoice" } }); api.post.mockRejectedValueOnce(new Error("lost create")); fireEvent.click(screen.getByText("Create Private Workflow")); await screen.findByText(/outcome could not be confirmed/); expect(api.post.mock.calls[0][0]).toBe("/ai/workflows"); expect(api.post.mock.calls[0][1].sources).toHaveLength(2); expect(mockRecovery.value.attempts.create.body).toEqual(api.post.mock.calls[0][1]); expect(api.post).toHaveBeenCalledTimes(1);
});

test("a failed attachment never starts extraction; recording its failure is an explicit private command", async () => {
  current = workflow({ units: [] }); await open();
  api.post.mockRejectedValueOnce(new Error("upload intent unavailable"));
  fireEvent.change(screen.getByLabelText("File for Feed room"), { target: { files: [new File(["synthetic"], "synthetic.txt", { type: "text/plain" })] } });
  fireEvent.click(screen.getByText("Request Extraction")); await screen.findByText(/source upload did not finish/);
  expect(api.post).toHaveBeenCalledTimes(1); expect(api.post.mock.calls[0][0]).toBe("/ai/draft-jobs/upload-intents");
  expect(mockRecovery.value.sources[0].attachment.status).toBe("upload_failed");
  fireEvent.click(screen.getByText("Record Failed Upload")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({ action: "source_failed", payload: { source_slot_id: "source1", expected_source_version: "source-v1", reason: "upload_failed" } });
});
test("restored confirmed source uses exact source ID; incomplete upload requires reattachment", async () => {
  current = workflow({ units: [] }); await open();
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, sources: [{ client_id: "client1", label: "Feed room", source_type: "photo_inventory", attachment: { name: "feed.png", source_id: "source-upload", status: "uploading" } }] }));
  fireEvent.click(screen.getByText("Request Extraction")); expect(api.post).not.toHaveBeenCalled(); expect(screen.getByRole("status")).toHaveTextContent("Reattach");
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, sources: [{ client_id: "client1", label: "Feed room", source_type: "photo_inventory", attachment: { name: "feed.png", source_id: "source-upload", status: "confirmed" } }] }));
  fireEvent.click(screen.getByText("Request Extraction")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload).toEqual({ source_slot_id: "source1", expected_source_version: "source-v1", source_id: "source-upload" });
});
test("stale private edits remain until explicit comparison and replacement", async () => {
  await open(); fireEvent.change(within(screen.getByRole("region", { name: "Item A" })).getByLabelText("Name"), { target: { value: "Private correction" } });
  current = workflow({ revision: 2, units: [{ ...unit("A"), version: "new-version", fields: { ...unit("A").fields, category: "current category" } }] });
  fireEvent.click(screen.getByText("Refresh Workflow")); await screen.findByText(/This item changed after your edits/);
  expect(screen.getByLabelText("Name")).toHaveValue("Private correction"); expect(screen.getByText("Save Private Review for A")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Replace Private Edits With Current Version")); expect(screen.getByLabelText("Name")).toHaveValue("A"); expect(screen.getByLabelText("Category")).toHaveValue("current category"); expect(api.post).not.toHaveBeenCalled();
});
test("permissions come from current projection and do not grant owner official-save controls", async () => {
  current = workflow({ capabilities: { can_review: false, can_confirm: false }, units: [{ ...unit("A"), capabilities: { can_review: false, can_confirm: false, can_cancel: true } }] }); await open();
  expect(screen.getByText("Save Private Review for A")).toBeDisabled(); expect(screen.getByLabelText("Select A for official save")).toBeDisabled(); expect(screen.getByText("Review Selected Items")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
});

test("pending generation blocks its own source items but leaves an unrelated reviewed item selectable", async () => {
  current = workflow({ units: [unit("A"), { ...unit("B"), source_slot_id: "source2" }] }); await open();
  const entry = { request_id: "known_generation", action: "generate", workflow_id: "w1", body: { request_id: "known_generation", action: "generate", payload: { source_slot_id: "source1", expected_source_version: "source-v1", source_text: "text" } } };
  act(() => mockRecovery.onRestore({ ...mockRecovery.value, attempts: { "generate:source1": entry } }));
  expect(screen.getByLabelText("Select A for official save")).toBeDisabled(); expect(screen.getByLabelText("Select B for official save")).toBeEnabled();
  select("B"); confirm(); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.items.map((item) => item.unit_id)).toEqual(["B"]); expect(mockRecovery.value.attempts["generate:source1"]).toEqual(entry);
});
test("oversized restored text is retained but cannot submit a schema-invalid extraction", async () => {
  await open(); const raw = "x".repeat(16001); act(() => mockRecovery.onRestore({ ...mockRecovery.value, sources: [{ client_id: "client1", label: "Feed room", source_type: "photo_inventory", source_text: raw }] }));
  fireEvent.click(screen.getByText("Request Extraction")); expect(api.post).not.toHaveBeenCalled(); expect(screen.getByLabelText("Source text for Feed room")).toHaveValue(raw); expect(screen.getByRole("status")).toHaveTextContent("16,000");
});
test("upload persistence serializes with concurrent cancel so no retained command is overwritten", async () => {
  current = workflow({ units: [] }); await open(); const attachmentWrite = deferred(); const commandReplies = deferred(); let writes = 0;
  mockPreserve.mockImplementation(async () => { writes += 1; if (writes === 2) await attachmentWrite.promise; return true; });
  api.post.mockImplementation(async (path) => {
    if (path.endsWith("upload-intents")) return { data: { source: { id: "uploaded1" }, upload: { url: "https://private-upload.invalid/only-mock", headers: {} } } };
    if (path.endsWith("/confirm")) return { data: {} };
    return commandReplies.promise;
  });
  const previousFetch = global.fetch; global.fetch = jest.fn().mockResolvedValue({ ok: true });
  const previousCrypto = global.crypto; Object.defineProperty(global, "crypto", { configurable: true, value: { subtle: { digest: jest.fn().mockResolvedValue(new Uint8Array(32).buffer) } } });
  const file = new File(["synthetic"], "source.txt", { type: "text/plain" }); file.arrayBuffer = jest.fn().mockResolvedValue(new Uint8Array([1, 2]).buffer);
  try {
    fireEvent.change(screen.getByLabelText("File for Feed room"), { target: { files: [file] } }); fireEvent.click(screen.getByText("Request Extraction"));
    await waitFor(() => expect(writes).toBe(2)); fireEvent.click(screen.getByText("Cancel Remaining Work for Feed room"));
    expect(api.post.mock.calls.filter(([, body]) => body?.action === "cancel")).toHaveLength(0);
    await act(async () => attachmentWrite.resolve());
    await waitFor(() => expect(api.post.mock.calls.filter(([, body]) => body?.action === "generate")).toHaveLength(1));
    expect(Object.keys(mockRecovery.value.attempts).sort()).toEqual(["cancel_source:source1", "generate:source1"]);
    const durable = mockPreserve.mock.calls.at(-1)[0]; expect(Object.keys(durable.attempts).sort()).toEqual(["cancel_source:source1", "generate:source1"]);
    expect(durable.sources[0].attachment.status).toBe("confirmed"); expect(JSON.stringify(durable)).not.toContain("private-upload.invalid");
  } finally { global.fetch = previousFetch; Object.defineProperty(global, "crypto", { configurable: true, value: previousCrypto }); }
});


test("blank quantity remains unknown and an existing string note remains visible", async () => {
  current = workflow({ units: [{ ...unit("A"), fields: { ...unit("A").fields, notes: "Existing source note" } }] }); await open();
  expect(screen.getByLabelText("Review notes")).toHaveValue("Existing source note");
  fireEvent.change(screen.getByLabelText("Current quantity (blank means unknown)"), { target: { value: "   " } });
  fireEvent.click(screen.getByText("Save Private Review for A")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.items[0].fields.quantity).toBeNull();
});

test("suggested person reference requires explicit unassignment and never exposes an editable internal ID", async () => {
  current = workflow({ units: [{ ...unit("Work", "needs_review", "work_task_repair"), fields: { name: "Work", assigned_user_id: "synthetic-internal-person", priority: "standard", review_status: "needs_review" } }] }); await open();
  expect(screen.queryByLabelText("Assigned user ID")).not.toBeInTheDocument();
  expect(screen.getByText("Save Private Review for Work")).toBeDisabled();
  const choice = screen.getByLabelText("Leave this ticket unassigned."); expect(choice).not.toBeChecked();
  fireEvent.click(choice); expect(api.post).not.toHaveBeenCalled(); fireEvent.click(screen.getByText("Save Private Review for Work"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); expect(api.post.mock.calls[0][1].payload.items[0].fields.assigned_user_id).toBeNull();
});

test("authorized directory choice is explicit, scoped, readable, and must be renewed after restore", async () => {
  current = workflow({ capabilities: { can_review: true, can_confirm: true, can_assign: true }, units: [{ ...unit("Work", "needs_review", "work_task_repair"), fields: { name: "Work", assigned_user_id: "person-1", priority: "standard", review_status: "needs_review" } }] }); await open();
  expect(screen.getByLabelText("Assign work ticket")).toHaveValue(""); expect(screen.getByText("Save Private Review for Work")).toBeDisabled();
  api.get.mockResolvedValueOnce({ data: [{ id: "person-1", full_name: "Synthetic Groom", role: "groom" }] }); fireEvent.click(screen.getByText("Load Available Staff")); await screen.findByRole("option", { name: "Synthetic Groom (groom)" });
  expect(screen.getByLabelText("Assign work ticket")).toHaveValue(""); fireEvent.change(screen.getByLabelText("Assign work ticket"), { target: { value: "person-1" } });
  expect(screen.getByText("Save Private Review for Work")).toBeEnabled(); const saved = JSON.parse(JSON.stringify(mockRecovery.value)); act(() => mockRecovery.onRestore(saved));
  expect(screen.getByText("Save Private Review for Work")).toBeDisabled(); expect(api.post).not.toHaveBeenCalled();
  api.get.mockResolvedValueOnce({ data: [{ id: "person-1", full_name: "Synthetic Groom", role: "groom" }] }); fireEvent.click(screen.getByText("Load Available Staff")); await screen.findByRole("option", { name: "Synthetic Groom (groom)" }); fireEvent.change(screen.getByLabelText("Assign work ticket"), { target: { value: "person-1" } }); fireEvent.click(screen.getByText("Save Private Review for Work"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); expect(api.post.mock.calls[0][1].payload.items[0].fields).toMatchObject({ assigned_user_id: "person-1", assigned_role: "groom" });
});
test("actors without assignment capability cannot fetch a staff directory", async () => {
  current = workflow({ units: [{ ...unit("Work", "needs_review", "work_task_repair"), fields: { name: "Work", assigned_user_id: "person-1", review_status: "needs_review" } }] }); await open();
  expect(screen.queryByText("Load Available Staff")).not.toBeInTheDocument(); expect(api.get.mock.calls.map(([path]) => path)).not.toContain("/staff-portal/staff-directory"); expect(screen.getByText("Save Private Review for Work")).toBeDisabled();
});

test("non-numeric source quantity is not silently coerced into zero", async () => {
  current = workflow({ units: [{ ...unit("A"), fields: { ...unit("A").fields, quantity: false } }] }); await open();
  fireEvent.click(screen.getByText("Save Private Review for A")); expect(api.post).not.toHaveBeenCalled(); expect(screen.getByLabelText("Current quantity (blank means unknown)")).toHaveValue("false"); expect(screen.getByRole("status")).toHaveTextContent("valid nonnegative quantity");
});
test("photo upload preserves its image MIME when the browser supplies only an extension", async () => {
  current = workflow({ units: [] }); await open(); api.post.mockRejectedValueOnce(new Error("stop synthetic upload"));
  fireEvent.change(screen.getByLabelText("File for Feed room"), { target: { files: [new File(["synthetic"], "synthetic.JPG")] } }); fireEvent.click(screen.getByText("Request Extraction"));
  await screen.findByText(/source upload did not finish/); expect(api.post.mock.calls[0][1].mime_type).toBe("image/jpeg"); expect(api.post).toHaveBeenCalledTimes(1);
});

test("role-only suggestion also requires explicit unassignment and clears both assignment fields", async () => {
  current = workflow({ units: [{ ...unit("Work", "needs_review", "work_task_repair"), fields: { name: "Work", assigned_role: "trainer", review_status: "needs_review" } }] }); await open();
  expect(screen.queryByLabelText("Assigned role")).not.toBeInTheDocument(); expect(screen.getByText("Save Private Review for Work")).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Leave this ticket unassigned.")); fireEvent.click(screen.getByText("Save Private Review for Work"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1)); expect(api.post.mock.calls[0][1].payload.items[0].fields).toMatchObject({ assigned_user_id: null, assigned_role: null });
});


test.each([
  ["provider_refused", "The provider declined to prepare this suggestion."],
  ["provider_incomplete", "The provider returned an incomplete suggestion."],
  ["provider_output_invalid", "The returned suggestion could not be validated."],
])("failure classification %s appears on the persisted A4 source", async (failure_category, copy) => {
  current = workflow({ units: [], sources: [source({ state: "failed", job: { id: "failed-job", status: "extraction_failed", failure_category, draft_result: null } })] });
  await open();
  const failure = screen.getByTestId("ai-extraction-failure-failed-job");
  expect(failure).toHaveTextContent(copy); expect(failure).toHaveTextContent(/manual/i);
  expect(screen.getByText("Review Selected Items")).toBeDisabled();
  fireEvent.click(screen.getByText("Refresh Workflow"));
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
  expect(screen.getByTestId("ai-extraction-failure-failed-job")).toHaveTextContent(copy);
  expect(api.post).not.toHaveBeenCalled();
});

test("failure classification never turns A4 provider uncertainty into retry guidance", async () => {
  current = workflow({ units: [], sources: [source({ state: "outcome_unknown", capabilities: { can_generate: false, can_cancel: true }, job: { id: "held-job", status: "extraction_outcome_unknown", failure_category: "provider_refused" } })] });
  await open();
  expect(screen.getByTestId("ai-extraction-failure-held-job")).toHaveTextContent("outcome is unknown");
  expect(screen.queryByText("Request Extraction")).not.toBeInTheDocument();
  expect(screen.queryByText("The provider declined to prepare this suggestion.")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
test("a unit shows its provenance as an inference and what it needs clarified (FF-38-R003)", async () => {
  const tracked = { ...unit("A"), provenance: { basis: "ai_inferred", source_type: "photo_inventory", draft_generated_at: "2026-10-25T10:00:00Z", model_reported_date: "2026-07-02", source_reference: "left shelf" },
    clarifications: [{ field: "unit", reason: "A counted quantity needs its unit." }] };
  current = workflow({ units: [tracked] });
  await open();
  expect(screen.getByTestId("ai-workflow-unit-provenance-A")).toHaveTextContent("not a recorded fact");
  expect(screen.getByTestId("ai-workflow-unit-provenance-A")).toHaveTextContent("Draft generated 2026-10-25");
  expect(screen.getByTestId("ai-workflow-unit-provenance-A")).toHaveTextContent("Date the draft reported: 2026-07-02 (unverified)");
  expect(screen.getByTestId("ai-workflow-unit-provenance-A")).toHaveTextContent("left shelf");
  expect(screen.getByTestId("ai-workflow-unit-clarifications-A")).toHaveTextContent("A counted quantity needs its unit.");
});
test("a unit whose source was removed shows no values and cannot be reviewed or selected (FF-38-R014)", async () => {
  const gone = { ...unit("A"), fields: null, source_removed: true, capabilities: { can_review: false, can_confirm: false, can_cancel: true } };
  current = workflow({ units: [gone, unit("B")] });
  await open();
  expect(screen.getByTestId("ai-workflow-unit-source-removed-A")).toHaveTextContent("values are hidden");
  expect(screen.getByRole("heading", { name: "Removed source" })).toBeInTheDocument();
  expect(screen.getByLabelText("Select A for official save")).toBeDisabled();
  expect(screen.queryByText("Save Private Review for A")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Select B for official save")).not.toBeDisabled();
});
test("keyboard focus follows the confirmation and outcome lines (FF-38-R014, small screens)", async () => {
  await open();
  const status = screen.getByRole("status");
  expect(status).toHaveTextContent(/^$/); // always present, so a later message is announced
  select("A"); const review = screen.getByText("Review Selected Items"); review.focus(); fireEvent.click(review);
  const region = screen.getByRole("region", { name: "Confirm selected items" });
  expect(within(region).getByText("Save Only These Reviewed Items")).toHaveFocus();
  fireEvent.click(within(region).getByText("Keep Reviewing"));
  expect(screen.queryByRole("region", { name: "Confirm selected items" })).not.toBeInTheDocument();
  expect(review).toHaveFocus();
  fireEvent.change(within(screen.getByRole("region", { name: "Item A" })).getByLabelText("Current quantity (blank means unknown)"), { target: { value: "-bad" } });
  const save = screen.getByText("Save Private Review for A"); save.focus(); fireEvent.click(save);
  expect(status).toHaveTextContent("valid nonnegative quantity"); expect(status).toHaveFocus();
  const shown = status.firstChild; save.focus(); fireEvent.click(save);
  expect(status.firstChild).not.toBe(shown); // the same text is re-inserted, so the live region announces it again
  expect(status).toHaveFocus();
});
test("keep reviewing falls back to the items heading when the review button is disabled", async () => {
  await open(); select("A"); fireEvent.click(screen.getByText("Review Selected Items"));
  const region = screen.getByRole("region", { name: "Confirm selected items" });
  mockReady = false; fireEvent.click(within(region).getByLabelText(/I reviewed these exact items/)); // re-render, recovery no longer ready
  expect(screen.getByText("Review Selected Items")).toBeDisabled();
  fireEvent.click(within(region).getByText("Keep Reviewing"));
  expect(screen.getByText("Review Individual Items")).toHaveFocus();
});
test("a late outcome never takes focus out of a field being typed in, and a repeated message is announced again", async () => {
  current = workflow({ sources: [source(), source({ id: "source2", client_id: "client2", label: "Tack room" })],
    units: [unit("A", "needs_review"), { ...unit("B", "needs_review"), source_slot_id: "source2" }] });
  await open();
  const pending = deferred(); api.post.mockReturnValueOnce(pending.promise);
  fireEvent.click(screen.getByText("Save Private Review for A")); await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  const typing = within(screen.getByRole("region", { name: "Item B" })).getByLabelText("Name"); typing.focus();
  await act(async () => { pending.resolve(result(api.post.mock.calls[0][1], current)); });
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("recorded outcome"));
  expect(typing).toHaveFocus();
  fireEvent.change(within(screen.getByRole("region", { name: "Item B" })).getByLabelText("Current quantity (blank means unknown)"), { target: { value: "-bad" } });
  const save = screen.getByText("Save Private Review for B");
  save.focus(); fireEvent.click(save); expect(screen.getByRole("status")).toHaveFocus();
  save.focus(); fireEvent.click(save); expect(screen.getByRole("status")).toHaveFocus();
  expect(screen.getByRole("status")).toHaveTextContent("valid nonnegative quantity");
});
test("the confirmation lists each selected item's destination and the exact values that will be saved (FF-05-R008)", async () => {
  const ticket = { ...unit("Latch", "reviewed", "work_task_repair"), fields: { name: "Latch", category: "", title: "", details: "Sticks when wet", due_date: "2026-11-05", notes: ["Stall 4"] } };
  const plain = { ...unit("A"), fields: { name: "A", quantity: null, category: "", notes: "Front row only" } };
  current = workflow({ units: [plain, ticket, unit("B")] }); await open();
  select("A"); select("Latch"); fireEvent.click(screen.getByText("Review Selected Items"));
  const region = screen.getByRole("region", { name: "Confirm selected items" });
  const items = within(region).getAllByRole("listitem");
  expect(items).toHaveLength(2); // B was not selected
  const row = (item, label) => within(item).getByText(label).nextSibling.textContent;
  expect(items[0]).toHaveTextContent("Saves as: an inventory record in the current facility");
  expect(row(items[0], "Name")).toBe("A"); expect(row(items[0], "Category")).toBe("uncategorized"); expect(row(items[0], "Notes")).toBe("Front row only"); expect(row(items[0], "Current quantity")).toBe("Unknown"); expect(row(items[0], "Storage")).toBe("Unknown");
  expect(items[1]).toHaveTextContent("Saves as: a work ticket in the current facility");
  expect(row(items[1], "Title")).toBe("Latch"); expect(row(items[1], "Type")).toBe("repair"); expect(row(items[1], "Details")).toBe("Sticks when wet");
  expect(row(items[1], "Priority")).toBe("standard"); expect(row(items[1], "Due date")).toBe("2026-11-05");
  expect(row(items[1], "Assigned to")).toBe("Unassigned"); expect(row(items[1], "Notes")).toBe("Stall 4");
  expect(row(items[1], "Status")).toBe("open"); expect(region).toHaveTextContent("If a matching record already exists, nothing new is saved");
});
test("one confirmed command cancels the whole intake: every cancellable source, plus items whose source can't be (FF-05-R012)", async () => {
  const done = source({ id: "source2", client_id: "client2", label: "Old list", state: "cancelled", capabilities: { can_cancel: false } });
  const running = source({ id: "source3", client_id: "client3", label: "Tack room", version: "s3-v2", generation_request_id: "gen-7" });
  const orphan = { ...unit("Orphan"), source_slot_id: "source2" };
  const saved = { ...unit("Saved", "completed"), capabilities: {} };
  current = workflow({ sources: [source(), done, running], units: [unit("A"), orphan, saved] }); await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake")); expect(api.post).not.toHaveBeenCalled();
  expect(within(box).getByText(/2 sources and 1 item in this intake/)).toHaveFocus();
  api.post.mockImplementation(async (_path, body) => result(body, current));
  fireEvent.click(within(box).getByText("Yes, Cancel This Intake"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0]).toEqual(["/ai/workflows/w1/commands", expect.objectContaining({ action: "cancel", payload: {
    sources: [{ source_slot_id: "source1", expected_source_version: "source-v1" },
      { source_slot_id: "source3", expected_source_version: "s3-v2", generation_request_id: "gen-7" }],
    units: [{ unit_id: "Orphan", expected_unit_version: "version-Orphan" }],
  } })]);
});
test("keep working sends nothing and returns focus; an intake with nothing left to cancel shows no button", async () => {
  await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake")); fireEvent.click(within(box).getByText("Keep Working"));
  expect(api.post).not.toHaveBeenCalled(); expect(within(box).getByText("Cancel This Intake")).toHaveFocus();
  fireEvent.click(screen.getByText("Back to Workflows"));
  current = workflow({ sources: [source({ state: "cancelled", capabilities: { can_cancel: false } })], units: [{ ...unit("Saved", "completed"), capabilities: {} }] });
  fireEvent.click(await screen.findByRole("button", { name: /Open Barn transition/ })); await screen.findByText("Review Individual Items");
  expect(screen.queryByRole("region", { name: "Cancel This Intake" })).not.toBeInTheDocument();
});
test("the intake cancel re-reads the workflow and names the current version and attempt; a refusal takes focus", async () => {
  await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake"));
  current = workflow({ revision: 2, sources: [source({ version: "source-v2", state: "running", generation_request_id: "gen-9" })] }); // an extraction started meanwhile
  api.post.mockImplementation(async (_path, body) => result(body, current, "rejected"));
  fireEvent.click(within(box).getByText("Yes, Cancel This Intake"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].payload.sources).toEqual([{ source_slot_id: "source1", expected_source_version: "source-v2", generation_request_id: "gen-9" }]);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("rejected"));
  expect(screen.getByRole("status")).toHaveFocus();
});
test("another action closes the open question quietly, and a pending intake cancel locks only what it named", async () => {
  const other = source({ id: "source2", client_id: "client2", label: "Old list", state: "cancelled", capabilities: { can_generate: true, can_cancel: false } });
  current = workflow({ sources: [source(), other], units: [unit("A")] }); await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake"));
  fireEvent.click(screen.getByText("Refresh Workflow"));
  await waitFor(() => expect(within(box).getByText("Cancel This Intake")).toBeInTheDocument());
  expect(within(box).queryByText("Yes, Cancel This Intake")).not.toBeInTheDocument();
  const pending = deferred(); api.post.mockReturnValue(pending.promise);
  fireEvent.click(within(box).getByText("Cancel This Intake")); fireEvent.click(within(box).getByText("Yes, Cancel This Intake"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(within(screen.getByRole("region", { name: "Source Feed room" })).getByText(/Request (Another )?Extraction/).closest("fieldset")).toBeDisabled();
  expect(within(screen.getByRole("region", { name: "Source Old list" })).getByText(/Request (Another )?Extraction/).closest("fieldset")).not.toBeDisabled();
  expect(within(screen.getByRole("region", { name: "Item A" })).getByText("Cancel Remaining A")).toBeDisabled();
});
test("if the intake changed since the question, nothing is sent and it asks again with the new counts", async () => {
  await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake")); expect(within(box).getByText(/1 source in this intake/)).toBeInTheDocument();
  current = workflow({ revision: 2, sources: [source(), source({ id: "source2", client_id: "client2", label: "Old list", state: "running" })] }); // re-extracted meanwhile
  fireEvent.click(within(box).getByText("Yes, Cancel This Intake"));
  await waitFor(() => expect(within(box).getByText(/2 sources in this intake/)).toBeInTheDocument());
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("changed since you were asked");
  expect(within(box).getByText(/2 sources in this intake/)).toHaveFocus();
});
test("a failed re-read cancels nothing, and the buttons wait while it is in flight", async () => {
  await open();
  const box = screen.getByRole("region", { name: "Cancel This Intake" });
  fireEvent.click(within(box).getByText("Cancel This Intake"));
  const read = deferred(); api.get.mockReturnValueOnce(read.promise);
  fireEvent.click(within(box).getByText("Yes, Cancel This Intake"));
  expect(within(box).getByText("Cancel This Intake")).toBeDisabled();
  await act(async () => { read.reject(new Error("offline")); });
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("could not be refreshed, so nothing was cancelled");
  expect(within(box).getByText("Cancel This Intake")).not.toBeDisabled();
});
test("the confirmation shows the server's preview of what it will save, not the panel's own guess", async () => {
  const ticket = { ...unit("Latch", "reviewed", "work_task_repair"), fields: { name: "Latch", category: "", details: "" },
    official_preview: { name: "Latch", title: "Latch", type: "maintenance", details: "Server detail", priority: "critical", due_date: null, assigned_user_id: null, assigned_role: null, status: "queued", notes: ["From server"] } };
  current = workflow({ units: [ticket] }); await open();
  select("Latch"); fireEvent.click(screen.getByText("Review Selected Items"));
  const item = within(screen.getByRole("region", { name: "Confirm selected items" })).getAllByRole("listitem")[0];
  const row = (label) => within(item).getByText(label).nextSibling.textContent;
  expect(row("Type")).toBe("maintenance"); expect(row("Details")).toBe("Server detail"); expect(row("Priority")).toBe("critical");
  expect(row("Status")).toBe("queued"); expect(row("Notes")).toBe("From server");
});

// The workspace is read-only after its free period, so the confirmation is refused before anything is written. It
// answers 403, the refusal's code in X-Refusal-Code and the receipt beside the refusal's words: a known rejection, not
// an unknown outcome, so the attempt is released and the server's words are shown. Read as an unknown outcome, the
// attempt stayed held and the refusal was never shown.
test("a confirmation refused because the free period has ended is a rejection shown in the refusal's words", async () => {
  await open(); select("A");
  const words = "Your free period has ended. This workspace is read-only until you choose a plan.";
  api.post.mockImplementation(async (_path, body) => {
    const receipt = result(body, workflow({ revision: 2, units: [{ ...unit("A", "conflict"), version: "A-2" }, unit("B")] }), "rejected").data;
    receipt.command.error_code = "free_period_read_only";
    throw { response: { status: 403, headers: { "x-refusal-code": "free_period_read_only" }, data: { detail: words, ...receipt } } };
  });
  confirm(); await screen.findByText(words);
  expect(mockRecovery.value.attempts).toEqual({});
  expect(screen.queryByText(/outcome could not be confirmed/)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
