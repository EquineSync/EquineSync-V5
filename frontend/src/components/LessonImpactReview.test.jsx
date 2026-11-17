// FF-15-R006 screen (lead, 16 Nov 2026, behind TRAINING_FEATURES=lesson_review_screens): when a horse can't
// work, staff list the lessons and training recorded with it for a day or a period of up to 32 days, with the
// limits the API states. Read only: choosing another horse is a person's judgement.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));

import { api } from "../lib/api";
import LessonImpactReview from "./LessonImpactReview";

const horses = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Apple" }];
const suitability = "Choosing another horse is a person's judgement of suitability, and any approvals still apply.";
const limits = ["Only sessions with this horse recorded are listed; a session with no horse yet cannot be found.", suitability];

beforeEach(() => { api.get.mockReset(); });

async function ask(start, end) {
  await userEvent.selectOptions(screen.getByTestId("lesson-impact-horse"), "h1");
  await userEvent.clear(screen.getByTestId("lesson-impact-start"));
  await userEvent.type(screen.getByTestId("lesson-impact-start"), start);
  if (end) await userEvent.type(screen.getByTestId("lesson-impact-end"), end);
  await userEvent.click(screen.getByTestId("lesson-impact-show"));
}

test("a horse's recorded lessons and training for a period are listed, with what the list can't show", async () => {
  api.get.mockResolvedValue({ data: {
    horse: { id: "h1", name: "Comet" }, period: { start: "2026-11-20", end: "2026-11-22" }, barn_timezone: "America/Denver", limits,
    lessons: [{ id: "l1", start_time: "2026-11-20T17:00:00Z", rider_name: "Riley", trainer_name: "Taylor", horse_role: "planned", local_day: "2026-11-20" },
              { id: "l2", start_time: "2026-11-21T17:00:00Z", rider_name: "Sam", trainer_name: "Taylor", horse_role: "replaced_by_substitute", local_day: "2026-11-21" }],
    training: [{ id: "t1", date: "2026-11-22", discipline: "Flatwork", trainer_name: "Taylor", horse_role: "planned" }] } });
  render(<LessonImpactReview horses={horses} />);
  await ask("2026-11-20", "2026-11-22");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h1/lesson-impact", { params: { start: "2026-11-20", end: "2026-11-22" } }));
  const result = await screen.findByTestId("lesson-impact-result");
  expect(result).toHaveTextContent("Riley");
  expect(screen.getByTestId("lesson-impact-lesson-l2")).toHaveTextContent("planned, but another horse substitutes");
  expect(screen.getByTestId("lesson-impact-training-t1")).toHaveTextContent("Flatwork");
  expect(result).toHaveTextContent(limits[0]);
  expect(result.textContent.split("person's judgement").length - 1).toBe(1);  // the API's own words, said once
  expect(result).toHaveTextContent("Completed and cancelled sessions aren't listed.");
  expect(result).not.toHaveTextContent("Only your own");
});

test("a single day needs no end date, and an empty period says what was looked for", async () => {
  api.get.mockResolvedValue({ data: { horse: { id: "h1", name: "Comet" }, period: { start: "2026-11-20", end: "2026-11-20" }, lessons: [], training: [], limits: [] } });
  render(<LessonImpactReview horses={horses} />);
  await ask("2026-11-20");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h1/lesson-impact", { params: { start: "2026-11-20" } }));
  const result = await screen.findByTestId("lesson-impact-result");
  expect(result).toHaveTextContent("No open lessons or training are recorded with Comet on 2026-11-20.");
  expect(result).toHaveTextContent("Completed and cancelled sessions aren't listed.");
});

test("a trainer is told the list holds only their own and covered sessions (review finding, 16 Nov)", async () => {
  api.get.mockResolvedValue({ data: { horse: { id: "h1", name: "Comet" }, period: { start: "2026-11-20", end: "2026-11-20" }, lessons: [], training: [], limits: [] } });
  render(<LessonImpactReview horses={horses} isTrainer />);
  await ask("2026-11-20");
  const result = await screen.findByTestId("lesson-impact-result");
  expect(result).toHaveTextContent("Only your own lessons and training, and those you cover, are listed.");
  // The empty state doesn't read as barn-wide for a trainer (lead's reviewer, 17 Nov).
  expect(result).toHaveTextContent("None of your open lessons or training, or those you cover, are recorded with Comet on 2026-11-20.");
  expect(result).not.toHaveTextContent("No open lessons or training are recorded");
});

test("a stored time with no zone is the barn's wall clock, not re-read on the viewer's (CodeRabbit, 17 Nov)", async () => {
  // Read on the runner's clock and shown in Denver, 00:30 would land on Nov 19 wherever the runner is east of Denver
  // (as on this project's machines and CI). Jest can't move the runner's zone: process.env is a copy per test file.
  api.get.mockResolvedValue({ data: { horse: { id: "h1", name: "Comet" }, period: { start: "2026-11-20", end: "2026-11-20" },
    barn_timezone: "America/Denver", limits: [], training: [],
    lessons: [{ id: "l1", start_time: "2026-11-20T00:30:00", rider_name: "Riley", horse_role: "planned", local_day: "2026-11-20" }] } });
  render(<LessonImpactReview horses={horses} />);
  await ask("2026-11-20");
  const row = await screen.findByTestId("lesson-impact-lesson-l1");
  expect(row).toHaveTextContent("Nov 20");
  expect(row).toHaveTextContent("12:30");
  expect(row).not.toHaveTextContent("Nov 19");
});

test("the server's refusal is shown as returned", async () => {
  api.get.mockRejectedValue({ response: { status: 422, data: { detail: "Choose a period of one day up to 32 days." } } });
  render(<LessonImpactReview horses={horses} />);
  await ask("2026-11-01", "2026-12-31");
  expect(await screen.findByTestId("lesson-impact-error")).toHaveTextContent("Choose a period of one day up to 32 days.");
});
