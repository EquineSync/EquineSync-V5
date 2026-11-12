import React from "react";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import LessonPreparation from "./LessonPreparation";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => null } }));
const result = { lesson_id: "lesson", method: "recorded_lesson_checklist", read_only: true, available: true,
  source: { checked_at: "2026-10-17T15:00:00Z", recorded_as_of: null },
  facts: { rider_name: "Riley", trainer_name: "Taylor", horse_name: null, location_name: "Arena", start_time: "2026-11-02T17:00:00-06:00", duration_min: 45 },
  checklist: ["Bring questions about your last lesson to your trainer."],
  questions: [{ field: "horse_name", text: "Confirm your horse with your trainer; no horse is chosen here." }],
  message: "This checklist uses the recorded schedule. It is not an AI assessment, a riding clearance or a change to your lesson.",
};
beforeEach(() => { jest.clearAllMocks(); mockUser = { id: "riley", role: "rider", barn_id: "barn", minor_status: "minor_13_to_17" }; });

test("explicit preparation is source-attributed, nonfinancial and read only", async () => {
  api.get.mockResolvedValue({ data: { preparation: { ...result, invoice_id: "PRIVATE-INVOICE" } } });
  render(<LessonPreparation lessonId="lesson" />);
  expect(api.get).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText("Riley")).toBeInTheDocument();
  expect(screen.getByText(/no horse is chosen/)).toBeInTheDocument();
  expect(screen.getByText(/Record update time is not available/)).toBeInTheDocument();
  expect(screen.getByText(/not an AI assessment/)).toBeInTheDocument();
  expect(screen.queryByText("PRIVATE-INVOICE")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /invoice|payment|save|complete|book|message/i })).not.toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/my-lessons/lesson/preparation", { _expectedUser: "riley", _expectedBarn: "barn" });
  await userEvent.click(screen.getByRole("button", { name: "Close preparation" }));
  expect(screen.queryByText("Riley")).not.toBeInTheDocument();
});

test("the lesson and the check read on the barn's clock, with the zone named", async () => {
  api.get.mockResolvedValue({ data: { preparation: { ...result, facts: { ...result.facts, start_time: "2026-11-09T17:00:00+00:00" },
    source: { ...result.source, checked_at: "2026-11-09T18:00:00+00:00" } } } });
  render(<LessonPreparation lessonId="lesson" zone="America/New_York" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText(/12:00\sPM ET/)).toBeInTheDocument();
  expect(screen.getByText(/Checked .*1:00\sPM ET/)).toBeInTheDocument();
});

test("source strings render as text without HTML interpretation", async () => {
  api.get.mockResolvedValue({ data: { preparation: { ...result, facts: { ...result.facts, horse_name: '<img src=x onerror="alert(1)">' } } } });
  const { container } = render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText('<img src=x onerror="alert(1)">')).toBeInTheDocument();
  expect(container.querySelector("img")).toBeNull();
});

test.each([401, 403, 404])("authority failure %s clears old preparation and locks further reads", async (status) => {
  api.get.mockResolvedValueOnce({ data: { preparation: result } }).mockRejectedValueOnce({ response: { status } });
  render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText("Riley")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByRole("status")).toHaveTextContent("unavailable");
  expect(screen.queryByText("Riley")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Prepare for lesson" })).not.toBeInTheDocument();
});

test.each(["close", "lesson", "account", "unmount"])("%s ignores late protected result", async (kind) => {
  let resolve;
  api.get.mockImplementation(() => new Promise((value) => { resolve = value; }));
  const { rerender, unmount } = render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  if (kind === "close") await userEvent.click(screen.getByRole("button", { name: "Close preparation" }));
  if (kind === "lesson") rerender(<LessonPreparation lessonId="other" />);
  if (kind === "account") { mockUser = { ...mockUser, id: "other" }; rerender(<LessonPreparation lessonId="lesson" />); }
  if (kind === "unmount") unmount();
  await act(async () => resolve({ data: { preparation: result } }));
  expect(screen.queryByText("Riley")).not.toBeInTheDocument();
});

test.each([409, 500])("read failure %s remains a truthful unavailable result", async (status) => {
  api.get.mockRejectedValue({ response: { status } });
  render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(status === 409 ? "lesson changed" : "could not be loaded");
  expect(screen.queryByText("Your lesson preparation")).not.toBeInTheDocument();
});

test("cancelled preparation shows no checklist or implied action", async () => {
  api.get.mockResolvedValue({ data: { preparation: { ...result, available: false, checklist: [], questions: [], message: "This lesson is recorded as cancelled." } } });
  render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText(/recorded as cancelled/)).toBeInTheDocument();
  expect(screen.queryByText("Preparation checklist")).not.toBeInTheDocument();
});
