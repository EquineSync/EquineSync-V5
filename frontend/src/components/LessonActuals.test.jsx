// FF-15-R005 screen (lead, 16 Nov 2026, behind TRAINING_FEATURES=lesson_review_screens): after a lesson,
// staff record the horse actually used and the rider's attendance beside the planned horse; a correction
// needs a reason and the earlier record stays in the history. Recording never completes or charges anything.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
    { request_id: expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/), attendance: "attended", actual_horse_id: "h1", reason: null,
      lesson_start_time: past }));  // the start the form was opened for; a lesson moved since is refused (CodeRabbit, 17 Nov)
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
  // Not "an earlier time": a lesson can move earlier too (lead's reviewer, 17 Nov).
  expect(screen.getByTestId("lesson-actuals-history-l1")).toHaveTextContent("for its time before it moved");
  expect(screen.getByTestId("lesson-actuals-history-l1")).not.toHaveTextContent("earlier");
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

// Review findings (16 Nov): a family's late cancel before the start, a cancelled lesson with a record, a stored
// time with no zone (the barn's wall clock, which this browser may not share), and history words.
const later = "2999-01-01T10:00:00Z";
const lateCancelled = { ...lesson, start_time: later, cancelled: true, cancel_late: true, attendance: "late_cancel", actual_horse_id: null,
  actuals_history: [{ attendance: "late_cancel", actual_horse_id: null, lesson_start_time: later, by_user_id: "u1", at: "2026-11-10T16:00:00Z" }] };

test("before its start, a late-cancelled lesson offers only what can be recorded then, with no horse", async () => {
  api.post.mockResolvedValue({ data: {} });
  render(<LessonActuals lesson={lateCancelled} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Recorded: Late cancellation");
  expect(screen.getByTestId("lesson-actuals-l1")).not.toHaveTextContent("horse not known");
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  const attendance = screen.getByTestId("lesson-actuals-attendance-l1");
  expect([...attendance.options].map((o) => o.value)).toEqual(["late_cancel", "not_recorded"]);
  expect(attendance).toHaveValue("late_cancel");
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toBeDisabled();
  await userEvent.selectOptions(attendance, "not_recorded");
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toBeDisabled();  // before the start, no horse either way
  await userEvent.type(screen.getByTestId("lesson-actuals-reason-l1"), "Cancelled in time after all");
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/actuals",
    expect.objectContaining({ attendance: "not_recorded", actual_horse_id: null, reason: "Cancelled in time after all" })));
});

test("before its start, a late cancel with nothing recorded yet starts on Late cancellation, not Attended", async () => {
  api.post.mockResolvedValue({ data: {} });
  render(<LessonActuals lesson={{ ...lesson, start_time: later, cancel_late: true }} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  expect(screen.getByTestId("lesson-actuals-attendance-l1")).toHaveValue("late_cancel");
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toHaveValue("");
  // What is sent, not only what the list shows: a list can't show a value it doesn't offer (mutant M14, 17 Nov).
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/lessons/l1/actuals",
    expect.objectContaining({ attendance: "late_cancel", actual_horse_id: null })));
});

test("a cancelled lesson that already has a record still shows it, so it can be corrected", () => {
  const recorded = { ...lesson, cancelled: true, attendance: "no_show", actual_horse_id: null,
    actuals_history: [{ attendance: "no_show", actual_horse_id: null, lesson_start_time: past, by_user_id: "u1", at: "2026-11-10T16:00:00Z" }] };
  render(<LessonActuals lesson={recorded} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Recorded: No-show, horse not known");
});

// Wall-clock digits built with UTC getters, so the fixture means the same on any runner (CodeRabbit, 17 Nov).
const naiveIn = (ms) => new Date(Date.now() + ms).toISOString().slice(0, 19);

test("a stored time with no zone is offered once it may have started anywhere, and the API decides", () => {
  const soon = new Date(Date.now() + 2 * 3600 * 1000);
  const { container, rerender } = render(<LessonActuals lesson={{ ...lesson, start_time: naiveIn(2 * 3600 * 1000) }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-l1")).toBeInTheDocument();  // two hours ahead in UTC is past at a UTC+14 barn
  rerender(<LessonActuals lesson={{ ...lesson, start_time: soon.toISOString() }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(container).toBeEmptyDOMElement();  // a time with its zone is judged exactly
});

test("late cancellation is offered only once the lesson has surely begun everywhere (CodeRabbit, 17 Nov)", async () => {
  // Two hours ahead in UTC: it may have begun at a UTC+14 barn, but not at a UTC-12 one, and the API would take a
  // late cancel before the start, which this screen doesn't record.
  const { rerender } = render(<LessonActuals lesson={{ ...lesson, start_time: naiveIn(2 * 3600 * 1000) }} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  expect([...screen.getByTestId("lesson-actuals-attendance-l1").options].map((o) => o.value)).toEqual(["attended", "no_show", "not_recorded"]);
  rerender(<LessonActuals lesson={{ ...lesson, start_time: naiveIn(-13 * 3600 * 1000) }} horses={horses} staff={staff} onRecorded={() => {}} />);
  // The form stays open over the move (lead's reviewer, 17 Nov), and its choices follow the new time.
  expect([...screen.getByTestId("lesson-actuals-attendance-l1").options].map((o) => o.value))
    .toEqual(["attended", "no_show", "late_cancel", "not_recorded"]);  // begun everywhere
});

test("a family's late cancel keeps Late cancellation on offer while its time may have begun but not everywhere", async () => {
  const start = naiveIn(2 * 3600 * 1000);
  const familyCancelled = { ...lesson, start_time: start, cancelled: true, cancel_late: true, attendance: "late_cancel", actual_horse_id: null,
    actuals_history: [{ attendance: "late_cancel", actual_horse_id: null, lesson_start_time: start, by_user_id: "u1", at: "2026-11-10T16:00:00Z" }] };
  render(<LessonActuals lesson={familyCancelled} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  expect(screen.getByTestId("lesson-actuals-attendance-l1")).toHaveValue("late_cancel");  // the correction path is unchanged
  expect([...screen.getByTestId("lesson-actuals-attendance-l1").options].map((o) => o.value)).toContain("late_cancel");
});

test("an open form gains Late cancellation when the lesson surely begins, with no other render (CodeRabbit, 17 Nov)", () => {
  jest.useFakeTimers();
  try {
    const now = Date.UTC(2026, 11, 1, 22, 0, 0);
    jest.setSystemTime(new Date(now));
    // Digits as UTC are 11 h 59 min ago: begun at a UTC+14 barn long since, at a UTC-12 barn in one minute.
    const naive = new Date(now - (12 * 3600 - 60) * 1000).toISOString().slice(0, 19);
    render(<LessonActuals lesson={{ ...lesson, start_time: naive }} horses={horses} staff={staff} onRecorded={() => {}} />);
    fireEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
    const values = () => [...screen.getByTestId("lesson-actuals-attendance-l1").options].map((o) => o.value);
    expect(values()).not.toContain("late_cancel");
    act(() => { jest.advanceTimersByTime(62 * 1000); });
    expect(values()).toContain("late_cancel");  // the same open form, re-rendered at the boundary
  } finally {
    jest.useRealTimers();
  }
});

test("a wait just under one timer's limit, plus its second of slack, stays within the limit (CodeRabbit, 17 Nov)", () => {
  jest.useFakeTimers();
  try {
    const limit = 2147483000;
    const now = Date.UTC(2026, 10, 20, 10, 0);
    jest.setSystemTime(new Date(now));
    const start = new Date(now + limit - 500).toISOString();  // wait < limit, but wait + 1000 > limit
    const { container } = render(<LessonActuals lesson={{ ...lesson, start_time: start }} horses={horses} staff={staff} onRecorded={() => {}} />);
    expect(container).toBeEmptyDOMElement();
    act(() => { jest.advanceTimersByTime(limit - 1000); });
    expect(container).toBeEmptyDOMElement();
    act(() => { jest.advanceTimersByTime(1000); });  // the capped timer fires at the limit, after the start
    expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Not recorded yet.");
  } finally {
    jest.useRealTimers();
  }
});

// CodeRabbit (17 Nov): a lesson that starts while the page is open, a save in flight, and a reschedule mid-edit.
test("a lesson that starts while the page is open is offered when its time comes", () => {
  jest.useFakeTimers();
  try {
    jest.setSystemTime(new Date("2026-11-20T10:00:00Z"));
    const { container } = render(<LessonActuals lesson={{ ...lesson, start_time: "2026-11-20T10:01:00Z" }} horses={horses} staff={staff} onRecorded={() => {}} />);
    expect(container).toBeEmptyDOMElement();
    act(() => { jest.advanceTimersByTime(62 * 1000); });
    expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Not recorded yet.");
  } finally {
    jest.useRealTimers();
  }
});

test("a lesson further off than one timer can wait (about 24.8 days) is still offered when its time comes", () => {
  jest.useFakeTimers();
  try {
    const day = 24 * 3600 * 1000;
    jest.setSystemTime(new Date("2026-11-20T10:00:00Z"));
    const { container } = render(<LessonActuals lesson={{ ...lesson, start_time: "2026-12-20T10:00:00Z" }} horses={horses} staff={staff} onRecorded={() => {}} />);
    expect(container).toBeEmptyDOMElement();
    act(() => { jest.advanceTimersByTime(25 * day); });  // past one timer's limit: still five days to go
    expect(container).toBeEmptyDOMElement();
    act(() => { jest.advanceTimersByTime(5 * day + 62 * 1000); });
    expect(screen.getByTestId("lesson-actuals-l1")).toHaveTextContent("Not recorded yet.");
  } finally {
    jest.useRealTimers();
  }
});

const MOVED = "This lesson's time changed since you opened this. Check the new time, then save again.";
const startChanged = { response: { status: 409, data: { detail: { code: "start_changed",
  message: "This lesson's time changed since you opened it. Review it, then record again." } } } };

test("a save refused because the lesson moved reloads it, keeps what was typed, and asks to check the new time", async () => {
  // Lead's reviewer, 17 Nov: re-sending the start the form showed made every retry refuse until a full page reload.
  api.post.mockRejectedValueOnce(startChanged).mockResolvedValueOnce({ data: {} });
  const onRecorded = jest.fn();
  const { rerender } = render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={onRecorded} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.selectOptions(screen.getByTestId("lesson-actuals-horse-l1"), "h2");
  await userEvent.type(screen.getByTestId("lesson-actuals-reason-l1"), "Comet was lame");
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(onRecorded).toHaveBeenCalledTimes(1));  // the lessons are read again
  expect(screen.getByText(MOVED)).toBeInTheDocument();
  const moved = "2026-11-10T16:00:00Z";
  rerender(<LessonActuals lesson={{ ...lesson, start_time: moved }} horses={horses} staff={staff} onRecorded={onRecorded} />);
  expect(screen.getByTestId("lesson-actuals-reason-l1")).toHaveValue("Comet was lame");  // nothing typed is lost
  expect(screen.getByTestId("lesson-actuals-horse-l1")).toHaveValue("h2");
  expect(screen.getByText(MOVED)).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(first.lesson_start_time).toBe(past);
  expect(second.lesson_start_time).toBe(moved);  // saved against the time now shown
  expect(second.request_id).not.toBe(first.request_id);  // a new time is a new record
  expect(second.actual_horse_id).toBe("h2");
});

test("after a move, a choice the list no longer offers isn't sent; the first offered one is", async () => {
  api.post.mockResolvedValue({ data: {} });
  const { rerender } = render(<LessonActuals lesson={{ ...lesson, start_time: naiveIn(-13 * 3600 * 1000) }} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.selectOptions(screen.getByTestId("lesson-actuals-attendance-l1"), "late_cancel");
  // Moved to two hours ahead (UTC): it may have begun somewhere, but not everywhere, so Late cancellation goes.
  rerender(<LessonActuals lesson={{ ...lesson, start_time: naiveIn(2 * 3600 * 1000) }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-attendance-l1")).toHaveValue("attended");
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].attendance).toBe("attended");
});

test("a reschedule during a save keeps the form shut to edits until the save ends", async () => {
  let fail;
  api.post.mockReturnValue(new Promise((resolve, reject) => { fail = reject; }));
  const onRecorded = jest.fn();
  const { rerender } = render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={onRecorded} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  rerender(<LessonActuals lesson={{ ...lesson, start_time: "2026-11-11T15:00:00Z" }} horses={horses} staff={staff} onRecorded={onRecorded} />);
  expect(screen.getByTestId("lesson-actuals-reason-l1")).toBeDisabled();  // the request in flight carries these values
  await act(async () => { fail(startChanged); });
  expect(screen.getByTestId("lesson-actuals-reason-l1")).toBeEnabled();
  expect(screen.getByText(MOVED)).toBeInTheDocument();
});

test("while a save is in flight the form can't be changed or closed", async () => {
  let finish;
  api.post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  for (const id of ["attendance", "horse", "reason", "cancel"]) {
    expect(screen.getByTestId(`lesson-actuals-${id}-l1`)).toBeDisabled();
  }
  await act(async () => { finish({ data: {} }); });
});

test("a reschedule while the form is open keeps it, says so, and nothing is saved until Save is chosen again", async () => {
  const { rerender } = render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  expect(screen.queryByText(MOVED)).toBeNull();
  rerender(<LessonActuals lesson={{ ...lesson, start_time: "2026-11-11T15:00:00Z" }} horses={horses} staff={staff} onRecorded={() => {}} />);
  expect(screen.getByTestId("lesson-actuals-save-l1")).toBeInTheDocument();
  expect(screen.getByText(MOVED)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a save with no clear answer doesn't say nothing was recorded, since it may have landed", async () => {
  api.post.mockRejectedValueOnce(new Error("network")).mockRejectedValueOnce({ response: { status: 502, data: {} } });
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  for (let i = 0; i < 2; i += 1) {
    await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
    expect(await screen.findByTestId("lesson-actuals-error-l1")).toHaveTextContent(
      "We couldn't confirm this was saved. Check the lesson, then try again if needed.");
  }
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second.request_id).toBe(first.request_id);  // a retry replays, so it can't record twice
});

test("a history entry by someone not in the staff list never says staff", () => {
  const history = [{ at: "2026-11-10T16:00:00Z", by_user_id: "family-1", attendance: "late_cancel", actual_horse_id: null,
    lesson_start_time: past }];
  render(<LessonActuals lesson={{ ...lesson, actuals_history: history, attendance: "late_cancel" }} horses={horses} staff={[]} onRecorded={() => {}} />);
  const shown = screen.getByTestId("lesson-actuals-history-l1");
  expect(shown).toHaveTextContent("Someone at the barn");
  expect(shown.textContent).not.toMatch(/staff/i);
});

test("the server's refusal is shown as returned", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "not_yet", message: "This lesson has not started yet, so nothing actual is known." } } } });
  render(<LessonActuals lesson={lesson} horses={horses} staff={staff} onRecorded={() => {}} />);
  await userEvent.click(screen.getByTestId("lesson-actuals-open-l1"));
  await userEvent.click(screen.getByTestId("lesson-actuals-save-l1"));
  expect(await screen.findByTestId("lesson-actuals-error-l1")).toHaveTextContent("This lesson has not started yet, so nothing actual is known.");
});
