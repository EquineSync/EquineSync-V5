import React from "react";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonRequestsPanel from "./LessonRequestsPanel";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));

const riders = [{ id: "r1", name: "Ada" }, { id: "r2", name: "Bea" }];
const open = { opening_id: "o1", date: "2026-11-10", start_time: "2026-11-10T10:00:00-07:00", duration_min: 45, trainer_name: "Tess", standing_for_rider_id: null, for_rider_ids: ["r1"] };
const both = { ...open, opening_id: "o2", for_rider_ids: ["r1", "r2"] };
const standing = { ...open, opening_id: "o3", standing_for_rider_id: "r2", for_rider_ids: ["r2"] };
const pending = { id: "q1", version: 1, status: "pending", rider_id: "r1", start_time: open.start_time, trainer_name: "Tess", outside_limits: true };
let times, requests;

function serve() {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("find-a-time")
    ? { times, note: "ignored here" } : { requests, note: "A request is not a booking." } }));
}

async function openPanel() {
  const user = userEvent.setup();
  render(<LessonRequestsPanel riders={riders} />);
  expect(api.get).not.toHaveBeenCalled();                         // nothing loads until the panel opens
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your Requests");
  return user;
}

async function openPanelAgain() {
  const user = userEvent.setup();
  const { container } = render(<LessonRequestsPanel riders={riders} />);
  await user.click(within(container).getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your Requests");
}

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u1", barn_id: "barn-a", role: "parent" };
  times = [open]; requests = [];
  serve();
});

test("a family sees open times, and that a request is not a booking", async () => {
  await openPanel();
  expect(screen.getByText("A request is not a booking.")).toBeInTheDocument();
  expect(screen.getByText("45 minutes with Tess")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Ask for This Time for Ada" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /book/i })).not.toBeInTheDocument();
});

test("asking sends one request for the time and rider, and the list refreshes", async () => {
  const user = await openPanel();
  api.post.mockResolvedValue({ data: {} });
  requests = [pending];
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await screen.findByText(/isn't booked until they confirm/);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/my-lessons/booking-requests");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(body).toEqual({ request_id: expect.any(String), kind: "opening", opening_id: "o1", date: "2026-11-10", rider_id: "r1" });
  expect(screen.getByText("Waiting for the trainer")).toBeInTheDocument();
  expect(screen.getByText(/outside the trainer's usual booking window/)).toBeInTheDocument();
});

test("with two riders the family chooses which one", async () => {
  times = [both];
  const user = await openPanel();
  await user.selectOptions(screen.getByLabelText("Rider"), "r2");
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for This Time" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rider_id).toBe("r2");
});

test("a standing time is shown as theirs, with nothing to ask", async () => {
  times = [standing];
  await openPanel();
  expect(screen.getByText("Your Standing Times")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Ask for This Time/ })).not.toBeInTheDocument();
  expect(screen.getByText(/No open lesson times/)).toBeInTheDocument();
});

test("a refusal shows the server's reason and the next try is a new request", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "time_taken", message: "That time is no longer open." } } } });
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That time is no longer open.");
  const first = api.post.mock.calls[0][1].request_id;
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(first);
});

test("a lost reply retries with the same request id, so it is never asked twice", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("it will not be sent twice");
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).toBe(api.post.mock.calls[0][1].request_id);
});

test("a pending request can be withdrawn with its version; an answered one cannot", async () => {
  requests = [pending, { ...pending, id: "q2", status: "declined", decision_reason: "Away that week", outside_limits: false }];
  const user = await openPanel();
  expect(screen.getByText("Away that week")).toBeInTheDocument();
  const rows = screen.getAllByRole("listitem").filter((row) => within(row).queryByText(/Declined|Waiting/));
  expect(within(rows[1]).queryByRole("button")).not.toBeInTheDocument();
  api.post.mockResolvedValue({ data: {} });
  await user.click(within(rows[0]).getByRole("button", { name: "Withdraw Request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][0]).toBe("/my-lessons/booking-requests/q1/withdraw");
  expect(api.post.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 1 });
});

test.each([["America/Chicago", /4:00\sAM CT/], ["America/New_York", /5:00\sAM ET/]])("the same instant reads on the barn's clock, zone named, in %s", async (zone, hour) => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("find-a-time")
    ? { times: [{ ...open, start_time: "2026-11-10T10:00:00+00:00" }], barn_timezone: zone } : { requests: [] } }));
  await openPanel();
  expect(screen.getByText(hour)).toBeInTheDocument();
});

test("a request that landed ends its attempt, so asking again after it is answered is a new request", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await screen.findByRole("alert");
  const lost = api.post.mock.calls[0][1].request_id;
  requests = [{ ...pending, opening_id: "o1", date: "2026-11-10", status: "declined", outside_limits: false }];
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Declined");
  api.post.mockResolvedValue({ data: { status: "pending" } });
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(lost);
});

test.each([
  ["answers", (reply) => reply.resolve({ data: reply.url.includes("find-a-time") ? { times: [] } : { requests: [pending] } })],
  ["fails", (reply) => reply.reject(new Error("Network Error"))],
])("an older load that %s last cannot replace the newest", async (_, settle) => {
  const replies = [];
  api.get.mockImplementation((url) => new Promise((resolve, reject) => replies.push({ url, resolve, reject })));
  const user = userEvent.setup();
  render(<LessonRequestsPanel riders={riders} />);
  const button = screen.getByRole("button", { name: "Find a lesson time" });
  await user.click(button);
  await user.click(button);
  await user.click(button);
  expect(replies).toHaveLength(4);
  await act(async () => { replies[2].resolve({ data: { times } }); replies[3].resolve({ data: { requests: [] } }); });
  await waitFor(() => expect(replies).toHaveLength(5));               // the newest load reads its time's lesson horses too
  await act(async () => { replies[4].resolve({ data: { enabled: false, horses: [] } }); });
  expect(await screen.findByText("No lesson requests yet.")).toBeInTheDocument();
  await act(async () => { settle(replies[0]); settle(replies[1]); });
  expect(screen.getByText("No lesson requests yet.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("reopening the panel clears an old notice", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  await screen.findByRole("alert");
  const button = screen.getByRole("button", { name: "Find a lesson time" });
  await user.click(button);
  await user.click(button);
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
});

test("a reply carrying a settled request is not reported as sent", async () => {
  const user = await openPanel();
  api.post.mockResolvedValue({ data: { status: "declined" } });
  await user.click(screen.getByRole("button", { name: "Ask for This Time for Ada" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("already answered");
  expect(screen.queryByText(/isn't booked until/)).not.toBeInTheDocument();
});

test("a move request reads as a move from the lesson's time, which stays booked meanwhile (FF-15-R008 A2a)", async () => {
  requests = [{ ...pending, kind: "reschedule", outside_limits: false, move_lesson_id: "l1", lesson_start_time: "2026-11-08T15:00:00",
                moving_from: "2026-11-08T15:00:00-07:00" }];
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("find-a-time")
    ? { times, barn_timezone: "America/Denver" } : { requests } }));  // the barn's clock, whatever the runner's
  await openPanel();
  const row = screen.getByTestId("lesson-request-q1");
  expect(row).toHaveTextContent("Move your lesson from");
  expect(row).toHaveTextContent("Nov 8");
  expect(row).toHaveTextContent("3:00");
  expect(row).toHaveTextContent("It stays booked until your trainer confirms.");
  requests = [{ ...requests[0], status: "approved" }];
  cleanup();
  await openPanelAgain();
  expect(screen.getByTestId("lesson-request-q1")).not.toHaveTextContent("It stays booked until your trainer confirms.");
});

test.each([
  ["cancelled", "Your lesson was cancelled, so this move won't go ahead."],
  ["moved", "Your lesson's time changed since you asked, so this move won't go ahead as it is."],
  ["completed", "Your lesson changed since you asked, so this move won't go ahead."],
  ["changed", "Your lesson changed since you asked, so this move won't go ahead."],
])("a waiting move whose lesson is now %s doesn't say it stays booked (lead's reviewer, 17 Nov)", async (state, words) => {
  requests = [{ ...pending, kind: "reschedule", outside_limits: false, move_lesson_id: "l1", lesson_start_time: "2026-11-08T15:00:00",
                moving_from: "2026-11-08T15:00:00-07:00", lesson_state: state }];
  await openPanel();
  const row = screen.getByTestId("lesson-request-q1");
  expect(row).toHaveTextContent(words);
  expect(row).not.toHaveTextContent("It stays booked until your trainer confirms.");
});

test("an approved request says approved, and leaves the booking to the schedule", async () => {
  requests = [{ ...pending, status: "approved", outside_limits: false }];
  await openPanel();
  expect(screen.getByText("Approved")).toBeInTheDocument();
  expect(screen.queryByText("Booked")).not.toBeInTheDocument();
});

test("a rider already waiting on a time has nothing more to ask, and another rider still can", async () => {
  times = [open];
  requests = [{ ...pending, opening_id: "o1", date: "2026-11-10", outside_limits: false }];
  await openPanel();
  expect(screen.getByText("You've asked for this time.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Ask for This Time/ })).not.toBeInTheDocument();
  document.body.innerHTML = "";
  times = [both];
  requests = [{ ...pending, opening_id: "o2", date: "2026-11-10", outside_limits: false }];
  await openPanelAgain();
  expect(screen.getByRole("button", { name: "Ask for This Time for Bea" })).toBeInTheDocument();
});

test("times that cannot be loaded say so and can be retried", async () => {
  api.get.mockRejectedValueOnce(new Error("down"));
  const user = userEvent.setup();
  render(<LessonRequestsPanel riders={riders} />);
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  serve();
  await user.click(screen.getByRole("button", { name: "Try Again" }));
  expect(await screen.findByText("Your Requests")).toBeInTheDocument();
});

test("a family sees only the allowance estimate returned for its current pending request version", async () => {
  times = [];
  const own = { ...pending, kind: "opening", version: 7 };
  const sibling = { ...own, kind: "extra", id: "q2", rider_id: "r2" };
  requests = [{ ...own, allowance_status: "available" }, sibling];
  const user = await openPanel();
  const ownRow = () => within(screen.getByTestId("lesson-request-q1"));
  const siblingRow = () => screen.getByTestId("lesson-request-q2");
  const refresh = async () => {
    const toggle = screen.getByRole("button", { name: "Find a lesson time" });
    await user.click(toggle);
    await user.click(toggle);
    await screen.findByText("Your Requests");
  };
  expect(ownRow().getByText("Estimated allowance available for this request.")).toBeVisible();
  expect(siblingRow()).not.toHaveTextContent(/allowance/i);
  for (const [status, words] of [
    ["exhausted", "Estimated allowance insufficient for this request."],
    ["unavailable", "Allowance estimate unavailable."],
  ]) {
    requests = [{ ...own, allowance_status: status }, sibling];
    await refresh();
    expect(ownRow().getByText(words)).toBeVisible();
    expect(siblingRow()).not.toHaveTextContent(/allowance/i);
  }

  requests = [{ ...own, version: 8 }, sibling];
  await refresh();
  expect(screen.getByTestId("lesson-request-q1")).not.toHaveTextContent(/allowance/i);
  expect(api.post).not.toHaveBeenCalled();
  requests = [{ ...own, version: 9, status: "withdrawn" }, sibling];
  api.post.mockResolvedValueOnce({ data: {} });
  await user.click(ownRow().getByRole("button", { name: "Withdraw Request" }));
  expect(await screen.findByText("Withdrawn")).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/my-lessons/booking-requests/q1/withdraw",
    { request_id: expect.any(String), version: 8 }, expect.anything());
  expect(screen.getByTestId("lesson-request-q1")).not.toHaveTextContent(/allowance/i);
  expect(siblingRow()).not.toHaveTextContent(/allowance/i);
});
