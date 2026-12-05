import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
let mockActor;
let mockQueueListener;
let mockRows;
let mockRecovery;
let mockRecoveryOptions;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/taskSync", () => ({
  reconcileTurnoutForTask: jest.fn(), newClientCompletionId: jest.fn(), enqueueComplete: jest.fn(), enqueueSkip: jest.fn(), getPendingForTask: jest.fn(() => []),
  subscribeSyncState: fn => { mockQueueListener = fn; fn([]); return () => {}; },
}));
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { newClientCompletionId, enqueueComplete, enqueueSkip, getPendingForTask, reconcileTurnoutForTask } from "../lib/taskSync";
import Turnout from "./Turnout";
const task = (id, status = "planned") => ({ id, category: "turnout_out", title: "Night turnout", status,
  turnout_source_version: "a".repeat(64), execution: status === "completed" ? { outcome: "done", payload_actual: { horse_results: [{ horse_id: "h1", moved: true, gear_outcome: "as_instructed" }] } } : status === "skipped" ? { outcome: "skipped" } : null, scheduled_at: "2026-10-19T18:00:00Z", linked_horse_ids: ["h1"], payload: { paddock: "Pasture A", group: "Night group", gear: ["Fly mask"], bring_in_instruction: "Before morning feed" } });
const view = () => <MemoryRouter><Turnout /></MemoryRouter>;
beforeEach(() => {
  mockActor = { id: "staff", barn_id: "barn", role: "barn_manager" };
  mockRows = [task("one")]; jest.clearAllMocks();
  getPendingForTask.mockReturnValue([]); newClientCompletionId.mockReturnValue("stable-turnout-completion");
  mockRecovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLocalLeave: jest.fn(), flush: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(options => { mockRecoveryOptions = options; return mockRecovery; });
  enqueueComplete.mockReturnValue("durable-complete"); enqueueSkip.mockReturnValue("durable-skip");
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/horses" ? [{ id: "h1", name: "Margarita" }, { id: "h2", name: "Ladybug" }] : { items: url.includes("category=turnout_out") ? mockRows : [] } }));
});
const open = async () => { fireEvent.click(await screen.findByTestId("turnout-complete-one")); };
const fillException = () => {
  fireEvent.change(screen.getByLabelText("Determination"), { target: { value: "Original move not safe tonight" } });
  fireEvent.change(screen.getByLabelText("Action taken"), { target: { value: "Left Margarita in her stall" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Assigned blanket could not be found; contacted manager by phone" } });
};
const confirmMove = () => {
  fireEvent.click(screen.getByLabelText("Margarita made this move"));
  fireEvent.change(screen.getByLabelText("Gear outcome for Margarita"), { target: { value: "as_instructed" } });
};
test("skipped work is a recorded exception, never a completed move or all-horses success", async () => {
  mockRows = [task("one", "skipped")]; render(view());
  await screen.findByTestId("turnout-row-one");
  expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.getByText("1 exception · 0 remaining")).toBeInTheDocument();
  expect(screen.getByText("Not completed — exception recorded")).toBeInTheDocument();
  expect(screen.queryByText("All horses settled")).not.toBeInTheDocument();
  expect(screen.queryByText("All scheduled moves confirmed")).not.toBeInTheDocument();
});
test("mobile-visible exception entry requires actual determination, action and reason", async () => {
  render(view()); fireEvent.click(await screen.findByTestId("turnout-skip-one"));
  const save = screen.getByRole("button", { name: "Save exception" });
  expect(save).toBeDisabled(); fillException(); fireEvent.click(save);
  await waitFor(() => expect(enqueueSkip).toHaveBeenCalledTimes(1));
  expect(enqueueSkip).toHaveBeenCalledWith("one", expect.objectContaining({ reason: "Assigned blanket could not be found; contacted manager by phone", notes: expect.stringContaining("Action taken: Left Margarita in her stall") }));
  // Owner transparency T4 follow-up (a): the exception carries when it was recorded on this device, so a note typed
  // offline is dated by when it was typed, not when it syncs.
  expect(enqueueSkip.mock.calls[0][1].completed_at).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$/);
  expect(enqueueComplete).not.toHaveBeenCalled();
  expect(api.get.mock.calls.every(([url]) => !url.includes("help"))).toBe(true);
});
test("a move requires each linked horse and gear outcome, without changing its standing plan", async () => {
  mockRows = [{ ...task("one"), linked_horse_ids: ["h1", "h2"] }]; render(view()); await open();
  const save = screen.getByRole("button", { name: "Save completed move" });
  expect(save).toBeDisabled(); confirmMove(); expect(save).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Ladybug made this move"));
  fireEvent.change(screen.getByLabelText("Gear outcome for Ladybug"), { target: { value: "not_required" } });
  fireEvent.click(save); await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(enqueueComplete).toHaveBeenCalledWith("one", expect.objectContaining({ outcome: "done", payload_actual: expect.objectContaining({ horse_results: [{ horse_id: "h1", moved: true, gear_outcome: "as_instructed" }, { horse_id: "h2", moved: true, gear_outcome: "not_required" }] }) }));
  expect(screen.getByText(/Pasture A/)).toBeInTheDocument();
});
test("substitute gear requires an explained one-occurrence determination", async () => {
  render(view()); await open(); fireEvent.click(screen.getByLabelText("Margarita made this move"));
  fireEvent.change(screen.getByLabelText("Gear outcome for Margarita"), { target: { value: "substitute" } });
  const save = screen.getByRole("button", { name: "Save completed move" }); expect(save).toBeDisabled();
  fillException(); fireEvent.click(save); await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(enqueueComplete.mock.calls[0][1].notes).toContain("Original move not safe tonight");
  expect(enqueueSkip).not.toHaveBeenCalled();
});
test.each(["queued", "syncing", "failed", "held"])("%s outcome cannot be displayed as a server-confirmed move", async state => {
  render(view()); await screen.findByTestId("turnout-row-one");
  await act(async () => mockQueueListener([{ task_id: "one", kind: "single", state, action: "complete" }]));
  expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.queryByText("All scheduled moves confirmed")).not.toBeInTheDocument();
  expect(screen.getByTestId("turnout-sync-one")).toHaveTextContent(state === "failed" ? "Not saved to server" : state === "held" ? "Needs review" : "Awaiting server confirmation");
  expect(screen.queryByTestId("turnout-complete-one")).not.toBeInTheDocument();
});
test("storage failure preserves the unsaved input and never confirms a move", async () => {
  enqueueComplete.mockImplementation(() => { throw new Error("Device storage is full"); });
  render(view()); await open(); confirmMove(); fireEvent.click(screen.getByRole("button", { name: "Save completed move" }));
  await screen.findByText("Device storage is full");
  expect(screen.getByLabelText("Margarita made this move")).toBeChecked();
  expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Check saved action" })).toBeEnabled();
  expect(mockRecovery.complete).not.toHaveBeenCalled();
});
test("only a refreshed server completion produces the completed count", async () => {
  render(view()); await open(); confirmMove(); fireEvent.click(screen.getByRole("button", { name: "Save completed move" }));
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  mockRows = [task("one", "completed")];
  await act(async () => mockQueueListener([{ task_id: "one", kind: "single", state: "synced", action: "complete" }]));
  expect(await screen.findByText("1 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.getByText("All scheduled moves confirmed")).toBeInTheDocument();
});
test("a failed plan read is an error rather than an empty turnout plan", async () => {
  api.get.mockRejectedValue(new Error("Offline")); render(view());
  const planAlert = (await screen.findByText(/Turnout plan could not be refreshed/)).closest('[role="alert"]');
  const reviewAlert = (await screen.findByText("Held instructions could not be checked.")).closest('[role="alert"]');
  expect(planAlert).not.toBe(reviewAlert);
  expect(within(planAlert).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(within(reviewAlert).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.queryByText("No turnout moves scheduled for today.")).not.toBeInTheDocument();
});
test("context changes lock old rows and ignore a late previous-context response", async () => {
  let finish; api.get.mockImplementation(url => url === "/horses" ? Promise.resolve({ data: [] }) : new Promise(resolve => { finish = resolve; }));
  const rendered = render(view());
  mockActor = { id: "other", barn_id: "other-barn", role: "horse_owner" }; rendered.rerender(view());
  await act(async () => finish({ data: { items: [task("private-old")] } }));
  expect(screen.getByText("Turnout is locked. Reopen after signing in or changing workspace.")).toBeInTheDocument();
  expect(screen.queryByTestId("turnout-row-private-old")).not.toBeInTheDocument();
});

test.each(["partial", "issue", null])("historical %s outcome is not a confirmed move", async outcome => {
  mockRows = [{ ...task("one", "completed"), execution: outcome ? { outcome } : null }]; render(view());
  await screen.findByTestId("turnout-row-one"); expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.queryByText("All scheduled moves confirmed")).not.toBeInTheDocument();
  expect(screen.queryByTestId("turnout-complete-one")).not.toBeInTheDocument();
});
test("private preservation must succeed before queue handoff", async () => {
  render(view()); await open(); mockRecovery.preserve.mockRejectedValue(new Error("Private recovery unavailable"));
  confirmMove(); fireEvent.click(screen.getByRole("button", { name: "Save completed move" }));
  expect(await screen.findByText("Private recovery unavailable")).toBeInTheDocument();
  expect(enqueueComplete).not.toHaveBeenCalled(); expect(mockRecovery.complete).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Margarita made this move")).toBeChecked();
});
test("raw partial exception input restores privately and Close uses the scoped leave guard", async () => {
  render(view()); await open();
  await act(async () => mockRecoveryOptions.onRestore({ form: { mode: "exception", determination: "unfinished", action: "left inside", reason: "", note: "private incomplete", results: {} }, submission: null }));
  expect(screen.getByLabelText("Determination")).toHaveValue("unfinished"); expect(screen.getByLabelText("Reason")).toHaveValue("");
  expect(screen.getByRole("button", { name: "Save exception" })).toBeDisabled();
  expect(mockRecoveryOptions).toEqual(expect.objectContaining({ adapter: "engine_turnout", subjectId: "one", recordId: "a".repeat(64), sourceVersion: "engine-turnout:v1" }));
  fireEvent.click(screen.getByRole("button", { name: "Close" })); expect(mockRecovery.guardLocalLeave).toHaveBeenCalledTimes(1);
  expect(enqueueComplete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
});
test("restored unknown submission checks its receipt without re-enqueueing", async () => {
  render(view()); await open();
  await act(async () => mockRecoveryOptions.onRestore({ form: { mode: "exception", determination: "not completed", action: "left inside", reason: "blanket missing", note: "", results: {} }, submission: { kind: "skip", state: "unknown", body: { client_completion_id: "original-command" } } }));
  expect(enqueueSkip).not.toHaveBeenCalled();
  api.get.mockResolvedValue({ data: { state: "recorded", completion: { voided: false, client_completion_id: "original-command" } } });
  fireEvent.click(screen.getByRole("button", { name: "Check saved action" }));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/tasks/one/completion-receipts/original-command", expect.objectContaining({ _expectedUser: "staff", _expectedBarn: "barn" })));
  expect(enqueueSkip).not.toHaveBeenCalled(); expect(enqueueComplete).not.toHaveBeenCalled();
});

test("a legacy done outcome records the move but does not invent gear confirmation", async () => {
  mockRows = [{ ...task("one", "completed"), execution: { outcome: "done" } }]; render(view());
  await screen.findByText("1 of 1 moves confirmed");
  expect(screen.getByText("Move recorded — gear details unavailable")).toBeInTheDocument();
  expect(screen.getByText("Moves recorded; review gear evidence")).toBeInTheDocument();
  expect(screen.queryByText("All scheduled moves confirmed")).not.toBeInTheDocument();
});

test("a held receipt keeps the private original and never becomes an applied outcome", async () => {
  render(view()); await open();
  await act(async () => mockRecoveryOptions.onRestore({ form: { mode: "exception", results: {}, determination: "not complete", action: "left inside", reason: "blanket missing", note: "" }, submission: { kind: "skip", state: "unknown", body: { client_completion_id: "held-command" } } }));
  api.get.mockResolvedValue({ data: { state: "held", completion: { voided: true } } });
  fireEvent.click(screen.getByRole("button", { name: "Check saved action" }));
  await screen.findByText(/No matching recorded outcome was confirmed/);
  expect(mockRecovery.complete).not.toHaveBeenCalled(); expect(enqueueComplete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Retry same saved record" })).not.toBeInTheDocument();
});


test("held turnout offers exact outcome discovery without making a new command", async () => {
  render(view()); await screen.findByTestId("turnout-row-one");
  await act(async () => mockQueueListener([{ task_id: "one", kind: "single", state: "held", action: "complete" }]));
  fireEvent.click(screen.getByRole("button", { name: "Check saved turnout outcome" }));
  await waitFor(() => expect(reconcileTurnoutForTask).toHaveBeenCalledWith("one"));
  expect(enqueueComplete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
});


test("a different queued body sharing the saved identity cannot erase the private original", async () => {
  render(view()); await open();
  const pending = { kind: "skip", state: "unknown", body: { client_completion_id: "same-identity", notes: "my original", turnout_source_version: "a".repeat(64) } };
  await act(async () => mockRecoveryOptions.onRestore({ form: { mode: "exception" }, submission: pending }));
  getPendingForTask.mockReturnValue([{ id: "same-identity", action: "skip", body: { ...pending.body, notes: "different input" } }]);
  fireEvent.click(screen.getByRole("button", { name: "Check saved action" }));
  await screen.findByText(/No matching recorded outcome was confirmed/);
  expect(mockRecovery.complete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
});


test("a skipped status without a canonical receipt remains review work, never a recorded exception", async () => {
  mockRows = [{ ...task("one", "skipped"), execution: null }]; render(view());
  await screen.findByText("Recorded task needs review — actual move outcome unavailable");
  expect(screen.getByText("0 of 1 moves confirmed")).toBeInTheDocument();
  expect(screen.getByText("0 exceptions · 1 remaining")).toBeInTheDocument();
  expect(screen.queryByText("Not completed — exception recorded")).not.toBeInTheDocument();
  expect(screen.queryByTestId("turnout-complete-one")).not.toBeInTheDocument();
  expect(screen.queryByTestId("turnout-skip-one")).not.toBeInTheDocument();
});

test('catalogue recovery opens its exact prior occurrence outside today without changing today counts', async () => {
  mockRows = [];
  const previous = { ...task('previous'), scheduled_at: '2026-10-17T18:00:00Z' };
  api.get.mockImplementation(url => Promise.resolve({ data: url.includes('task_id=previous') ? { items: [previous] } : url === '/horses' ? [{ id: 'h1', name: 'Margarita' }] : { items: [] } }));
  render(<MemoryRouter initialEntries={[`/turnout?recoverTask=previous&recoverSource=${'a'.repeat(64)}`]}><Turnout /></MemoryRouter>);
  await screen.findByRole('form', { name: 'Record actual turnout move' });
  expect(mockRecoveryOptions.subjectId).toBe('previous'); expect(mockRecoveryOptions.recordId).toBe('a'.repeat(64));
  expect(screen.getByRole('button', { name: 'Save completed move' })).toBeDisabled();
  await act(async () => mockRecoveryOptions.onRestore({ form: { mode: 'exception', results: {}, determination: 'unfinished original', action: 'left inside', reason: '', note: '' }, submission: null }));
  expect(screen.getByLabelText('Determination')).toHaveValue('unfinished original');
  expect(screen.getByText('0 of 0 moves confirmed')).toBeInTheDocument();
  expect(enqueueComplete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
});

test.each(['source_changed', 'missing'])('catalogue recovery holds %s occurrence without opening a new draft', async condition => {
  const previous = { ...task('previous'), turnout_source_version: 'b'.repeat(64) };
  api.get.mockImplementation(url => Promise.resolve({ data: url.includes('task_id=previous') ? { items: condition === 'missing' ? [] : [previous] } : url === '/horses' ? [] : { items: [] } }));
  render(<MemoryRouter initialEntries={[`/turnout?recoverTask=previous&recoverSource=${'a'.repeat(64)}`]}><Turnout /></MemoryRouter>);
  await screen.findByText(/original turnout occurrence or instructions changed/);
  expect(useProtectedDraft).not.toHaveBeenCalled();
  expect(enqueueComplete).not.toHaveBeenCalled(); expect(enqueueSkip).not.toHaveBeenCalled();
});
