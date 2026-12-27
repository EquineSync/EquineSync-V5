// F-35-6: the horse profile's Feed tab lists the barn's meals; management
// switches each on or off for the horse.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), put: jest.fn() } }));
import { api } from "../lib/api";
import HorseFeedPanel from "./HorseFeedPanel";

// The Feed view comes from its own queue; the versioned-instructions read answers 404, as where it is switched off,
// unless a test gives it an answer.
let feeds, used, instructions;
beforeEach(() => {
  feeds = []; used = 0; instructions = null;
  api.get.mockReset();
  api.get.mockImplementation((url) => url.startsWith("/care/w1/")
    ? (instructions ? Promise.resolve({ data: instructions }) : Promise.reject({ response: { status: 404 } }))
    : Promise.resolve(feeds[Math.min(used++, feeds.length - 1)]));
});
const feedOnce = (answer) => feeds.push(answer);

const view = (over = {}) => ({
  horse_id: "h1",
  feed_plan: "Easy keeper",
  meals: [
    { feed_template_id: "m-am", meal: "morning", time: "07:00", ration: "1 lb grass", instructions: "UAT proof", on_schedule: false, task_template_id: null },
    { feed_template_id: "m-pm", meal: "evening", time: "17:00", ration: "2 lb alfalfa, 0.5 lb oats", instructions: null, on_schedule: true, task_template_id: "tpl-pm" },
  ],
  ...over,
});

test("lists the barn's meals with the horse's state and switches one on", async () => {
  feedOnce({ data: view() });
  api.put.mockResolvedValue({ data: { on_schedule: true, changed: true } });
  feedOnce({ data: view({ meals: [{ ...view().meals[0], on_schedule: true, task_template_id: "tpl-am" }, view().meals[1]] }) });

  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);

  expect(await screen.findByTestId("horse-feed-plan")).toHaveTextContent("Easy keeper");
  expect(screen.getByTestId("horse-feed-count")).toHaveTextContent("1 of 2 on");
  expect(screen.getByTestId("horse-feed-meal-m-am")).toHaveTextContent("Morning · 07:00");
  expect(screen.getByTestId("horse-feed-meal-m-am")).toHaveTextContent("1 lb grass");
  expect(screen.getByTestId("horse-feed-toggle-m-am")).toHaveTextContent("Off");
  expect(screen.getByTestId("horse-feed-toggle-m-pm")).toHaveTextContent("On");

  await userEvent.click(screen.getByTestId("horse-feed-toggle-m-am"));
  await waitFor(() => expect(api.put).toHaveBeenCalledWith("/horses/h1/feed/m-am", { on: true }));
  await waitFor(() => expect(screen.getByTestId("horse-feed-count")).toHaveTextContent("2 of 2 on"));
  expect(screen.getByTestId("horse-feed-toggle-m-am")).toHaveTextContent("On");
});

test("a reader sees the state without a switch; no meals points management to Setup", async () => {
  feedOnce({ data: view() });
  const { unmount } = render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-meal-m-pm")).toHaveTextContent("On");
  expect(screen.queryByTestId("horse-feed-toggle-m-pm")).not.toBeInTheDocument();
  unmount();

  feedOnce({ data: view({ meals: [] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-empty")).toHaveTextContent("Setup → Feed");
});

test("a meal held by a care instruction says so and its switch is disabled", async () => {
  const held = { ...view().meals[1], care_assignment_held: true };
  feedOnce({ data: view({ meals: [view().meals[0], held] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);

  expect(await screen.findByTestId("horse-feed-held-m-pm")).toHaveTextContent("Held");
  expect(screen.getByTestId("horse-feed-toggle-m-pm")).toBeDisabled();
  expect(screen.queryByTestId("horse-feed-held-m-am")).not.toBeInTheDocument();
  expect(screen.getByTestId("horse-feed-toggle-m-am")).not.toBeDisabled();
  expect(screen.getByTestId("horse-feed-toggle-m-pm")).toHaveAttribute("aria-describedby", "horse-feed-held-m-pm");
});

test("a held meal with no time to show leaves no gap where the time would be", async () => {
  const held = { ...view().meals[1], time: null, ration: null, care_assignment_held: true };
  feedOnce({ data: view({ meals: [held] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-meal-m-pm")).toHaveTextContent(/^Evening\s*Held/);
});

test("a reader also sees that a meal is held", async () => {
  feedOnce({ data: view({ meals: [{ ...view().meals[1], care_assignment_held: true }] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-held-m-pm")).toHaveTextContent("Held");
  expect(screen.queryByTestId("horse-feed-toggle-m-pm")).not.toBeInTheDocument();
});

test("a meal a versioned instruction holds says when it starts, for readers and for managers", async () => {
  const held = { ...view().meals[0], care_assignment_held: true, on_schedule: true, ration: null, time: "06:30",
    care_instruction: { state: "scheduled", version_id: "v1", effective_from: "2026-12-24T06:00:00Z",
      effective_until: "2026-12-27T06:00:00Z", planned_until: "2026-12-27T06:00:00Z", zone: "America/Chicago" } };
  feedOnce({ data: view({ meals: [held] }) });
  const { unmount } = render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-held-status-m-am")).toHaveTextContent("Starts Thu, Dec 24");
  expect(screen.getByTestId("horse-feed-meal-m-am")).not.toHaveTextContent(/\bOn\b/);
  expect(api.get).toHaveBeenCalledTimes(1);   // a reader never asks for the instructions read
  unmount();
  instructions = { horse_id: "h1", zone: "America/Chicago", zone_chosen: true, create_open: false, meals: [
    { meal_id: "m-am", meal: "morning", state: "scheduled", current: null, history: [], open_feedings: [],
      scheduled: [{ version_id: "v1", hay: "3.5 lb Orchard", effective_from: "2026-12-24T06:00:00Z",
        effective_until: "2026-12-27T06:00:00Z", zone: "America/Chicago", local_time: "06:30", set_by: { name: "Mo Manager" } }],
      planned_until: "2026-12-27T06:00:00Z", can_start: false,
      reason: { code: "create_not_open", message: "Versioned hay instructions are not available to start yet." } }] };
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);
  expect(await screen.findByText(/^Starts Thu, Dec 24: 3.5 lb Orchard at 6:30 AM, Thu, Dec 24 to Sat, Dec 26. Set by Mo Manager/)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/care/w1/horses/h1/instructions");
  expect(screen.queryByTestId("horse-feed-toggle-m-am")).not.toBeInTheDocument();
  expect(screen.queryByText(/not available to start yet/)).not.toBeInTheDocument();
});

test("a structured refusal shows its message text instead of crashing", async () => {
  const { toast } = require("sonner");
  toast.error.mockClear();
  api.get.mockResolvedValue({ data: view() });
  api.put.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    code: "care_assignment_held", message: "A versioned care instruction manages this meal. It cannot be changed from here." } } } });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);

  await userEvent.click(await screen.findByTestId("horse-feed-toggle-m-am"));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    "A versioned care instruction manages this meal. It cannot be changed from here."));
  expect(screen.getByTestId("horse-feed-panel")).toBeInTheDocument();

  api.put.mockRejectedValueOnce({ response: { status: 500, data: { detail: { code: "x" } } } });
  await userEvent.click(screen.getByTestId("horse-feed-toggle-m-am"));
  await waitFor(() => expect(toast.error).toHaveBeenLastCalledWith("Could not change the feed schedule"));
});
