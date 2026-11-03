// FF-07-R002 slice R: the lessee's planned rides panel (founder, 3 Nov 2026).
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
let mockUser = { id: "lessee-1", role: "horse_owner" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

import { toast } from "sonner";
import { api } from "../lib/api";
import PlannedRidesPanel from "./PlannedRidesPanel";

const inHours = (h) => new Date(Date.now() + h * 3600 * 1000).toISOString();
const upcoming = { id: "pr_1", rider_user_id: "lessee-1", created_by_user_id: "lessee-1", start_time: inHours(48),
                   duration_min: 45, status: "planned", short_notice: true, note: "Flat work" };
const started = { ...upcoming, id: "pr_2", start_time: inHours(-1), short_notice: false, note: null };

function listing(items, canPlan, manages = false) {
  api.get.mockResolvedValue({ data: { items, can_plan: canPlan, viewer_manages: manages } });
}

beforeEach(() => { api.get.mockReset(); api.post.mockReset().mockResolvedValue({ data: { ride: {} } }); toast.success.mockReset(); toast.error.mockReset(); });

test("the lessee plans a ride, sent as UTC, and an upcoming short-notice ride is marked", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([upcoming], true);
  render(<PlannedRidesPanel horseId="h1" />);
  expect(await screen.findByTestId("planned-ride-pr_1")).toHaveTextContent("short notice");
  await userEvent.type(screen.getByTestId("planned-ride-when"), "2030-05-06T09:30");
  await userEvent.click(screen.getByTestId("planned-ride-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/horses/h1/planned-rides");
  expect(body.start_time).toBe(new Date("2030-05-06T09:30").toISOString());
  expect(body.duration_min).toBe(60);
  expect(body.request_id).toMatch(/^pr-lessee-1-/);
});

test("an upcoming ride is cancelled; a started one records whether it was ridden", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([upcoming, started], true);
  render(<PlannedRidesPanel horseId="h1" />);
  await userEvent.click(await screen.findByTestId("planned-ride-cancel-pr_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/planned-rides/pr_1/cancel", undefined));
  expect(screen.queryByTestId("planned-ride-cancel-pr_2")).not.toBeInTheDocument();
  // A started ride waiting for its outcome stays in view, not folded away with the earlier rides.
  expect(screen.getByTestId("planned-rides-awaiting")).toContainElement(screen.getByTestId("planned-ride-pr_2"));
  await userEvent.click(screen.getByRole("button", { name: /as not ridden/ }));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/horses/h1/planned-rides/pr_2/outcome", { ridden: false }));
});

test("the owner sees the rides but no booking form or ride actions", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  listing([upcoming], false);
  render(<PlannedRidesPanel horseId="h1" />);
  await screen.findByTestId("planned-ride-pr_1");
  expect(screen.queryByTestId("planned-ride-form")).not.toBeInTheDocument();
  expect(screen.queryByTestId("planned-ride-cancel-pr_1")).not.toBeInTheDocument();
});

test("a refusal from the server is shown, and the panel hides while the feature is off", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([], true);
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: "ride_limit_reached", message: "This lease allows 2 rides in any 7 days." } } } });
  const { unmount } = render(<PlannedRidesPanel horseId="h1" />);
  await userEvent.type(await screen.findByTestId("planned-ride-when"), "2030-05-06T09:30");
  await userEvent.click(screen.getByTestId("planned-ride-submit"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith("This lease allows 2 rides in any 7 days."));
  unmount();
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<PlannedRidesPanel horseId="h1" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("each booking attempt has its own request id, so re-planning a slot is never read as the earlier ride", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  listing([], true);
  render(<PlannedRidesPanel horseId="h1" />);
  await userEvent.type(await screen.findByTestId("planned-ride-when"), "2030-05-06T09:30");
  await userEvent.click(screen.getByTestId("planned-ride-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  await userEvent.type(screen.getByTestId("planned-ride-when"), "2030-05-06T09:30");
  await userEvent.click(screen.getByTestId("planned-ride-submit"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  const [first, second] = api.post.mock.calls.map((c) => c[1]);
  expect(first.start_time).toBe(second.start_time);
  expect(first.request_id).not.toBe(second.request_id);
});

test("management sees every ride and may change it, but gets no booking form", async () => {
  mockUser = { id: "mgr-1", role: "barn_manager" };
  listing([upcoming], false, true);
  render(<PlannedRidesPanel horseId="h1" />);
  expect(await screen.findByTestId("planned-ride-cancel-pr_1")).toBeInTheDocument();
  expect(screen.queryByTestId("planned-ride-form")).not.toBeInTheDocument();
});

test("a failed load says so instead of showing an empty list", async () => {
  mockUser = { id: "lessee-1", role: "horse_owner" };
  api.get.mockRejectedValue({ response: { status: 500 } });
  render(<PlannedRidesPanel horseId="h1" />);
  expect(await screen.findByRole("alert")).toHaveTextContent("could not be loaded");
  expect(screen.queryByText("No rides planned yet.")).not.toBeInTheDocument();
});

test("a ride the lease's end cancelled says so, not just cancelled", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  const ended = { ...upcoming, id: "pr_9", status: "cancelled", cancelled_reason: "lease_ended", short_notice: false };
  const own = { ...upcoming, id: "pr_8", status: "cancelled", cancelled_reason: null, short_notice: false };
  listing([ended, own], false);
  render(<PlannedRidesPanel horseId="h1" />);
  await userEvent.click(await screen.findByText(/Earlier and cancelled rides/));
  expect(screen.getByTestId("planned-ride-pr_9")).toHaveTextContent("Cancelled: the lease ended");
  expect(screen.getByTestId("planned-ride-pr_8")).not.toHaveTextContent("the lease ended");
  expect(screen.getByTestId("planned-ride-pr_8")).toHaveTextContent("cancelled");
});

test("the owner sees the lease's exercise minimum against every session, by kind", async () => {
  mockUser = { id: "owner-1", role: "horse_owner" };
  api.get.mockImplementation((url) => Promise.resolve(url.endsWith("/exercise")
    ? { data: { items: [{ lease_id: "l1", minimum_per_week: 3, met: false,
        worked_last_7_days: { planned_rides: 1, lessons: 1, training: 0, total: 2 },
        upcoming_next_7_days: { planned_rides: 1, lessons: 1 } }] } }
    : { data: { items: [upcoming], can_plan: false, viewer_manages: false } }));
  render(<PlannedRidesPanel horseId="h1" />);
  const line = await screen.findByTestId("planned-rides-exercise");
  expect(line).toHaveTextContent("Exercise minimum: worked 2 of 3 times in the last 7 days (1 ride, 1 lesson, 0 training sessions); 2 booked in the next 7.");
  expect(line).toHaveTextContent("below the minimum");
});
