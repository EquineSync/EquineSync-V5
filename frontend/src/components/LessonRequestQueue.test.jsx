import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonRequestQueue, { REQUEST_TIME } from "./LessonRequestQueue";
import { barnTime } from "../lib/barnTime";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r1", full_name: "Ada" }];
const horses = [{ id: "h1", name: "Pepper" }];
const row = { id: "q1", version: 3, kind: "opening", status: "pending", rider_id: "r1", start_time: "2026-11-10T10:00:00+00:00",
  duration_min: 45, trainer_name: "Tess", outside_limits: false, note: "Can we work on canter?" };
let waiting;

function serve() {
  api.get.mockImplementation(() => Promise.resolve({ data: { requests: waiting } }));
}

async function showQueue(props = {}) {
  const onBooked = jest.fn();
  render(<LessonRequestQueue riders={riders} horses={horses} onBooked={onBooked} {...props} />);
  await screen.findByRole("heading", { name: "Lesson Requests" });
  return onBooked;
}

beforeEach(() => {
  jest.clearAllMocks();
  waiting = [row];
  serve();
});

test("it asks only for waiting requests and names the rider, the length and the family's note", async () => {
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  expect(within(item).getByText(/Ada · 45 minutes with Tess/)).toBeInTheDocument();
  expect(within(item).getByText("“Can we work on canter?”")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/lesson-booking-requests", expect.objectContaining({ params: { status: "pending" } }));
});

test("approving books with the chosen horse and focus, the version read, and refreshes the schedule", async () => {
  api.post.mockResolvedValue({ data: {} });
  const onBooked = await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  await userEvent.selectOptions(within(item).getByLabelText("Horse"), "h1");
  await userEvent.type(within(item).getByLabelText("Focus (optional)"), "  Canter  ");
  waiting = [];
  await userEvent.click(within(item).getByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(onBooked).toHaveBeenCalledTimes(1));
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/lesson-booking-requests/q1/decision");
  expect(body).toMatchObject({ decision: "approve", version: 3, lesson: { horse_id: "h1", focus: "Canter" } });
  expect(body.request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/); // the shape the server takes
  expect(await screen.findByRole("status")).toHaveTextContent("Booked. It's on the schedule.");
  expect(await screen.findByText("No requests are waiting.")).toBeInTheDocument();
});

test("the family's horse is the default, it's named, and approving sends none so the server books it", async () => {
  api.post.mockResolvedValue({ data: {} });
  waiting = [{ ...row, horse_id: "h1", horse_name: "Pepper" }];
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  expect(within(item).getByLabelText("Horse")).toHaveDisplayValue("The family's choice: Pepper");
  await userEvent.click(within(item).getByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].lesson).toEqual({});
});

test("a trainer can book no horse where the family chose one", async () => {
  api.post.mockResolvedValue({ data: {} });
  waiting = [{ ...row, horse_id: "h1", horse_name: "Pepper" }];
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  await userEvent.selectOptions(within(item).getByLabelText("Horse"), "No horse");
  await userEvent.click(within(item).getByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].lesson).toEqual({ horse_id: null });
});

test("an unknown overlap on a booking is said", async () => {
  api.post.mockResolvedValue({ data: { overlaps: [{ subject: "trainer", state: "unknown" }] } });
  await showQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Some bookings for the trainer at this time couldn't be checked");
});

test("a refusal reloads the queue", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "request_settled", message: "Already answered." } } } });
  await showQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
  await screen.findByRole("alert");
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

test("a retry after no answer resends what was sent, whatever was edited meanwhile", async () => {
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  api.post.mockResolvedValueOnce({ data: {} });
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  await userEvent.click(within(item).getByRole("button", { name: "Approve and Book" }));
  await screen.findByRole("alert");
  await userEvent.type(within(item).getByLabelText("Focus (optional)"), "Edited after");
  await userEvent.click(within(item).getByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toEqual(api.post.mock.calls[0][1]);
});

test("approving with nothing chosen sends no horse or focus", async () => {
  api.post.mockResolvedValue({ data: {} });
  await showQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].lesson).toEqual({});
});

test("declining needs a reason, which goes with the decision", async () => {
  api.post.mockResolvedValue({ data: {} });
  const onBooked = await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  const decline = within(item).getByRole("button", { name: "Decline" });
  expect(decline).toBeDisabled();
  await userEvent.type(within(item).getByLabelText(/Reason, if you decline/), "I'm away that week");
  await userEvent.click(decline);
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1]).toMatchObject({ decision: "decline", reason: "I'm away that week", version: 3 });
  expect(onBooked).not.toHaveBeenCalled();
});

test("a refusal is shown in the server's words and a new try is a new request", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "trainer_busy", message: "The trainer already has a lesson at this time. Choose another time or decline." } } } });
  api.post.mockResolvedValueOnce({ data: {} });
  await showQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("already has a lesson at this time");
  await userEvent.click(screen.getByRole("button", { name: "Approve and Book" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});

test.each([["no answer", new Error("Network Error")], ["a server error", { response: { status: 502, data: {} } }]])(
  "%s keeps the request id, so a retry can't book twice", async (_name, failure) => {
    api.post.mockRejectedValueOnce(failure);
    api.post.mockResolvedValueOnce({ data: {} });
    await showQueue();
    await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("it will not be done twice");
    await userEvent.click(screen.getByRole("button", { name: "Approve and Book" }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
  });

test.each([403, 404])("a %s means this isn't theirs to answer or requests are off, so nothing shows", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  const { container } = render(<LessonRequestQueue riders={riders} horses={horses} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

test("a failed load says so and can try again", async () => {
  api.get.mockRejectedValueOnce(new Error("Network Error"));
  await showQueue();
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  await userEvent.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByTestId("lesson-request-q1")).toBeInTheDocument();
});

test("an extra lesson and one outside the usual window say so", async () => {
  waiting = [{ ...row, kind: "extra", outside_limits: true, note: null }];
  await showQueue();
  expect(await screen.findByText("An extra lesson, outside a published time.")).toBeInTheDocument();
  expect(screen.getByText(/outside the usual booking window/)).toBeInTheDocument();
});

test("every colour class it uses is one the theme defines, so each one emits CSS", () => {
  const fs = jest.requireActual("fs");
  const path = jest.requireActual("path");
  const defined = new Set(Object.keys(jest.requireActual("../../tailwind.config.js").theme.extend.colors.equine));
  const source = fs.readFileSync(path.join(__dirname, "LessonRequestQueue.jsx"), "utf8");
  const used = [...source.matchAll(/(?:text|border|bg)-equine-([A-Za-z]+)/g)].map((match) => match[1]);
  expect(used.length).toBeGreaterThan(0);
  expect(used.filter((token) => !defined.has(token))).toEqual([]);
});

test("a refusal is in the readable colour, not amber", async () => {
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "No" } } } });
  await showQueue();
  await userEvent.click(await screen.findByRole("button", { name: "Approve and Book" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveClass("text-equine-clay");
  expect(alert).not.toHaveClass("text-equine-amber");
});

test("a move request names the lesson's time it moves from, and approving moves it with no lesson details (FF-15-R008 A2a)", async () => {
  waiting = [{ ...row, kind: "reschedule", move_lesson_id: "l1", lesson_start_time: "2026-11-08T15:00:00", moving_from: "2026-11-08T15:00:00-07:00" }];
  api.post.mockResolvedValue({ data: {} });
  const onBooked = await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  expect(item).toHaveTextContent(`Move Ada's lesson from ${barnTime("2026-11-08T15:00:00-07:00", undefined, REQUEST_TIME)} to:`);
  expect(within(item).queryByLabelText("Horse")).not.toBeInTheDocument();  // the lesson keeps its own horse and focus
  expect(within(item).queryByLabelText("Focus (optional)")).not.toBeInTheDocument();
  expect(within(item).queryByRole("button", { name: "Approve and Book" })).not.toBeInTheDocument();
  waiting = [];
  await userEvent.click(within(item).getByRole("button", { name: "Approve the Move" }));
  await waitFor(() => expect(onBooked).toHaveBeenCalledTimes(1));
  const [, body] = api.post.mock.calls[0];
  expect(body).toEqual({ request_id: expect.any(String), version: 3, decision: "approve" });
  expect(await screen.findByRole("status")).toHaveTextContent("Moved. The lesson is at the new time.");
});

// Screen-truth follow-up (lead's reviewer, 17 Nov).
test("a move says when it changes the lesson's length", async () => {
  waiting = [{ ...row, kind: "reschedule", move_lesson_id: "l1", moving_from: "2026-11-08T15:00:00-07:00", duration_min: 45,
               lesson_duration_min: 60, lesson_state: "scheduled" }];
  await showQueue();
  expect(await screen.findByTestId("lesson-request-q1")).toHaveTextContent("The lesson becomes 45 minutes (it's 60 now).");
});

test.each([["cancelled", "This lesson was cancelled since the request."], ["moved", "This lesson changed since the request."]])(
  "a move whose lesson is now %s asks for a decline and offers no approval", async (state, words) => {
    waiting = [{ ...row, kind: "reschedule", move_lesson_id: "l1", moving_from: "2026-11-08T15:00:00-07:00", lesson_state: state }];
    await showQueue();
    const item = await screen.findByTestId("lesson-request-q1");
    expect(item).toHaveTextContent(`${words} Decline it with a reason.`);
    expect(within(item).queryByRole("button", { name: "Approve the Move" })).toBeNull();
    expect(within(item).getByRole("button", { name: "Decline" })).toBeInTheDocument();
  });

test("a move approved with times that couldn't be checked says so", async () => {
  waiting = [{ ...row, kind: "reschedule", move_lesson_id: "l1", moving_from: "2026-11-08T15:00:00-07:00", lesson_state: "scheduled" }];
  api.post.mockResolvedValue({ data: { status: "approved", conflict_warnings: ["participant_availability_unknown"] } });
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  waiting = [];
  await userEvent.click(within(item).getByRole("button", { name: "Approve the Move" }));
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Moved. The lesson is at the new time. Some bookings at that time couldn't be checked, so look at the schedule.");
});

test("the time names its zone, wherever the screen is", async () => {
  await showQueue();
  const item = await screen.findByTestId("lesson-request-q1");
  const zoneName = (style) => new Intl.DateTimeFormat([], { ...REQUEST_TIME, timeZoneName: style }).formatToParts(new Date(row.start_time))
    .find((part) => part.type === "timeZoneName")?.value;
  const zone = zoneName("shortGeneric") || zoneName("short"); // as barnTime picks it
  expect(zone).toBeTruthy();
  const shown = within(item).getByText(barnTime(row.start_time, undefined, REQUEST_TIME));
  expect(shown.textContent).toContain(zone);
});

test("the assigned trainer sees the estimate for each request before approval", async () => {
  const available = { status: "available", remaining_quarters: 8, required_quarters: 4 };
  const exhausted = { status: "exhausted", remaining_quarters: 0, required_quarters: 4 };
  const requests = [
    { ...row, id: "march-5", allowance_preview: available },
    { ...row, id: "march-6", allowance_preview: exhausted },
    { ...row, id: "partial", allowance_preview: { ...exhausted, remaining_quarters: 2 } },
    { ...row, id: "unknown", allowance_preview: { status: "unavailable" } },
    { ...row, id: "omitted" },
  ];
  api.get.mockResolvedValueOnce({ data: { requests, show_allowance_estimates: true } });
  await showQueue();
  const first = await screen.findByTestId("lesson-request-march-5");
  expect(first).toHaveTextContent("Estimated allowance coverage");
  expect(first).toHaveTextContent("Available for this request. 2 units left. 1 unit needed.");
  expect(within(first).getByRole("button", { name: "Approve and Book" })).toBeEnabled();
  expect(screen.getByTestId("lesson-request-march-6")).toHaveTextContent("Insufficient for this request. 0 units left. 1 unit needed.");
  expect(screen.getByTestId("lesson-request-partial")).toHaveTextContent("Insufficient for this request. 0.5 units left. 1 unit needed.");
  expect(screen.getByTestId("lesson-request-unknown")).toHaveTextContent("Allowance estimate unavailable.");
  expect(screen.getByTestId("lesson-request-omitted")).not.toHaveTextContent(/allowance/i);
  expect(api.post).not.toHaveBeenCalled();
});

test("an existing preview stays hidden when the display switch is off", async () => {
  waiting = [{ ...row, allowance_preview: { status: "available", remaining_quarters: 8, required_quarters: 4 } }];
  await showQueue();
  expect(await screen.findByTestId("lesson-request-q1")).not.toHaveTextContent(/allowance/i);
});
