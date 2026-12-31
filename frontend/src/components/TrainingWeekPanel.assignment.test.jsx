import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingWeekPanel from "./TrainingWeekPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const sunday = "2026-11-29";
const following = "2026-11-30";
// 02:00 UTC Monday is still Sunday in the selected barn.
const barn = "barn-guest";
const path = "/horses/h1/training-week";
const user = { id: "trainer1", role: "trainer", barn_id: "barn-home" };
const requestConfig = { _expectedUser: user.id, _expectedBarn: barn };
const scope = { barnId: barn, requestConfig, capture: () => () => true };
const days = Array.from({ length: 7 }, (_, i) => ({
  date: `2026-11-${23 + i}`, sessions: [], review: null,
}));
const lesson = { id: "l1", kind: "lesson", trainer_name: "Assigned trainer", actual_recorded: true };
const dto = days => ({
  horse: { id: "h1", name: "Aspen" }, week_of: monday, barn_timezone: "America/Chicago",
  days, truncated: false, limits: ["Only recorded sessions appear."],
});

function serve(data) {
  api.get.mockImplementation((url, config) => {
    if (url === "/barn") return Promise.resolve({ data: { id: barn, timezone: "America/Chicago" } });
    if (url === "/dashboard/summary") return Promise.resolve({ data: { timezone: "America/Chicago" } });
    if (url === "/pulse/today") return Promise.resolve({ data: {
      scope: { kind: "facility", barn_id: barn, account_id: barn }, generated_at: "2026-11-30T02:00:00Z",
    } });
    if (url === "/training/loggable-horses") return Promise.resolve({ data: { date: sunday } });
    if (url === path && config?.params?.week_of === following) {
      return Promise.reject({ response: { status: 404, data: { detail: "Horse not found" } } });
    }
    if (url === path && config?.params?.week_of !== undefined && config.params.week_of !== monday) {
      return Promise.reject({ response: { status: 422 } });
    }
    if (url === path) return Promise.resolve({ data });
    return Promise.reject({ response: { status: 404 } });
  });
}

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
});

function mount() {
  return render(<TrainingWeekPanel horseId="h1" user={user} scope={scope} />);
}

test("R002 renders authorized dates from a partial assignment without calling withheld days empty", async () => {
  serve(dto([days[2], { ...days[3], sessions: [lesson] }]));
  mount();
  expect(await screen.findByText(/Lesson · Actual horse recorded · Assigned trainer/)).toBeVisible();
  expect(screen.getByRole("heading", { name: "2026-11-25" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "2026-11-26" })).toBeVisible();
  expect(screen.getAllByText("No sessions to show for this day.")).toHaveLength(1);
  expect(screen.queryByText("More records may exist for this week.")).not.toBeInTheDocument();
  expect(screen.getByText("Only recorded sessions appear.")).toBeVisible();
});

test("R002 keeps recovery to an available week after the next week is refused", async () => {
  serve(dto([{ ...days[0], sessions: [lesson] }, ...days.slice(1)]));
  mount();
  await screen.findByText(/Assigned trainer/);
  fireEvent.click(screen.getByRole("button", { name: "Next week" }));
  await screen.findByText("This view is unavailable.");
  expect(screen.queryByText(/Assigned trainer|Horse not found|No sessions to show/)).not.toBeInTheDocument();
  const previous = screen.getByRole("button", { name: /previous week|return to .*week|back to .*week/i });
  fireEvent.click(previous);
  expect(await screen.findByText(/Assigned trainer/)).toBeVisible();
  expect(api.get).toHaveBeenCalledWith(path, { ...requestConfig, params: { week_of: monday, rides: "shown", days_off: "shown" } });
});

test("R002 initializes the assigned trainer in the selected barn without the loggable-horse read", async () => {
  serve(dto(days));
  mount();
  expect(await screen.findByText(`Week of ${monday} · America/Chicago`)).toBeVisible();
  await waitFor(() => expect(api.get.mock.calls.find(([url]) => url === path)?.[1]).toEqual(
    expect.objectContaining(requestConfig),
  ));
  expect(api.get.mock.calls.map(([url]) => url)).not.toContain("/training/loggable-horses");
  expect(api.post).not.toHaveBeenCalled();
});
