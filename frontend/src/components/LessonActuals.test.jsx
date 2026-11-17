// FF-15-R005 screen (lead, 16 Nov 2026, behind TRAINING_FEATURES=lesson_review_screens): after a lesson,
// staff record the horse actually used and the rider's attendance beside the planned horse; a correction
// needs a reason and the earlier record stays in the history. Recording never completes or charges anything.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

import { api } from "../lib/api";
import LessonActuals from "./LessonActuals";

const past = "2026-11-10T15:00:00Z";
const horses = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Apple" }];
const staff = [{ id: "u1", full_name: "Taylor Trainer", role: "trainer" }];  // the staff directory's shape
const lesson = { id: "l1", start_time: past, horse_id: "h1", rider_name: "Riley" };

beforeEach(() => { api.post.mockReset(); });

test("a lesson that has started with nothing recorded offers to record it, the planned horse first", async () => {
  const onRecorded = jest.fn();
  api.post.mockResolvedValue({ data: { id: "l1", attendance: "attended", actual_horse_id: "h1" } });
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={onRecorded} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Planned horse: Comet");
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Not recorded yet.");
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toHaveValue("h1");
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/actuals",
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/), attendance: "attended", actual_horse_id: "h1", reason: null }));
  await waitFor(() => expect(onRecorded).toHaveBeenCalled());
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Recording what happened never completes the lesson or uses a credit.");
});

test("a correction needs a reason, and the earlier record stays in the history", async () => {
  const recorded = { ...lesson, attendance: "attended", actual_horse_id: "h1",
    actuals_history: [{ attendance: "attended", actual_horse_id: "h1", reason: null, previous: null, lesson_start_time: past, by_user_id: "u1", at: "2026-11-10T16:00:00Z" }] };
  api.post.mockResolvedValue({ data: {} });
  render(<LessonActuals lesson={recorded} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Recorded: Attended on Comet");
  expect(screen.getByTestId("lesson-actuals-history-l1")).toHaveTextContent("Taylor Trainer: Attended on Comet");
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.selectOptions(screen.getByTestId("lesson-actuals-attendance-l1"), "no_show");
  await userEvent.selectOptions(screen.getByTestId("lesson-actuals-horse-l1"), "");
  expect(screen.getByTestId("lesson-actuals-save-l1")).toBeDisabled();
  await userEvent.type(screen.getByTestId("lesson-actuals-reason-l1"), "Rider was ill");
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/actuals",
    expect.objectContaining({ attendance: "no_show", actual_horse_id: null, reason: "Rider was ill" })));
});

test("a record from before a reschedule is history, not the current record", () => {
  const moved = { ...lesson, start_time: "2026-11-12T15:00:00Z", attendance: "attended", actual_horse_id: "h1",
    actuals_history: [{ attendance: "attended", actual_horse_id: "h1", lesson_start_time: past, by_user_id: "u1", at: "2026-11-10T16:00:00Z" }] };
  render(<LessonActuals lesson={moved} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Not recorded yet.");
  expect(screen.getByTestId("lesson-actuals-history-l1")).toHaveTextContent("for an earlier time");
});

test("a late cancellation records no horse", async () => {
  api.post.mockResolvedValue({ data: {} });
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.selectOptions(screen.getByTestId("lesson-actuals-attendance-l1"), "late_cancel");
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toBeDisabled();
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/actuals",
    expect.objectContaining({ attendance: "late_cancel", actual_horse_id: null })));
});

test("a lesson that has not started offers nothing, and nor does a cancelled one", () => {
  const { container, rerender } = render(<LessonActuals lesson={{ ...lesson, start_time: "2999-01-01T10:00:00Z" }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<LessonActuals lesson={{ ...lesson, cancelled: true }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(container).toBeEmptyDOMElement();
});

test("the server's refusal is shown as returned", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "not_yet", message: "This lesson has not started yet, so nothing actual is known." } } } });
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  expect(await screen.findByTestId("lesson-actuals-error-l1")).toHaveTextContent("This lesson has not started yet, so nothing actual is known.");
});
