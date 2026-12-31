// FF-38-R011 T1: the optional lesson prep note shows only cited points for one lesson.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
import { api } from "../lib/api";
import LessonPrep from "./LessonPrep";
import { useSummaryOffered } from "./CitedSummary";

const context = { source_version: "b".repeat(64), configured: true, omitted: 2, notice: "A private note drawn from recorded lessons.",
  scope: { horse: "June", rider: "the rider" }, sources: [{ id: "lesson:l1", kind: "lesson", label: "This lesson" }] };
const receipt = { job: { status: "draft_ready" }, source_current: true,
  summary: { points: [{ text: "June is on stall rest.", sources: [{ id: "stall_rest:sr1", label: "Stall rest: June" }] }], dropped_uncited_points: 0 } };

beforeEach(() => jest.resetAllMocks());

function Probe({ enabled }) {
  const offered = useSummaryOffered("lesson-prep", enabled);
  return <div data-testid="offered">{String(offered)}</div>;
}

test("the page asks once whether it is offered, and never for non-trainers", async () => {
  api.get.mockResolvedValue({ data: { offered: true } });
  const { rerender } = render(<Probe enabled />);
  await waitFor(() => expect(screen.getByTestId("offered")).toHaveTextContent("true"));
  expect(api.get).toHaveBeenCalledWith("/ai/summaries/lesson-prep/offered");
  api.get.mockClear();
  rerender(<Probe enabled={false} />);
  expect(screen.getByTestId("offered")).toHaveTextContent("false");
  expect(api.get).not.toHaveBeenCalled();
});

test("switched off, the offer is false", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  render(<Probe enabled />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(screen.getByTestId("offered")).toHaveTextContent("false");
});

test("opens for one lesson, prepares with that subject and shows each point's records", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith("/context") ? context : receipt }));
  api.post.mockResolvedValue({ data: {} });
  render(<LessonPrep lessonId="l1" />);
  expect(api.get).not.toHaveBeenCalled(); // nothing is read until the trainer opens it
  fireEvent.click(screen.getByTestId("lesson-prep-toggle-l1"));
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/ai/summaries/lesson-prep/context", { params: { subject: "l1" } }));
  expect(await screen.findByTestId("summary-lesson-prep-notice")).toHaveTextContent("A private note");
  expect(screen.getByTestId("summary-lesson-prep")).toHaveTextContent("2 more not included");
  fireEvent.click(screen.getByTestId("summary-lesson-prep-prepare"));
  const points = await screen.findByTestId("summary-lesson-prep-points");
  expect(points).toHaveTextContent("June is on stall rest.");
  expect(points).toHaveTextContent("From: Stall rest: June");
  const [url, body] = api.post.mock.calls[0];
  expect(url).toBe("/ai/summaries/lesson-prep/prepare");
  expect(body).toEqual({ request_id: expect.stringMatching(/^lesson-prep-/), source_version: "b".repeat(64), subject: "l1" });
});

test.each([
  ["the horse's real name, when what is sent says the horse", { scope: { horse: "the horse" }, shown: { horse: "Lucky Juniper Star" } }, " and Lucky Juniper Star's recent work"],
  ["the sent name, from a server that sends no separate one", { scope: { horse: "June" } }, " and June's recent work"],
  ["no horse, when the lesson has none", { scope: { horse: null }, shown: { horse: null } }, ""],
])("the caption shows %s", async (_, part, words) => {
  api.get.mockResolvedValue({ data: { ...context, ...part } });
  render(<LessonPrep lessonId="l1" />);
  fireEvent.click(screen.getByTestId("lesson-prep-toggle-l1"));
  expect(await screen.findByText(`Private, from this lesson's records${words}. Nothing is changed or sent.`)).toBeInTheDocument();
});
