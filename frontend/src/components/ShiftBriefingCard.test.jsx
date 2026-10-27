// FF-22-R006: the optional AI shift briefing is private, cites its sources, and hides when off.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import ShiftBriefingCard from "./ShiftBriefingCard";

const context = { window_days: 3, configured: true, source_version: "v1",
  sources: [{ id: "handoff:h1", kind: "recorded_handoff", label: "Handoff 2026-10-26" }, { id: "task:t1", kind: "open_task", label: "Fix trough" }] };

beforeEach(() => jest.resetAllMocks());

test("renders nothing when the switch is off", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<ShiftBriefingCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

test("prepares from the chosen handoffs and shows each point with its sources", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/context") ? context : {
    job: { status: "draft_ready" }, source_current: true,
    briefing: { points: [{ text: "Trough still leaks.", sources: [{ label: "Handoff 2026-10-26" }, { label: "Fix trough" }] }], dropped_uncited_points: 1 } } }));
  api.post.mockResolvedValue({ data: {} });
  render(<ShiftBriefingCard />);
  expect(await screen.findByTestId("briefing-source-handoff:h1")).toBeChecked();
  expect(screen.getByTestId("briefing-source-task:t1")).not.toBeChecked();
  fireEvent.click(screen.getByTestId("briefing-source-task:t1"));
  fireEvent.click(screen.getByTestId("briefing-prepare"));
  await waitFor(() => expect(screen.getByTestId("briefing-points")).toHaveTextContent("Trough still leaks."));
  expect(api.post.mock.calls[0][1]).toMatchObject({ source_version: "v1", source_ids: ["handoff:h1", "task:t1"] });
  expect(screen.getByTestId("briefing-points")).toHaveTextContent("From: Handoff 2026-10-26; Fix trough");
  expect(screen.getByTestId("briefing-points")).toHaveTextContent("1 point(s) left out");
});

test("after the handoffs change, choices that no longer exist are dropped", async () => {
  const changed = { ...context, source_version: "v2", sources: [context.sources[0]] };
  let reads = 0;
  api.get.mockImplementation(() => Promise.resolve({ data: reads++ === 0 ? context : changed }));
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: { message: "The handoffs changed. Refresh before preparing." } } } })
    .mockResolvedValue({ data: {} });
  render(<ShiftBriefingCard />);
  fireEvent.click(await screen.findByTestId("briefing-source-task:t1"));
  fireEvent.click(screen.getByTestId("briefing-prepare"));
  expect(await screen.findByRole("status")).toHaveTextContent("The handoffs changed");
  await waitFor(() => expect(screen.queryByTestId("briefing-source-task:t1")).toBeNull());
  fireEvent.click(screen.getByTestId("briefing-prepare"));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  expect(api.post.mock.calls[1][1]).toMatchObject({ source_version: "v2", source_ids: ["handoff:h1"] });
  expect(api.post.mock.calls[1][1].request_id).not.toBe(api.post.mock.calls[0][1].request_id);
});
