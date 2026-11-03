import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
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
  await screen.findByText("Your requests");
  return user;
}

async function openPanelAgain() {
  const user = userEvent.setup();
  const { container } = render(<LessonRequestsPanel riders={riders} />);
  await user.click(within(container).getByRole("button", { name: "Find a lesson time" }));
  await screen.findByText("Your requests");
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
  expect(screen.getByRole("button", { name: "Ask for this time for Ada" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /book/i })).not.toBeInTheDocument();
});

test("asking sends one request for the time and rider, and the list refreshes", async () => {
  const user = await openPanel();
  api.post.mockResolvedValue({ data: {} });
  requests = [pending];
  await user.click(screen.getByRole("button", { name: "Ask for this time for Ada" }));
  await screen.findByText(/isn't booked until they confirm/);
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/my-lessons/booking-requests");
  expect(body).toEqual({ request_id: expect.any(String), kind: "opening", opening_id: "o1", date: "2026-11-10", rider_id: "r1" });
  expect(screen.getByText("Waiting for the trainer")).toBeInTheDocument();
  expect(screen.getByText(/outside the trainer's usual booking window/)).toBeInTheDocument();
});

test("with two riders the family chooses which one", async () => {
  times = [both];
  const user = await openPanel();
  await user.selectOptions(screen.getByLabelText("Rider"), "r2");
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for this time" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rider_id).toBe("r2");
});

test("a standing time is shown as theirs, with nothing to ask", async () => {
  times = [standing];
  await openPanel();
  expect(screen.getByText("Your standing times")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Ask for this time/ })).not.toBeInTheDocument();
  expect(screen.getByText(/No open lesson times/)).toBeInTheDocument();
});

test("a refusal shows the server's reason and the next try is a new request", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "time_taken", message: "That time is no longer open." } } } });
  await user.click(screen.getByRole("button", { name: "Ask for this time for Ada" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That time is no longer open.");
  const first = api.post.mock.calls[0][1].request_id;
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for this time for Ada" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1].request_id).not.toBe(first);
});

test("a lost reply retries with the same request id, so it is never asked twice", async () => {
  const user = await openPanel();
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await user.click(screen.getByRole("button", { name: "Ask for this time for Ada" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("it will not be sent twice");
  api.post.mockResolvedValue({ data: {} });
  await user.click(screen.getByRole("button", { name: "Ask for this time for Ada" }));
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
  await user.click(within(rows[0]).getByRole("button", { name: "Withdraw request" }));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][0]).toBe("/my-lessons/booking-requests/q1/withdraw");
  expect(api.post.mock.calls[0][1]).toEqual({ request_id: expect.any(String), version: 1 });
});

test("a lesson's time reads on the barn's clock, not the viewer's", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("find-a-time")
    ? { times: [{ ...open, start_time: "2026-11-10T10:00:00+00:00" }], barn_timezone: "UTC" } : { requests: [] } }));
  await openPanel();
  expect(screen.getByText(/10:00/)).toBeInTheDocument();
});

test("a rider already waiting on a time has nothing more to ask, and another rider still can", async () => {
  times = [open];
  requests = [{ ...pending, opening_id: "o1", date: "2026-11-10", outside_limits: false }];
  await openPanel();
  expect(screen.getByText("You've asked for this time.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Ask for this time/ })).not.toBeInTheDocument();
  document.body.innerHTML = "";
  times = [both];
  requests = [{ ...pending, opening_id: "o2", date: "2026-11-10", outside_limits: false }];
  await openPanelAgain();
  expect(screen.getByRole("button", { name: "Ask for this time for Bea" })).toBeInTheDocument();
});

test("times that cannot be loaded say so and can be retried", async () => {
  api.get.mockRejectedValueOnce(new Error("down"));
  const user = userEvent.setup();
  render(<LessonRequestsPanel riders={riders} />);
  await user.click(screen.getByRole("button", { name: "Find a lesson time" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  serve();
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Your requests")).toBeInTheDocument();
});
