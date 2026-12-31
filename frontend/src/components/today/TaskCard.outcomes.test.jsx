// FF-21-R004 / FF-21-R005 / FF-09-R003: on Today a worker records what actually happened. Done stays the check button;
// any other outcome is chosen in the picker with its reason, and nothing is ever preset to Done (C5). A recorded task
// says what its record says: an issue never reads as complete.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../hooks/useCareEditor", () => () => ({ locked: false, busy: false, pending: false, capture: () => () => true,
  recovery: { flush: () => Promise.resolve(), complete: () => Promise.resolve() } }));
jest.mock("../../hooks/usePrivateAttachments", () => () => ({ ready: true, busy: false, files: [], reference: jest.fn() }));
jest.mock("../CareEditorStatus", () => () => null);
jest.mock("../CareWatch", () => ({ restrictionText: () => "hand walk" }));
import TaskCard from "./TaskCard";

const gate = { id: "gate", category: "custom", title: "Check gate", status: "due", scheduled_at: "2026-12-24T12:00:00Z" };
const card = (task, props = {}) => render(<TaskCard task={task} horses={{ h1: { id: "h1", name: "Comet" } }}
  onComplete={props.complete || jest.fn(async () => true)} onSkip={props.skip || jest.fn(async () => true)}
  syncStateForTask={() => null} {...props} />);
const pick = (id, outcome, reason) => {
  fireEvent.click(screen.getByTestId(`task-outcome-choice-${outcome}-${id}`));
  if (reason !== undefined) fireEvent.change(screen.getByTestId(`task-outcome-reason-${id}`), { target: { value: reason } });
};

test("the picker opens with nothing chosen, offers no Done of its own, and records nothing until an outcome has its reason", () => {
  const complete = jest.fn(async () => true), skip = jest.fn(async () => true);
  card(gate, { complete, skip });
  const button = screen.getByTestId("other-outcome-btn-gate");
  expect(button).toHaveAccessibleName("Other outcome");
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(button);
  expect(button).toHaveAttribute("aria-expanded", "true");
  const form = screen.getByTestId("task-outcome-gate");
  expect(within(form).getAllByRole("radio").map((r) => r.value)).toEqual(["partial", "skipped", "refused", "issue"]);
  expect(within(form).getAllByRole("radio").some((r) => r.checked)).toBe(false);
  expect(within(form).getByText("Partly Done")).toBeInTheDocument();
  expect(within(form).getByText("Not Done")).toBeInTheDocument();
  const record = screen.getByTestId("task-outcome-record-gate");
  expect(record).toHaveTextContent("Record Outcome");
  expect(record).toBeDisabled();
  pick("gate", "issue");
  expect(record).toBeDisabled();
  fireEvent.change(screen.getByTestId("task-outcome-reason-gate"), { target: { value: "   " } });
  expect(record).toBeDisabled();
  fireEvent.click(record);
  expect(complete).not.toHaveBeenCalled();
  expect(skip).not.toHaveBeenCalled();
});

test("Partly Done and Issue go to the completion route with the outcome and the reason typed", async () => {
  const complete = jest.fn(async () => true);
  card(gate, { complete });
  fireEvent.click(screen.getByTestId("other-outcome-btn-gate"));
  pick("gate", "partial", "  Top latch only  ");
  fireEvent.click(screen.getByTestId("task-outcome-record-gate"));
  await waitFor(() => expect(complete).toHaveBeenCalledWith(gate,
    { evidence_attachments: [], outcome: "partial", payload_actual: { reason: "Top latch only" } }));
  await waitFor(() => expect(screen.queryByTestId("task-outcome-gate")).not.toBeInTheDocument());
  fireEvent.click(screen.getByTestId("other-outcome-btn-gate"));
  pick("gate", "issue", "Hinge broken");
  fireEvent.click(screen.getByTestId("task-outcome-record-gate"));
  await waitFor(() => expect(complete).toHaveBeenLastCalledWith(gate,
    { evidence_attachments: [], outcome: "issue", payload_actual: { reason: "Hinge broken" } }));
});

test("Not Done and Refused go to the skip route with the worker's reason, and a refused save keeps what was typed", async () => {
  const skip = jest.fn(async () => false);
  card(gate, { skip });
  fireEvent.click(screen.getByTestId("other-outcome-btn-gate"));
  pick("gate", "refused", "Would not come in");
  fireEvent.click(screen.getByTestId("task-outcome-record-gate"));
  await waitFor(() => expect(skip).toHaveBeenCalledWith(gate, { refused: true, reason: "Would not come in" }));
  expect(screen.getByTestId("task-outcome-reason-gate")).toHaveValue("Would not come in");
  skip.mockResolvedValue(true);
  pick("gate", "skipped");
  fireEvent.click(screen.getByTestId("task-outcome-record-gate"));
  await waitFor(() => expect(skip).toHaveBeenLastCalledWith(gate, { refused: false, reason: "Would not come in" }));
  await waitFor(() => expect(screen.queryByTestId("task-outcome-gate")).not.toBeInTheDocument());
});

test("a swipe left opens the picker at Not Done and records nothing by itself", async () => {
  const skip = jest.fn(async () => true), complete = jest.fn(async () => true);
  card(gate, { skip, complete });
  const row = screen.getByText("Check gate");
  fireEvent.touchStart(row, { touches: [{ clientX: 200 }] });
  fireEvent.touchMove(row, { touches: [{ clientX: 100 }] });
  fireEvent.touchEnd(row);
  await waitFor(() => expect(screen.getByTestId("task-outcome-choice-skipped-gate")).toBeChecked());
  expect(skip).not.toHaveBeenCalled();
  expect(complete).not.toHaveBeenCalled();
  expect(screen.getByTestId("task-outcome-record-gate")).toBeDisabled();
});

test("a turnout task offers no Partly Done: its writer closes the task whatever the outcome", () => {
  card({ ...gate, id: "out", category: "turnout_out", title: "Turn out" });
  fireEvent.click(screen.getByTestId("other-outcome-btn-out"));
  expect(within(screen.getByTestId("task-outcome-out")).getAllByRole("radio").map((r) => r.value))
    .toEqual(["skipped", "refused", "issue"]);
});

test("a rehab session with limits recorded Partly Done says what was done, in minutes that read as a number", async () => {
  const limits = { task: { minutes: 10 }, stall_rest: [] };
  const task = { ...gate, id: "walk", category: "rehab", title: "Hand walk", linked_horse_ids: ["h1"], current_limits: limits };
  const complete = jest.fn(async () => true);
  card(task, { complete });
  fireEvent.click(screen.getByTestId("other-outcome-btn-walk"));
  pick("walk", "partial", "Stopped early, sore");
  fireEvent.change(screen.getByTestId("task-outcome-minutes-walk"), { target: { value: "five" } });
  expect(screen.getByTestId("task-outcome-record-walk")).toBeDisabled();
  fireEvent.change(screen.getByTestId("task-outcome-minutes-walk"), { target: { value: "5" } });
  fireEvent.change(screen.getByTestId("task-outcome-surface-walk"), { target: { value: "Arena" } });
  fireEvent.click(screen.getByTestId("task-outcome-record-walk"));
  await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
  const [, sent] = complete.mock.calls[0];
  expect(sent.outcome).toBe("partial");
  expect(sent.payload_actual).toMatchObject({ reason: "Stopped early, sore", observed: { minutes: 5, surface: "Arena" } });
});

test.each([
  [{ status: "completed", recorded_outcome: "issue" }, "Recorded as an issue"],
  [{ status: "completed", recorded_outcome: "done" }, "Recorded complete"],
  [{ status: "completed", recorded_outcome: "partial" }, "Recorded partly done"],
  [{ status: "skipped", recorded_outcome: "refused" }, "Recorded as refused"],
  [{ status: "skipped", recorded_outcome: "skipped" }, "Not completed"],
  [{ status: "completed" }, "Recorded complete"],
  [{ status: "skipped" }, "Not completed"],
  [{ status: "completed", recorded_outcome: "__proto__" }, "Recorded complete"],
  [{ status: "skipped", recorded_outcome: "toString" }, "Not completed"],
])("a recorded task %o reads %s", (fields, words) => {
  card({ ...gate, ...fields });
  expect(screen.getByTestId("task-recorded-gate")).toHaveTextContent(words);
  expect(screen.queryByTestId("other-outcome-btn-gate")).not.toBeInTheDocument();
});

test("a task left open with a partial on record says so, and can still be recorded", () => {
  card({ ...gate, status: "in_progress", recorded_outcome: "partial" });
  expect(screen.getByTestId("task-partly-done-gate")).toHaveTextContent("Partly done so far. Record the rest when it is finished.");
  expect(screen.getByTestId("complete-btn-gate")).toBeInTheDocument();
  expect(screen.getByTestId("other-outcome-btn-gate")).toBeInTheDocument();
});

test("in bulk mode a selected row chooses its own outcome, Done included, with none chosen at first", () => {
  const onBulkChoice = jest.fn();
  const { rerender } = card(gate, { bulkMode: true, selected: true, onBulkChoice, onSelectToggle: jest.fn() });
  const form = screen.getByTestId("bulk-outcome-gate");
  expect(within(form).getAllByRole("radio").map((r) => r.value)).toEqual(["done", "partial", "skipped", "refused", "issue"]);
  expect(within(form).getAllByRole("radio").some((r) => r.checked)).toBe(false);
  expect(within(form).queryByRole("button", { name: "Record Outcome" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("bulk-outcome-choice-done-gate"));
  expect(onBulkChoice).toHaveBeenCalledWith("gate", { outcome: "done", reason: "", minutes: "", surface: "" });
  rerender(<TaskCard task={gate} horses={{}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={() => null}
    bulkMode selected={false} onBulkChoice={onBulkChoice} onSelectToggle={jest.fn()} />);
  expect(screen.queryByTestId("bulk-outcome-gate")).not.toBeInTheDocument();
});
