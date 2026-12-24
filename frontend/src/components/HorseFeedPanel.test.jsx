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
  api.get.mockResolvedValueOnce({ data: view() });
  api.put.mockResolvedValue({ data: { on_schedule: true, changed: true } });
  api.get.mockResolvedValueOnce({ data: view({ meals: [{ ...view().meals[0], on_schedule: true, task_template_id: "tpl-am" }, view().meals[1]] }) });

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
  api.get.mockResolvedValueOnce({ data: view() });
  const { unmount } = render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-meal-m-pm")).toHaveTextContent("On");
  expect(screen.queryByTestId("horse-feed-toggle-m-pm")).not.toBeInTheDocument();
  unmount();

  api.get.mockResolvedValueOnce({ data: view({ meals: [] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-empty")).toHaveTextContent("Setup → Feed");
});

test("a meal held by a care instruction says so and its switch is disabled", async () => {
  const held = { ...view().meals[1], care_assignment_held: true };
  api.get.mockResolvedValueOnce({ data: view({ meals: [view().meals[0], held] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" canManage /></MemoryRouter>);

  expect(await screen.findByTestId("horse-feed-held-m-pm")).toHaveTextContent("Held");
  expect(screen.getByTestId("horse-feed-toggle-m-pm")).toBeDisabled();
  expect(screen.queryByTestId("horse-feed-held-m-am")).not.toBeInTheDocument();
  expect(screen.getByTestId("horse-feed-toggle-m-am")).not.toBeDisabled();
  expect(screen.getByTestId("horse-feed-toggle-m-pm")).toHaveAttribute("aria-describedby", "horse-feed-held-m-pm");
});

test("a held meal with no time to show leaves no gap where the time would be", async () => {
  const held = { ...view().meals[1], time: null, ration: null, care_assignment_held: true };
  api.get.mockResolvedValueOnce({ data: view({ meals: [held] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-meal-m-pm")).toHaveTextContent(/^Evening\s*Held/);
});

test("a reader also sees that a meal is held", async () => {
  api.get.mockResolvedValueOnce({ data: view({ meals: [{ ...view().meals[1], care_assignment_held: true }] }) });
  render(<MemoryRouter><HorseFeedPanel horseId="h1" /></MemoryRouter>);
  expect(await screen.findByTestId("horse-feed-held-m-pm")).toHaveTextContent("Held");
  expect(screen.queryByTestId("horse-feed-toggle-m-pm")).not.toBeInTheDocument();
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
