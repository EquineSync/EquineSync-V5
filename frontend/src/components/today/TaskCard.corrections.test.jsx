// FF-21-R005 PR 2 / FF-09-R007: a recorded outcome is corrected from Today where the server says this person may
// (task.recorded.can_correct). The screen never works the rule out itself; a turnout, vet or farrier task says to void
// and record again; a dose is left to Medications; with the switch off there is no block and nothing shows.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "worker", role: "groom", barn_id: "barn" } }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => "barn" } }));
jest.mock("../../hooks/useCareEditor", () => () => ({ locked: false, busy: false, pending: false, capture: () => () => true,
  recovery: { flush: () => Promise.resolve(), complete: () => Promise.resolve() } }));
jest.mock("../../hooks/usePrivateAttachments", () => () => ({ ready: true, busy: false, files: [], reference: jest.fn() }));
jest.mock("../CareEditorStatus", () => () => null);
jest.mock("../CareWatch", () => ({ restrictionText: () => "hand walk" }));
jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
import { api } from "../../lib/api";
import TaskCard from "./TaskCard";

const recorded = (over = {}) => ({ completion_id: "c1", outcome: "issue", can_correct: true, corrected_by: "correction",
  ...over });
const gate = (block, over = {}) => ({ id: "gate", category: "custom", title: "Check gate", status: "completed",
  scheduled_at: "2026-12-24T12:00:00Z", recorded_outcome: block?.outcome, ...(block ? { recorded: block } : {}), ...over });
const card = (task, props = {}) => render(<TaskCard task={task} horses={{}} onComplete={jest.fn()} onSkip={jest.fn()}
  syncStateForTask={() => null} onCorrected={props.onCorrected || jest.fn()} {...props} />);

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockResolvedValue({ data: { items: [], recorded: null } });
  api.post.mockResolvedValue({ data: { correction: { id: "x" }, task_status: "completed" } });
});

test("Correct shows only where the server says this person may correct the record", () => {
  const { unmount } = card(gate(recorded()));
  expect(screen.getByTestId("correct-btn-gate")).toHaveTextContent("Correct");
  unmount();
  card(gate(recorded({ can_correct: false })));
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
});

test("with the switch off Today carries no block, and no correction is offered", () => {
  card(gate(null, { recorded_outcome: "issue" }));
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  expect(screen.queryByTestId("task-own-record-gate")).toBeNull();
});

test("a turnout, vet or farrier task says to void and record again, and offers no correction", () => {
  card(gate(recorded({ can_correct: false, corrected_by: "record_again" }), { category: "turnout_out" }));
  expect(screen.getByTestId("task-own-record-gate")).toHaveTextContent(
    "This kind of task keeps its own record. Void the outcome and record it again instead.");
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
});

test("a dose is left to Medications: no correction and no line on Today", () => {
  card(gate(recorded({ can_correct: false, corrected_by: "medications" }), { category: "medication" }));
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  expect(screen.queryByTestId("task-own-record-gate")).toBeNull();
});

test("a kind of record the screen does not know shows only what can_correct says", () => {
  const { unmount } = card(gate(recorded({ can_correct: false, corrected_by: "a_later_kind" })));
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  expect(screen.queryByTestId("task-own-record-gate")).toBeNull();
  unmount();
  card(gate(recorded({ can_correct: "yes" })));   // only a true answer offers a correction
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
});

test("a correction offers every other outcome, asks why for each, and sends the record it corrects", async () => {
  const onCorrected = jest.fn();
  card(gate(recorded()), { onCorrected });
  fireEvent.click(screen.getByTestId("correct-btn-gate"));
  const form = screen.getByTestId("task-correct-gate");
  expect(within(form).getAllByRole("radio").map((r) => r.value)).toEqual(["done", "partial", "skipped", "refused"]);
  expect(within(form).getAllByRole("radio").some((r) => r.checked)).toBe(false);
  const save = screen.getByTestId("task-correct-record-gate");
  expect(save).toHaveTextContent("Save Correction");
  fireEvent.click(screen.getByTestId("task-correct-choice-done-gate"));
  expect(save).toBeDisabled();   // Done too needs a reason when it corrects a record
  fireEvent.change(screen.getByTestId("task-correct-reason-gate"), { target: { value: "  It was fixed before noon  " } });
  expect(save).not.toBeDisabled();
  fireEvent.click(save);
  await waitFor(() => expect(onCorrected).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path, body] = api.post.mock.calls[0];
  expect(path).toBe("/tasks/gate/outcome-corrections");
  expect(body).toEqual({ client_correction_id: expect.stringMatching(/^fix-[A-Za-z0-9_.:-]{6,}$/), completion_id: "c1",
    outcome: "done", reason: "It was fixed before noon" });
  expect(screen.queryByTestId("task-correct-gate")).toBeNull();
});

test("a refusal shows the server's words, and trying again resends the same correction", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "care_correction_task_closed",
    message: "Another recorded outcome already closed this task; correct that one." } } } });
  const onCorrected = jest.fn();
  card(gate(recorded()), { onCorrected });
  fireEvent.click(screen.getByTestId("correct-btn-gate"));
  fireEvent.click(screen.getByTestId("task-correct-choice-skipped-gate"));
  fireEvent.change(screen.getByTestId("task-correct-reason-gate"), { target: { value: "Horse was away" } });
  fireEvent.click(screen.getByTestId("task-correct-record-gate"));
  expect(await screen.findByTestId("task-correct-problem-gate")).toHaveTextContent(
    "Another recorded outcome already closed this task; correct that one.");
  expect(onCorrected).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("task-correct-record-gate"));
  await waitFor(() => expect(onCorrected).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[1][1].client_correction_id).toBe(api.post.mock.calls[0][1].client_correction_id);
});

test("the correction history is shown when the record has one", async () => {
  api.get.mockResolvedValue({ data: { items: [{ id: "k1", before: { outcome: "done" }, after: { outcome: "issue" },
    reason: "Water was cloudy", corrected_by_name: "Manager One" }], recorded: recorded() } });
  card(gate(recorded()));
  fireEvent.click(screen.getByTestId("correct-btn-gate"));
  expect(await screen.findByTestId("task-corrections-gate")).toHaveTextContent("Done to Issue: Water was cloudy (Manager One)");
  expect(api.get).toHaveBeenCalledWith("/tasks/gate/outcome-corrections");
});
