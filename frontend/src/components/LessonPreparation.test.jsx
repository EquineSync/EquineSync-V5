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

const shared = {
  homework: [{ text: "Practice transitions", ai_note: "AI assisted. Trainer confirmed.",
    source: { kind: "practice_item", id: "p1", text_version: 3 } }],
  feedback: [{ text: "Keep a steady rhythm", source: { kind: "practice_response", report_id: "f1",
    item_id: "p1", item_version: 2, item_changed_since: true } }],
  gaps: ["Ask your trainer about lesson goals."],
};
const draft = { available: true, sent: false, thread: "rider", draft: "What should I practice?",
  note: "Review this and send it from Messages. Nothing is sent from here." };

test.each(["rider", "guardian"])("shows the shared items and copies only the unsent %s draft", async thread => {
  const ask = thread === "guardian" ? { ...draft, thread, draft: "Questions about Riley's lesson",
    note: "Review this in Riley's guardian thread. Nothing is sent from here." } : draft;
  api.get.mockResolvedValue({ data: { preparation: { ...result, shared_sources: shared, ask_trainer: ask } } });
  const clipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  const writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  try {
    render(<LessonPreparation lessonId="lesson" />);
    await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
    expect(await screen.findByText("Practice transitions")).toBeVisible();
    expect(screen.getByText("AI assisted. Trainer confirmed.")).toBeVisible();
    expect(screen.getByText("Keep a steady rhythm")).toBeVisible();
    expect(screen.getByText(/practice item has changed/i)).toBeVisible();
    expect(screen.getByText(shared.gaps[0])).toBeVisible();
    expect(screen.getByRole("textbox", { name: /unsent draft/i })).toHaveValue(ask.draft);
    expect(screen.getByText(ask.note)).toBeVisible();
    expect(writeText).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Copy draft" }));
    expect(writeText).toHaveBeenCalledWith(ask.draft);
    expect(await screen.findByText("Draft copied.")).toBeVisible();
    expect(api.get).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: /send/i })).not.toBeInTheDocument();
  } finally {
    if (clipboard) Object.defineProperty(navigator, "clipboard", clipboard);
    else delete navigator.clipboard;
  }
});

test("a guardian-only response shows the returned guidance and no practice or draft controls", async () => {
  const guidance = "A guardian keeps this rider's practice list and asks the trainer for them.";
  api.get.mockResolvedValue({ data: { preparation: { ...result, shared_sources: { homework: [], feedback: [], gaps: [guidance] },
    ask_trainer: { available: false, reason: "guardian_asks" } } } });
  render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText(guidance)).toBeVisible();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Copy draft" })).not.toBeInTheDocument();
});

test.each(["lesson", "account", "expiry"])("clears visible practice and draft on %s change", async reason => {
  api.get.mockResolvedValue({ data: { preparation: { ...result, shared_sources: shared, ask_trainer: draft } } });
  const { rerender } = render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText("Practice transitions")).toBeVisible();
  if (reason === "lesson") rerender(<LessonPreparation lessonId="another" />);
  if (reason === "account") {
    mockUser = { ...mockUser, id: "another" };
    rerender(<LessonPreparation lessonId="lesson" />);
  }
  if (reason === "expiry") await act(() => require("../lib/recoveryLifecycle").sealRecovery());
  expect(screen.queryByText("Practice transitions")).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

test.each(["completed", "practice disabled"])("keeps the schedule-only fallback for %s", async mode => {
  const preparation = mode === "completed"
    ? { ...result, available: false, message: "This lesson is recorded as completed.", checklist: [], questions: [] }
    : result;
  api.get.mockResolvedValue({ data: { preparation } });
  render(<LessonPreparation lessonId="lesson" />);
  await userEvent.click(screen.getByRole("button", { name: "Prepare for lesson" }));
  expect(await screen.findByText("Riley")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Shared practice" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Copy draft" })).not.toBeInTheDocument();
  expect(Boolean(screen.queryByText("Preparation checklist"))).toBe(mode !== "completed");
});
