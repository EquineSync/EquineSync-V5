// FF-08-R001/R003/R010, FF-21-R001/R008: a meal's versioned hay instruction on the Feed tab, and setting a new one.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import HayInstructionPanel from "./HayInstructionPanel";
import useRegisteredEditor from "../hooks/useRegisteredEditor";
import { api } from "../lib/api";
import { clockText, heldMealStatus, instructionDay } from "../lib/hayInstruction";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../hooks/useRegisteredEditor", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/InputRecoveryContext", () => ({ RecoveryStatus: () => null }));

const ZONE = "America/Chicago";
const version = (id, from, until, extra = {}) => ({ version_id: id, hay: "3.5 lb Orchard", hay_type: "Orchard", amount: 3.5,
  unit: "lb", effective_from: from, effective_until: until, zone: ZONE, local_time: "06:30",
  set_by: { id: "m1", name: "Manager One" }, ...extra });
const row = (extra = {}) => ({ meal_id: "meal-am", meal: "morning", state: "none", current: null, scheduled: [],
  history: [], open_feedings: [], planned_until: null, can_start: false,
  reason: { code: "create_not_open", message: "Versioned hay instructions are not available to start yet." }, ...extra });
const feeding = (day) => ({ scheduled_at: `2026-12-${day}T13:00:00.000000Z`, local: `2026-12-${day}T07:00:00-06:00`,
  window_start: `2026-12-${day}T12:30:00.000000Z`, window_end: `2026-12-${day}T15:00:00.000000Z` });
const previewed = (extra = {}) => ({ zone: ZONE, problems: [], can_start: true, reason: null, feedings: [feeding(22), feeding(23)],
  instruction: { hay: "2 lb Timothy", local_time: "07:00", window_minutes_before: 30, window_minutes_after: 120 },
  command: { adapter: "care_hay_assignment", action: "assign", data: { as_of: "now" } }, ...extra });
let editor, options;

beforeEach(() => {
  api.get.mockReset();
  editor = { recovery: {}, requestConfig: { _expectedUser: "lead" }, execute: jest.fn().mockResolvedValue(null),
    check: jest.fn(), guardLeave: (go) => go(), busy: false, pending: false, locked: false, disabled: false, error: "" };
  useRegisteredEditor.mockImplementation((o) => { options = o; return editor; });
});

const show = (r, extra = {}) => render(<HayInstructionPanel horseId="horse-1" row={r} zone={ZONE} zoneChosen {...extra} />);
const fill = () => {
  fireEvent.change(screen.getByTestId("hay-start"), { target: { value: "2026-12-22" } });
  fireEvent.change(screen.getByTestId("hay-end"), { target: { value: "2026-12-23" } });
  fireEvent.change(screen.getByTestId("hay-time"), { target: { value: "07:00" } });
};

test("days are the barn's, and an instruction's last day is the one before its end", () => {
  expect(instructionDay("2026-12-25T06:00:00Z", ZONE, { last: true })).toBe("Thu, Dec 24");
  expect(instructionDay("2026-12-25T03:00:00Z", ZONE)).toBe("Thu, Dec 24");   // still the 24th in Chicago
  expect([clockText("06:30"), clockText("17:05"), clockText("00:00"), clockText(null)])
    .toEqual(["6:30 AM", "5:05 PM", "12:00 AM", "a time not recorded"]);
});

test("a held meal says when it starts, until when it runs, and when it ended", () => {
  const held = (state, on = true) => ({ care_assignment_held: true, on_schedule: on, care_instruction: { state, zone: ZONE,
    effective_from: "2026-12-24T06:00:00Z", effective_until: "2026-12-27T06:00:00Z", planned_until: "2026-12-26T06:00:00Z" } });
  expect(heldMealStatus(held("scheduled")).text).toBe("Starts Thu, Dec 24");
  expect(heldMealStatus(held("current")).text).toBe("On until Sat, Dec 26");
  expect(heldMealStatus(held("current", false)).text).toBe("No feedings planned after Fri, Dec 25");
  expect(heldMealStatus(held("ended", false)).text).toBe("Ended Sat, Dec 26");
  expect(heldMealStatus({ on_schedule: true })).toBeNull();
  expect(heldMealStatus({ care_assignment_held: true, on_schedule: true })).toBeNull();   // no readable version: no words
});

test("what is in force, what comes next and what came before, each with who set it", () => {
  show(row({ state: "current", current: version("v2", "2026-12-20T06:00:00Z", "2026-12-25T06:00:00Z"),
    scheduled: [version("v3", "2026-12-25T06:00:00Z", "2026-12-28T06:00:00Z")],
    history: [version("v1", "2026-12-10T06:00:00Z", "2026-12-20T06:00:00Z")], open_feedings: [{}, {}],
    reason: { code: "already_versioned", message: "This meal already has a versioned instruction." } }));
  expect(screen.getByTestId("hay-current-meal-am")).toHaveTextContent(
    "Now: 3.5 lb Orchard at 6:30 AM, Sun, Dec 20 to Thu, Dec 24. Set by Manager One.");
  expect(screen.getByText(/^Starts Fri, Dec 25: 3.5 lb Orchard/)).toBeInTheDocument();
  expect(screen.getByText("2 feedings still to record.")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Earlier Instructions"));
  expect(screen.getByText(/^Ended Sat, Dec 19: 3.5 lb Orchard at 6:30 AM, Thu, Dec 10 to Sat, Dec 19/)).toBeVisible();
  expect(screen.queryByText("This meal already has a versioned instruction.")).not.toBeInTheDocument();
  expect(screen.queryByTestId("hay-start-meal-am")).not.toBeInTheDocument();
});

test.each([
  [{ state: "told", people: 2 }, "Set by Manager One. The horse's owners have been told"],
  [{ state: "owed", people: 1 }, "Set by Manager One. The horse's owners have not been told yet"],
  [{ state: "told", people: 0 }, "Set by Manager One"],
  [null, "Set by Manager One"],
])("the owner side is said to be told only once every notice is written: %j", (ownerSide, ending) => {
  show(row({ state: "current", current: version("v2", "2026-12-20T06:00:00Z", "2026-12-25T06:00:00Z", { owner_side: ownerSide }) }));
  expect(screen.getByTestId("hay-current-meal-am").textContent.endsWith(`${ending}.`)).toBe(true);
  expect(screen.getByTestId("hay-current-meal-am")).not.toHaveTextContent(/read/i);
});

test("while new instructions are closed, a meal offers nothing and says nothing about starting one", () => {
  const { container } = show(row());
  expect(container).toHaveTextContent(/^$/);
  expect(useRegisteredEditor).not.toHaveBeenCalled();   // no private draft is opened for a form nobody can see
});

test("a meal that cannot start says why, and an unreadable one says so", () => {
  show(row({ reason: { code: "already_scheduled", message: "This meal is on the ordinary schedule." } }));
  expect(screen.getByText("This meal is on the ordinary schedule.")).toBeInTheDocument();
  show(row({ meal_id: "meal-pm", state: "unreadable", reason: { code: "already_versioned", message: "x" } }));
  expect(screen.getByText(/cannot be read right now/)).toBeInTheDocument();
});

test("the review lists each feeding, then the save sends the command it re-checked, once", async () => {
  api.get.mockResolvedValueOnce({ data: previewed({ command: { action: "assign", data: { as_of: "now", effective_from: "a" } } }) })
    .mockResolvedValueOnce({ data: previewed({ command: { action: "assign", data: { as_of: "later", effective_from: "b" } } }) });
  show(row({ can_start: true, reason: null }));
  fireEvent.click(screen.getByTestId("hay-start-meal-am"));
  expect(options).toEqual(expect.objectContaining({ adapter: "care_hay_assignment", subjectId: "horse-1", recordId: "meal-am",
    sourceVersion: "care-hay:v1", retainOriginalScope: true, settlesRejected: true }));
  expect(options.validateDomainResult({ version_id: "v", created: 2 })).toBe(true);
  expect(options.validateDomainResult({ created: 2 })).toBe(false);
  fill();
  fireEvent.click(screen.getByTestId("hay-review-button"));
  const review = await screen.findByTestId("hay-review");
  expect(api.get).toHaveBeenCalledWith("/care/w1/horses/horse-1/instructions/meal-am/preview", expect.objectContaining({
    params: { start: "2026-12-22", end: "2026-12-23", time: "07:00", before: "30", after: "120" } }));
  expect(review).toHaveTextContent("2 lb Timothy at 7:00 AM, 2 feedings:");
  expect(within(review).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Tue, Dec 22", "Wed, Dec 23"]);
  expect(review).toHaveTextContent("Saving it sends a notice to the horse's owners.");
  fireEvent.click(screen.getByTestId("hay-save"));
  await waitFor(() => expect(editor.execute).toHaveBeenCalledWith("assign", { as_of: "later", effective_from: "b" }));
  expect(editor.execute).toHaveBeenCalledTimes(1);
});

test("the form's buttons follow the capitals rule, and leaving goes through the draft's own check", () => {
  const leave = jest.fn((go) => go()); editor.guardLeave = leave;
  show(row({ can_start: true, reason: null }));
  expect(screen.getByTestId("hay-start-meal-am")).toHaveTextContent(/^Set Hay Instruction$/);
  fireEvent.click(screen.getByTestId("hay-start-meal-am"));
  expect(screen.getByTestId("hay-review-button")).toHaveTextContent(/^Review Plan$/);
  fireEvent.click(screen.getByRole("button", { name: "Keep as Is" }));
  expect(leave).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("hay-form-meal-am")).not.toBeInTheDocument();
});

test.each([
  ["the hay", { instruction: { hay: "5 lb Timothy", local_time: "07:00", window_minutes_before: 30, window_minutes_after: 120 } }],
  ["the window", { instruction: { hay: "2 lb Timothy", local_time: "07:00", window_minutes_before: 0, window_minutes_after: 120 } }],
  ["the zone", { zone: "America/Denver" }],
  ["what is sent", { command: { action: "assign", data: { as_of: "later", producer_input: { hay_lbs: 5 } } } }],
])("a plan whose %s changed since it was read is shown again, not saved", async (_what, change) => {
  api.get.mockResolvedValueOnce({ data: previewed() }).mockResolvedValueOnce({ data: previewed(change) });
  show(row({ can_start: true, reason: null }), { openOnLoad: true });
  fill(); fireEvent.click(screen.getByTestId("hay-review-button")); await screen.findByTestId("hay-review");
  fireEvent.click(screen.getByTestId("hay-save"));
  expect(await screen.findByText("The plan changed since you read it. Read it again before saving.")).toBeInTheDocument();
  expect(editor.execute).not.toHaveBeenCalled();
});

test("the review lists the days in the zone the preview planned in", async () => {
  api.get.mockResolvedValueOnce({ data: previewed({ zone: "Pacific/Auckland" }) });
  show(row({ can_start: true, reason: null }), { openOnLoad: true });
  fill(); fireEvent.click(screen.getByTestId("hay-review-button"));
  const review = await screen.findByTestId("hay-review");
  expect(within(review).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Wed, Dec 23", "Thu, Dec 24"]);
});

test("a plan that changed since it was read is shown again, not saved", async () => {
  api.get.mockResolvedValueOnce({ data: previewed() }).mockResolvedValueOnce({ data: previewed({ feedings: [feeding(23)] }) });
  show(row({ can_start: true, reason: null }), { openOnLoad: true });
  fill(); fireEvent.click(screen.getByTestId("hay-review-button")); await screen.findByTestId("hay-review");
  fireEvent.click(screen.getByTestId("hay-save"));
  expect(await screen.findByText("The plan changed since you read it. Read it again before saving.")).toBeInTheDocument();
  expect(editor.execute).not.toHaveBeenCalled();
  expect(within(screen.getByTestId("hay-review")).getAllByRole("listitem")).toHaveLength(1);
});

test("each refused field says why beside it, and changing a field asks for a new review", async () => {
  api.get.mockResolvedValueOnce({ data: previewed({ can_start: false, instruction: null, feedings: [], command: null,
    problems: [{ field: "time", code: "time_skipped", message: "2:30 AM does not happen on Sunday, March 14, 2027." },
      { field: "end", code: "end_past", message: "Choose today or a later day." }] }) });
  show(row({ can_start: true, reason: null }), { openOnLoad: true });
  fill(); fireEvent.click(screen.getByTestId("hay-review-button"));
  expect(await screen.findByText("2:30 AM does not happen on Sunday, March 14, 2027.")).toHaveAttribute("role", "alert");
  expect(screen.getByTestId("hay-time")).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByTestId("hay-end")).toHaveAccessibleDescription("Choose today or a later day.");
  expect(screen.queryByTestId("hay-save")).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("hay-time"), { target: { value: "03:00" } });
  expect(screen.queryByText(/does not happen/)).not.toBeInTheDocument();
});

test("a save not yet confirmed is kept and checked, never sent again; while it is on its way nothing is claimed", () => {
  editor.pending = true; editor.busy = true;
  const { rerender } = show(row({ can_start: true, reason: null }), { openOnLoad: true, zoneChosen: false });
  expect(screen.queryByTestId("hay-checking")).not.toBeInTheDocument();   // still on its way
  editor.busy = false;
  rerender(<HayInstructionPanel horseId="horse-1" row={row({ can_start: true, reason: null })} zone={ZONE} zoneChosen={false} openOnLoad />);
  expect(screen.getByTestId("hay-checking")).toHaveTextContent(
    "This save has not been confirmed. What you entered is kept, and it is not sent again.");
  fireEvent.click(screen.getByText("Check Saved Instruction"));
  expect(editor.check).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("hay-start")).toBeDisabled();
  expect(screen.getByText(/has not chosen its time zone, so these times are in America\/Chicago/)).toBeInTheDocument();
});

test("a save the server says wrote nothing gives the form back with its words", () => {
  editor.error = "Nothing was saved. What you entered is still here.";
  show(row({ can_start: true, reason: null }), { openOnLoad: true });
  expect(screen.getByRole("alert")).toHaveTextContent("Nothing was saved. What you entered is still here.");
  expect(screen.getByTestId("hay-start")).not.toBeDisabled();
  expect(screen.queryByTestId("hay-checking")).not.toBeInTheDocument();
});

test("every button is at least 44 pixels tall", () => {
  show(row({ can_start: true, reason: null }));
  fireEvent.click(screen.getByTestId("hay-start-meal-am"));
  for (const button of screen.getAllByRole("button")) expect(button.className).toMatch(/min-h-\[44px\]/);
});
