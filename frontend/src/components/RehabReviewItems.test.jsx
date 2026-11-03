// FF-10-R007 slice 2: review items for rehab steps over their limits; nothing where the lane is off.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDateTime: () => "3 Nov 09:00" }));
jest.mock("./CareWatch", () => ({ restrictionText: () => "" }));
import { api } from "../lib/api";
import RehabReviewItems from "./RehabReviewItems";

const item = { id: "crf_1", task_title: "Walk Comet", reasons: ["minutes_over_task_limit", "surface_differs"],
  recorded_by_name: "Gus", created_at: "2026-11-03T09:00:00Z", check: { total_minutes: 25 } };

beforeEach(() => { jest.clearAllMocks(); });

test("the lane off (the read refused) shows nothing and says so to its parent", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const onAvailable = jest.fn();
  const { container } = render(<RehabReviewItems onAvailable={onAvailable} />);
  await waitFor(() => expect(onAvailable).toHaveBeenCalledWith(false));
  expect(container).toBeEmptyDOMElement();
});

test("a reader who may not review sees nothing, though the lane is on", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  const onAvailable = jest.fn();
  const { container } = render(<RehabReviewItems onAvailable={onAvailable} />);
  await waitFor(() => expect(onAvailable).toHaveBeenCalledWith(true));
  expect(container).toBeEmptyDOMElement();
});

test("open items read in plain words and resolve with a note", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [item] } }).mockResolvedValue({ data: { items: [] } });
  api.post.mockResolvedValue({ data: { ...item, status: "resolved" } });
  render(<RehabReviewItems horseId="h1" />);
  const row = await screen.findByTestId("rehab-review-item-crf_1");
  expect(api.get).toHaveBeenCalledWith("/care/rehab-flags", { params: { horse_id: "h1" } });
  expect(row).toHaveTextContent("More minutes than the session allows · A different surface from the one set");
  expect(row).toHaveTextContent("25 min recorded · Gus");
  expect(screen.getByRole("button", { name: "Review Walk Comet" })).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("rehab-review-open-crf_1"));
  expect(screen.getByRole("textbox", { name: "What was done about it" })).toHaveFocus();
  expect(screen.getByTestId("rehab-review-resolve-crf_1")).toBeDisabled();   // a note first
  await userEvent.type(screen.getByTestId("rehab-review-note-crf_1"), "Spoke to Gus");
  await userEvent.click(screen.getByTestId("rehab-review-resolve-crf_1"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/care/rehab-flags/crf_1/resolve", { note: "Spoke to Gus" }));
  await waitFor(() => expect(screen.queryByTestId("rehab-review-items")).not.toBeInTheDocument());
});
