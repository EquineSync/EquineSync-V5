// FF-38-R011 B1: the optional day plan shows only cited points and changes nothing.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import DayPlanCard from "./DayPlanCard";

const context = (extra = {}) => ({ source_version: "a".repeat(64), configured: true, scope: { view: "whole_barn" },
  sources: [{ id: "task:t1", kind: "open_task", label: "Hay row B" }], ...extra });
const receipt = { job: { status: "draft_ready" }, source_current: true, omitted: 3,
  summary: { points: [{ text: "Row B hay is still open.", sources: [{ id: "task:t1", label: "Hay row B" }] }], dropped_uncited_points: 1 } };

beforeEach(() => jest.resetAllMocks());

test("renders nothing with the switch off", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<DayPlanCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/summaries/day-plan/context"));
  expect(container).toBeEmptyDOMElement();
});

test("prepares once and shows each point with the records it came from", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/context") ? context() : receipt }));
  api.post.mockResolvedValue({ data: {} });
  render(<DayPlanCard />);
  fireEvent.click(await screen.findByTestId("day-plan-prepare"));
  const points = await screen.findByTestId("day-plan-points");
  expect(points).toHaveTextContent("Row B hay is still open.");
  expect(points).toHaveTextContent("From: Hay row B");
  expect(points).toHaveTextContent("1 point(s) left out");
  expect(points).toHaveTextContent("3 more record(s) were not summarised");
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/ai/summaries/day-plan/prepare");
  expect(body).toEqual({ request_id: expect.stringMatching(/^dayplan-/), source_version: "a".repeat(64) });
});

test("a groom is told the plan covers their assigned tasks, and an empty day cannot be prepared", async () => {
  api.get.mockResolvedValue({ data: context({ scope: { view: "assigned_tasks" }, sources: [] }) });
  render(<DayPlanCard />);
  expect(await screen.findByTestId("day-plan")).toHaveTextContent("the tasks assigned to you");
  expect(screen.getByTestId("day-plan")).toHaveTextContent("Nothing recorded for today.");
  expect(screen.getByTestId("day-plan-prepare")).toBeDisabled();
});
