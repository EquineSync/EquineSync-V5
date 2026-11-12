// FF-38-R011 B4: the manager's optional feed and turnout change summary.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import ShiftChangesCard from "./ShiftChangesCard";

const context = { source_version: "d".repeat(64), configured: true, omitted: 0, scope: { barn_day: "2026-10-30" },
  notice: "This lists only changes EquineSync keeps a record of. It is not feeding advice.",
  sources: [{ id: "care_plan_change:c1", kind: "feed_plan_version", label: "Care plan change: June, feeding" }] };
const receipt = { job: { status: "draft_ready" }, source_current: true,
  summary: { points: [{ text: "June's grain went from 2 lb to 3 lb.", health_record: false,
    sources: [{ id: "care_plan_change:c1", label: "Care plan change: June, feeding" }] }], dropped_uncited_points: 0 } };

beforeEach(() => jest.resetAllMocks());

test("renders nothing where the server does not offer it", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const { container } = render(<ShiftChangesCard />);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/summaries/shift-changes/offered"));
  expect(container).toBeEmptyDOMElement();
});

test("shows what records it covers and the cited points, with the notice", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/offered") ? { offered: true }
    : url.endsWith("/context") ? context : receipt }));
  api.post.mockResolvedValue({ data: {} });
  render(<ShiftChangesCard />);
  expect(await screen.findByTestId("summary-shift-changes-notice")).toHaveTextContent("not feeding advice");
  expect(screen.getByText(/since 2026-10-30/)).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("summary-shift-changes-prepare"));
  expect(await screen.findByText("June's grain went from 2 lb to 3 lb.")).toBeInTheDocument();
  expect(api.post.mock.calls[0][0]).toBe("/ai/summaries/shift-changes/prepare");
});
