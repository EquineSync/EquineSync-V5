// FF-15-R008 A2a: "Ask to move it" (lead, 17 Nov 2026; behind TRAINING_FEATURES=lesson_series_scope).
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonMove from "./LessonMove";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const HOUR = 60 * 60 * 1000;
const inHours = (hours) => new Date(Date.now() + hours * HOUR).toISOString();
const lesson = (hours, extra = {}) => ({ id: "lesson-1", status: "scheduled", start_time: inHours(hours), ...extra });
const config = { _expectedUser: "u1" };
const TIMES = [
  { opening_id: "op1", date: "2026-11-20", start_time: "2026-11-20T10:00:00-07:00", duration_min: 45, trainer_name: "Kim" },
  { opening_id: "op1", date: "2026-11-27", start_time: "2026-11-27T10:00:00-07:00", duration_min: 45, trainer_name: "Kim" },
];
const show = (row = lesson(72), onChanged = jest.fn()) => {
  render(<LessonMove lesson={row} riderId="r1" zone="America/Denver" requestConfig={config} onChanged={onChanged} />);
  return onChanged;
};
const open = () => userEvent.click(screen.getByRole("button", { name: "Ask to move it" }));
const choose = (index) => userEvent.click(screen.getAllByRole("radio")[index]);
const send = () => userEvent.click(screen.getByRole("button", { name: "Send the request" }));

beforeEach(() => {
  api.get.mockReset(); api.post.mockReset();
  api.get.mockResolvedValue({ data: { lesson_id: "lesson-1", replacements: TIMES } });
});

test("nothing is read or sent until the person opens it, then the trainer's open times show on the barn's clock", async () => {
  show();
  expect(api.get).not.toHaveBeenCalled();
  await open();
  expect(api.get).toHaveBeenCalledWith("/my-lessons/lesson-1/replacements", config);
  expect(await screen.findAllByRole("radio")).toHaveLength(2);
  expect(screen.getAllByRole("radio")[0].closest("label")).toHaveTextContent("Nov 20");
  expect(screen.getAllByRole("radio")[0].closest("label")).toHaveTextContent("10:00");
  expect(screen.getAllByRole("radio")[0].closest("label")).toHaveTextContent("45 minutes");
  expect(api.post).not.toHaveBeenCalled();
});

test("the words say it stays booked, isn't a late cancel, and moves this lesson only; never a credit or charge", async () => {
  show(lesson(5));  // under 24 hours: asking to move is still not a late cancel (lead, 17 Nov)
  await open();
  await screen.findAllByRole("radio");
  expect(screen.getByText("Your lesson stays booked until your trainer confirms the new time. If they decline, it stays as it is.")).toBeInTheDocument();
  expect(screen.getByText("Asking to move isn't a cancellation, so it's never a late cancel.")).toBeInTheDocument();
  expect(screen.getByText("This moves this lesson only.")).toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/credit|charge|fee|refund/i);
});

test("sending asks to move this lesson to the chosen time, for its rider", async () => {
  api.post.mockResolvedValue({ data: { id: "req-1", status: "pending" } });
  const onChanged = show();
  await open();
  await screen.findAllByRole("radio");
  expect(screen.getByRole("button", { name: "Send the request" })).toBeDisabled();
  await choose(1);
  await send();
  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  const [url, body, sentConfig] = api.post.mock.calls[0];
  expect(url).toBe("/my-lessons/booking-requests");
  expect(body).toEqual({ request_id: expect.any(String), kind: "reschedule", lesson_id: "lesson-1", opening_id: "op1",
    date: "2026-11-27", rider_id: "r1" });
  expect(sentConfig).toBe(config);
});

test("with no open times it says so and offers nothing to send", async () => {
  api.get.mockResolvedValue({ data: { lesson_id: "lesson-1", replacements: [] } });
  show();
  await open();
  expect(await screen.findByText("Your trainer has no open times for this rider coming up. Ask your trainer about another time.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Send the request" })).not.toBeInTheDocument();
});

test("a move already waiting is named in words", async () => {
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: { code: "already_requested", message: "This rider already has a request waiting for that time." } } } });
  const onChanged = show();
  await open();
  await screen.findAllByRole("radio");
  await choose(0);
  await send();
  expect(await screen.findByRole("alert")).toHaveTextContent("A request to move this lesson is already waiting for your trainer.");
  expect(onChanged).not.toHaveBeenCalled();
});

test("an unclear failure tries again with the same request id; a refusal starts afresh", async () => {
  api.post.mockRejectedValueOnce(new Error("network"))
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "time_taken", message: "That time is no longer open." } } } })
    .mockResolvedValueOnce({ data: { id: "req-1" } });
  show();
  await open();
  await screen.findAllByRole("radio");
  await choose(0);
  await send();
  expect(await screen.findByRole("alert")).toHaveTextContent("This may not have gone through. Try again.");
  await send();
  expect(await screen.findByRole("alert")).toHaveTextContent("That time is no longer open.");
  await send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(3));
  const ids = api.post.mock.calls.map(([, body]) => body.request_id);
  expect(ids[1]).toBe(ids[0]);
  expect(ids[2]).not.toBe(ids[1]);
});

test("choosing another time after an unclear failure is a new request, not a resend of the first", async () => {
  // Independent review, 17 Nov: the same id with another time is refused as a reused request id.
  api.post.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({ data: { id: "req-2" } });
  show();
  await open();
  await screen.findAllByRole("radio");
  await choose(0);
  await send();
  expect(await screen.findByRole("alert")).toHaveTextContent("This may not have gone through. Try again.");
  await choose(1);
  await send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map(([, body]) => body);
  expect(second.date).toBe("2026-11-27");
  expect(second.request_id).not.toBe(first.request_id);
});

test("a reply that arrives after the picker closes, or after a newer read, is set aside", async () => {
  // CodeRabbit, 17 Nov: a late reply reopened a closed picker, and an older list could replace a newer one under the
  // chosen index.
  const replies = [];
  api.get.mockImplementation(() => new Promise((resolve) => replies.push(resolve)));
  show();
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Keep it as it is" }));
  await act(async () => { replies[0]({ data: { lesson_id: "lesson-1", replacements: TIMES } }); });
  expect(screen.queryByRole("radio")).toBeNull();
  expect(screen.getByRole("button", { name: "Ask to move it" })).toBeInTheDocument();
  // An older read answering after a newer one: open, close, open again, then the replies arrive newest first.
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Keep it as it is" }));
  await open();
  await act(async () => { replies[2]({ data: { lesson_id: "lesson-1", replacements: [TIMES[1]] } }); });
  expect(screen.getAllByRole("radio")).toHaveLength(1);
  await act(async () => { replies[1]({ data: { lesson_id: "lesson-1", replacements: TIMES } }); });
  expect(screen.getAllByRole("radio")).toHaveLength(1);  // the newer list stands
});

// Screen-truth follow-up (lead's reviewer, 17 Nov).
test("a lesson with a move waiting says so instead of offering another", () => {
  render(<LessonMove lesson={lesson(72, { move_waiting: { request_id: "q1", start_time: "2026-11-20T10:00:00-07:00", trainer_name: "Kim" } })}
    riderId="r1" zone="America/Denver" requestConfig={config} onChanged={jest.fn()} />);
  expect(screen.queryByRole("button", { name: "Ask to move it" })).toBeNull();
  const said = screen.getByTestId("lesson-move-waiting-lesson-1");
  expect(said).toHaveTextContent("A move to");
  expect(said).toHaveTextContent("Nov 20");
  expect(said).toHaveTextContent("is waiting for Kim. Your lesson stays booked until they confirm it.");
});

test("sending says it went, before the page reads the lessons again", async () => {
  let finish;
  api.post.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
  const onChanged = show();
  await open();
  await screen.findAllByRole("radio");
  await choose(0);
  await send();
  await act(async () => { finish({ data: { id: "req-1", status: "pending" } }); });
  expect(screen.getByRole("status")).toHaveTextContent("Sent to your trainer. Your lesson stays booked until they confirm the new time.");
  expect(onChanged).toHaveBeenCalled();
});

test("once the waiting move ends, the lesson offers a move again (CodeRabbit, 17 Nov)", async () => {
  api.post.mockResolvedValue({ data: { id: "req-1", status: "pending" } });
  const row = lesson(72);
  const { rerender } = render(<LessonMove lesson={row} riderId="r1" zone="America/Denver" requestConfig={config} onChanged={jest.fn()} />);
  await open();
  await screen.findAllByRole("radio");
  await choose(0);
  await send();
  expect(await screen.findByRole("status")).toHaveTextContent("Sent to your trainer.");
  const waiting = { request_id: "req-1", start_time: "2026-11-20T10:00:00-07:00", trainer_name: "Kim" };
  rerender(<LessonMove lesson={{ ...row, move_waiting: waiting }} riderId="r1" zone="America/Denver" requestConfig={config} onChanged={jest.fn()} />);
  expect(screen.getByTestId("lesson-move-waiting-lesson-1")).toBeInTheDocument();
  rerender(<LessonMove lesson={{ ...row, move_waiting: null }} riderId="r1" zone="America/Denver" requestConfig={config} onChanged={jest.fn()} />);
  expect(screen.getByRole("button", { name: "Ask to move it" })).toBeInTheDocument();  // declined: no stale "Sent"
  // And it works again (CodeRabbit, 17 Nov): nothing is left disabled from the first send.
  await open();
  await screen.findAllByRole("radio");
  expect(screen.getAllByRole("radio")[1]).toBeEnabled();
  await choose(1);
  await send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].date).toBe("2026-11-27");
});

test("a refusal to list open times says why, and offers no retry that can't succeed", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "lesson_started", message: "This lesson has already started, so ask your trainer about it." } } } });
  show();
  await open();
  expect(await screen.findByRole("alert")).toHaveTextContent("This lesson has already started, so ask your trainer about it.");
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("a time that changes the lesson's length says so", async () => {
  render(<LessonMove lesson={lesson(72, { duration_min: 60 })} riderId="r1" zone="America/Denver" requestConfig={config} onChanged={jest.fn()} />);
  await open();
  const [first] = await screen.findAllByRole("radio");
  expect(first.closest("label")).toHaveTextContent("45 minutes (your lesson is 60 now)");
});

test("open times that can't be read say so, and can be read again", async () => {
  api.get.mockRejectedValueOnce(new Error("network"));
  show();
  await open();
  expect(await screen.findByRole("alert")).toHaveTextContent("Open times couldn't be loaded.");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findAllByRole("radio")).toHaveLength(2);
});

test("a lesson that has started, is cancelled or has no readable time offers no move", () => {
  const { container } = render(<>
    <LessonMove lesson={lesson(-1)} riderId="r1" requestConfig={config} onChanged={jest.fn()} />
    <LessonMove lesson={lesson(72, { status: "cancelled" })} riderId="r1" requestConfig={config} onChanged={jest.fn()} />
    <LessonMove lesson={lesson(72, { start_time: "2026-11-20" })} riderId="r1" requestConfig={config} onChanged={jest.fn()} />
  </>);
  expect(container).toBeEmptyDOMElement();
});
