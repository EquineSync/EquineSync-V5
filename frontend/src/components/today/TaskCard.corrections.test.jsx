// FF-21-R005 PR 2 / FF-09-R007: a recorded outcome is corrected from Today where the server says this person may
// (task.recorded.can_correct). The screen never works the rule out itself. A turnout, vet or farrier task and a dose
// show the server's line for where the record is corrected, or that it isn't corrected here (recorded.corrected_where,
// Care and Safety review 8029153504 and 8029664425); with the switch off there is no block and nothing shows.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
  expect(screen.queryByTestId("task-corrected-where-gate")).toBeNull();
});

test("a turnout, vet or farrier task shows where its record is corrected, in the server's words, and offers no correction", () => {
  const { unmount } = card(gate(recorded({ can_correct: false, corrected_by: "own_record",
    corrected_where: "A turnout record isn't corrected here." }), { category: "turnout_out" }));
  expect(screen.getByTestId("task-corrected-where-gate")).toHaveTextContent(/^A turnout record isn't corrected here\.$/);
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  unmount();
  card(gate(recorded({ can_correct: false, corrected_by: "own_record",
    corrected_where: "Correct the vet record on the horse's Health tab." }), { category: "vet" }));
  expect(screen.getByTestId("task-corrected-where-gate")).toHaveTextContent(/^Correct the vet record on the horse's Health tab\.$/);
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
});

test("a dose says it isn't corrected here, and offers no correction", () => {
  card(gate(recorded({ can_correct: false, corrected_by: "medications", corrected_where: "A dose isn't corrected here." }),
    { category: "medication" }));
  expect(screen.getByTestId("task-corrected-where-gate")).toHaveTextContent(/^A dose isn't corrected here\.$/);
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
});

test("a record that keeps its own record, with no line from the server, shows nothing and offers no correction", () => {
  const { unmount } = card(gate(recorded({ can_correct: false, corrected_by: "own_record", corrected_where: null }),
    { category: "farrier" }));
  expect(screen.queryByTestId("task-corrected-where-gate")).toBeNull();
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  unmount();
  card(gate(recorded({ can_correct: false, corrected_by: "medications", corrected_where: "   " }), { category: "medication" }));
  expect(screen.queryByTestId("task-corrected-where-gate")).toBeNull();
});

test("a kind of record the screen does not know shows only what can_correct says", () => {
  const { unmount } = card(gate(recorded({ can_correct: false, corrected_by: "a_later_kind" })));
  expect(screen.queryByTestId("correct-btn-gate")).toBeNull();
  expect(screen.queryByTestId("task-corrected-where-gate")).toBeNull();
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

test("a history row whose outcome has no name here is left out, never named with a stand-in word", async () => {
  api.get.mockResolvedValue({ data: { items: [
    { id: "k1", before: { outcome: "done" }, after: { outcome: "issue" }, reason: "Water was cloudy", corrected_by_name: "Manager One" },
    { id: "k2", before: { outcome: "a_later_outcome" }, after: { outcome: "issue" }, reason: "Unknown before" },
    { id: "k3", before: {}, after: { outcome: "done" }, reason: "No before" },
    { id: "k4", before: { outcome: "done" }, reason: "No after" },
  ], recorded: recorded() } });
  card(gate(recorded()));
  fireEvent.click(screen.getByTestId("correct-btn-gate"));
  const list = await screen.findByTestId("task-corrections-gate");
  expect(within(list).getAllByRole("listitem").map((li) => li.textContent))
    .toEqual(["Done to Issue: Water was cloudy (Manager One)"]);
});

test("where no history row can be named, no history list shows", async () => {
  api.get.mockResolvedValue({ data: { items: [
    { id: "k2", before: { outcome: "a_later_outcome" }, after: { outcome: "issue" }, reason: "Unknown before" },
  ], recorded: recorded() } });
  card(gate(recorded()));
  fireEvent.click(screen.getByTestId("correct-btn-gate"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/tasks/gate/outcome-corrections"));
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)));   // the history read has answered
  expect(screen.queryByTestId("task-corrections-gate")).toBeNull();
});

test("an acknowledged partial feed correction targets its saved record and leaves the issue row alone", async () => {
  const partial = gate(recorded({ completion_id: "server-partial-A", outcome: "partial" }),
    { id: "feed-a", title: "Morning feed A", category: "feed", status: "in_progress" });
  const issue = gate(recorded({ completion_id: "server-issue-B" }),
    { id: "feed-b", title: "Morning feed B", category: "feed" });
  const onPartialCorrected = jest.fn();
  const onIssueCorrected = jest.fn();
  card(partial, { onCorrected: onPartialCorrected });
  card(issue, { onCorrected: onIssueCorrected });

  const partialRow = screen.getByTestId("task-row-feed-a");
  const issueRow = screen.getByTestId("task-row-feed-b");
  expect(partialRow).toHaveTextContent("Partly done so far");
  expect(issueRow).toHaveTextContent("Recorded as an issue");
  const issueBefore = issueRow.innerHTML;

  fireEvent.click(within(partialRow).getByRole("button", { name: "Correct" }));
  fireEvent.click(within(partialRow).getByTestId("task-correct-choice-skipped-feed-a"));
  fireEvent.change(within(partialRow).getByTestId("task-correct-reason-feed-a"),
    { target: { value: "Initial partial was recorded on the wrong meal" } });
  fireEvent.click(within(partialRow).getByRole("button", { name: "Save Correction" }));

  await waitFor(() => expect(onPartialCorrected).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/tasks/feed-a/outcome-corrections", {
    client_correction_id: expect.stringMatching(/^fix-/),
    completion_id: "server-partial-A",
    outcome: "skipped",
    reason: "Initial partial was recorded on the wrong meal",
  });
  expect(onIssueCorrected).not.toHaveBeenCalled();
  expect(screen.getByTestId("task-row-feed-b").innerHTML).toBe(issueBefore);
});

test("refreshing the same feed with new progress clears the old correction before first save", async () => {
  const onCorrected = jest.fn();
  const row = id => <TaskCard
    task={gate(recorded({ completion_id: id, outcome: "partial" }),
      { id: "feed", category: "feed", status: "in_progress" })}
    horses={{}} onComplete={jest.fn()} onSkip={jest.fn()} syncStateForTask={() => null} onCorrected={onCorrected} />;
  const { rerender } = render(row("progress-A"));
  const edit = async reason => {
    fireEvent.click(screen.getByTestId("correct-btn-feed"));
    await act(async () => {});
    fireEvent.click(screen.getByTestId("task-correct-choice-skipped-feed"));
    fireEvent.change(screen.getByTestId("task-correct-reason-feed"), { target: { value: reason } });
  };
  await edit("A was skipped");
  rerender(row("progress-A"));
  expect(screen.getByTestId("task-correct-reason-feed")).toHaveValue("A was skipped");
  rerender(row("progress-B"));
  const staleSave = screen.queryByTestId("task-correct-record-feed");
  if (staleSave) await act(async () => { fireEvent.click(staleSave); });
  expect(api.post).not.toHaveBeenCalled();
  expect(onCorrected).not.toHaveBeenCalled();
  expect(staleSave).toBeNull();
  await edit("B was skipped");
  fireEvent.click(screen.getByTestId("task-correct-record-feed"));
  await waitFor(() => expect(onCorrected).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/tasks/feed/outcome-corrections", {
    client_correction_id: expect.stringMatching(/^fix-/), completion_id: "progress-B",
    reason: "B was skipped", outcome: "skipped",
  });
});
