// FF-10-R003 / founder C58 on the Medications screen: where the server says dose outcomes are on, a dose records one of
// five words, the amount actually given (offered from the plan, shown before saving), the time given, and a reason where
// the word needs one; it is checked by the server's own rule before it is queued. Off, the screen is as before.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Medications from "./Medications";
import { api } from "../lib/api";
import { FALLBACK_RULES, resetDoseOutcomeRules } from "../lib/doseOutcomes";

jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../components/InstructionReviewNotice", () => ({ InstructionReviewNotices: () => null }));
const mockComplete = jest.fn(async () => true);
const mockSkip = jest.fn(async () => true);
let mockTasks;
let mockEarlierError = false;
let mockReadError = false;
let mockSyncState;
let mockHookOptions;
jest.mock("../lib/engineTasks", () => ({
  horseLabel: () => "Comet",
  useEngineTasksToday: (_cats, options) => (mockHookOptions = options, {
    tasks: mockTasks,
    horses: {}, loading: false, complete: mockComplete, skip: mockSkip, syncStateForTask: () => mockSyncState,
    instructionReviews: {}, earlierError: mockEarlierError, readError: mockReadError,
  }),
}));

const RULES = {
  outcomes: [
    { outcome: "done", word: "administered", amount: true, reason: false },
    { outcome: "partial", word: "partial", amount: true, reason: true },
    { outcome: "skipped", word: "not given", amount: false, reason: true },
    { outcome: "refused", word: "refused", amount: false, reason: true },
    { outcome: "issue", word: "error", amount: true, reason: true },
  ],
  amount_pattern: "^\\s*\\d+(?:\\.\\d+)?\\s*(?:mg|g|mcg|ml|cc|l|tablet|tablets|tab|tabs|capsule|capsules|cap|caps|scoop|scoops|drop|drops|unit|units|oz)\\s*$",
  clock_skew_seconds: 300,
};

const show = async (on) => {   // on: true, false (a 404) or "down" (no answer)
  api.get.mockImplementation((path) => (path === "/care/dose-outcomes"
    ? (on === "down" ? Promise.reject(new Error("offline")) : on ? Promise.resolve({ data: RULES })
      : Promise.reject({ response: { status: 404 } }))
    : Promise.resolve({ data: { items: [] } })));
  await act(async () => { render(<Medications />); });
};

const open = async () => {
  fireEvent.click(await screen.findByTestId("med-record-dose"));
  return screen.getByTestId("med-record-form-dose");
};

const save = () => screen.getByRole("button", { name: "Save dose" });

beforeEach(() => {   // the test setup resets mocks before each test, so the queue's answers are set here
  jest.clearAllMocks(); resetDoseOutcomeRules(); window.localStorage.clear(); mockEarlierError = false; mockReadError = false; mockSyncState = undefined;
  mockTasks = [{ id: "dose", category: "medication", title: "Bute", status: "due", scheduled_at: new Date().toISOString(),
                 payload: { med_name: "Bute", dose: 2, unit: "g" } }];
  mockComplete.mockImplementation(async () => true);
  mockSkip.mockImplementation(async () => true);
});

test("off, the screen is as before: Given and Refused, no form", async () => {
  await show(false);
  expect(screen.getByTestId("med-give-dose")).toBeInTheDocument();
  expect(screen.getByTestId("med-refuse-dose")).toBeInTheDocument();
  expect(screen.queryByTestId("med-record-dose")).toBeNull();
});

test("on, administered sends the amount shown, which the person can change, and a time with its zone", async () => {
  await show(true);
  expect(screen.queryByTestId("med-give-dose")).toBeNull();
  await open();
  const amount = screen.getByLabelText("Amount actually given");
  expect(amount).toHaveValue("2 g");   // offered from the plan, shown before saving
  fireEvent.change(amount, { target: { value: "1.5 g" } });
  expect(screen.queryByLabelText("Why")).toBeNull();
  await act(async () => { fireEvent.click(save()); });
  expect(mockComplete).toHaveBeenCalledTimes(1);
  const [, sent] = mockComplete.mock.calls[0];
  expect(sent).toMatchObject({ outcome: "done", payload_actual: { amount: "1.5 g" } });
  expect(sent.completed_at).toMatch(/Z$/);
  await waitFor(() => expect(screen.queryByTestId("med-record-form-dose")).toBeNull());
});

test("an amount that isn't a number with a unit is never queued", async () => {
  await show(true);
  await open();
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "some" } });
  expect(save()).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Enter the amount actually given");
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "" } });
  expect(save()).toBeDisabled();
});

test("refused asks why, has no amount, and is recorded as a refusal", async () => {
  await show(true);
  await open();
  fireEvent.click(screen.getByLabelText("Refused"));
  expect(screen.queryByLabelText("Amount actually given")).toBeNull();
  expect(save()).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "spat it out" } });
  await act(async () => { fireEvent.click(save()); });
  expect(mockComplete).not.toHaveBeenCalled();
  expect(mockSkip).toHaveBeenCalledWith(expect.objectContaining({ id: "dose" }),
    expect.objectContaining({ refused: true, reason: "spat it out" }));
});

test("not given is a skip with its reason", async () => {
  await show(true);
  await open();
  fireEvent.click(screen.getByLabelText("Not given"));
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "horse out at the vet" } });
  await act(async () => { fireEvent.click(save()); });
  expect(mockSkip.mock.calls[0][1]).toMatchObject({ refused: false, reason: "horse out at the vet" });
});

test("an error says who is told, and sends the amount and why", async () => {
  await show(true);
  await open();
  fireEvent.click(screen.getByLabelText("Error"));
  expect(screen.getByText(/Barn management, the owner and a vet/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "4 g" } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "gave the evening dose too" } });
  await act(async () => { fireEvent.click(save()); });
  expect(mockComplete.mock.calls[0][1]).toMatchObject({
    outcome: "issue", notes: "gave the evening dose too",
    payload_actual: { amount: "4 g", reason: "gave the evening dose too" } });
});

test("a time given in the future is never queued", async () => {
  await show(true);
  await open();
  fireEvent.change(screen.getByLabelText("Time given"), { target: { value: "2099-01-01T08:00" } });
  expect(save()).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("can't be in the future");
});

test("a dose the queue could not save keeps the form open and says so", async () => {
  mockComplete.mockResolvedValueOnce(false);
  await show(true);
  await open();
  await act(async () => { fireEvent.click(save()); });
  expect(screen.getByTestId("med-record-form-dose")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("This dose was not saved");
});

test("with no answer and none kept, a dose still asks for its amount: never the old Given", async () => {
  await show("down");
  expect(screen.queryByTestId("med-give-dose")).toBeNull();
  await open();
  expect(screen.getByLabelText("Amount actually given")).toHaveValue("2 g");
  expect(FALLBACK_RULES.outcomes.map((r) => r.word)).toEqual(["administered", "partial", "not given", "refused", "error"]);
});

test("with no answer, an earlier off is never trusted: the switch may have been turned on since", async () => {
  window.localStorage.setItem("equinesync.doseOutcomes", JSON.stringify({ state: "off" }));
  await show("down");
  expect(screen.queryByTestId("med-give-dose")).toBeNull();
  expect(screen.getByTestId("med-record-dose")).toBeInTheDocument();
});

test("with no answer, the rules last kept on this device are used", async () => {
  const kept = { ...RULES, outcomes: RULES.outcomes.map((r) => (r.outcome === "done" ? { ...r, word: "given in full" } : r)) };
  window.localStorage.setItem("equinesync.doseOutcomes", JSON.stringify({ state: "on", rules: kept }));
  await show("down");
  await open();
  expect(screen.getByLabelText("Given in full")).toBeInTheDocument();
});

test("an on answer's rules are kept for next time; an off answer keeps nothing", async () => {
  await show(true);
  expect(JSON.parse(window.localStorage.getItem("equinesync.doseOutcomes"))).toEqual({ state: "on", rules: RULES });
  window.localStorage.clear(); resetDoseOutcomeRules();
  await show(false);
  expect(window.localStorage.getItem("equinesync.doseOutcomes")).toBeNull();
});

test("when earlier days' doses could not be read, the screen says so rather than an all-clear", async () => {
  mockEarlierError = true;
  await show(true);
  expect(screen.getByTestId("med-earlier-error")).toHaveTextContent("could not be loaded");
});

test("a reason typed for another word is not sent with an administered dose", async () => {
  await show(true);
  await open();
  fireEvent.click(screen.getByLabelText("Partial"));
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "spat some" } });
  fireEvent.click(screen.getByLabelText("Administered"));
  await act(async () => { fireEvent.click(save()); });
  const [, sent] = mockComplete.mock.calls[0];
  expect(sent.outcome).toBe("done");
  expect(sent.notes).toBeUndefined();
  expect(sent.payload_actual).toEqual({ amount: "2 g" });
});

test("partial sends its amount and why", async () => {
  await show(true);
  await open();
  fireEvent.click(screen.getByLabelText("Partial"));
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "1 g" } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "spat some" } });
  await act(async () => { fireEvent.click(save()); });
  expect(mockComplete.mock.calls[0][1]).toMatchObject({ outcome: "partial", payload_actual: { amount: "1 g", reason: "spat some" } });
});

test("the row says the word just recorded, not given", async () => {
  api.get.mockImplementation((path) => (path === "/care/dose-outcomes" ? Promise.resolve({ data: RULES })
    : Promise.resolve({ data: { items: [] } })));
  let view;
  await act(async () => { view = render(<Medications />); });
  await open();
  fireEvent.click(screen.getByLabelText("Error"));
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "4 g" } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "twice" } });
  await act(async () => { fireEvent.click(save()); });
  mockTasks = [{ ...mockTasks[0], status: "completed" }];   // the queue's optimistic status
  await act(async () => { view.rerender(<Medications />); });
  expect(screen.getByText("error")).toBeInTheDocument();
  expect(screen.queryByText("given")).toBeNull();
});

test("an earlier day's open dose is listed with its date, from the same list Today shows", async () => {
  const yesterday = new Date(Date.now() - 24 * 3600 * 1000);
  mockTasks = [{ id: "late", category: "medication", title: "Bute", status: "overdue", scheduled_at: yesterday.toISOString(),
                 payload: { med_name: "Bute", dose: 2, unit: "g" } }];
  await show(true);
  expect(mockHookOptions).toEqual({ withEarlierOpen: true });
  expect(screen.getByTestId("med-earlier-late")).toBeInTheDocument();
  expect(screen.getByTestId("med-record-late")).toBeInTheDocument();
});

test("a dose partly given shows on its row while the task stays open", async () => {
  mockTasks = [{ ...mockTasks[0], status: "in_progress" }];
  await show(true);
  expect(screen.getByTestId("med-partly-dose")).toHaveTextContent("Part of this dose has been recorded");
  expect(screen.getByTestId("med-record-dose")).toBeInTheDocument();
});

test("a list that could not be read is never an all-clear", async () => {
  mockTasks = []; mockReadError = true;
  await show(true);
  expect(screen.getByTestId("med-read-error")).toBeInTheDocument();
  expect(screen.queryByText("No doses scheduled today.")).toBeNull();
  expect(screen.queryByText("All clear")).toBeNull();
});

test("off, Given asks again first and records as before when still off", async () => {
  await show(false);
  await act(async () => { fireEvent.click(screen.getByTestId("med-give-dose")); });
  expect(mockComplete).toHaveBeenCalledWith(expect.objectContaining({ id: "dose" }));
});

test("off, Given switches to the form if the switch was turned on meanwhile", async () => {
  await show(false);
  resetDoseOutcomeRules();
  api.get.mockImplementation((path) => (path === "/care/dose-outcomes" ? Promise.resolve({ data: RULES })
    : Promise.resolve({ data: { items: [] } })));
  await act(async () => { fireEvent.click(screen.getByTestId("med-give-dose")); });
  expect(mockComplete).not.toHaveBeenCalled();
  expect(await screen.findByTestId("med-record-dose")).toBeInTheDocument();
});

const PART_GIVEN = { ...RULES, outcomes: RULES.outcomes.map((r) => (r.outcome === "partial" ? { ...r, word: "part given" } : r)) };

const recordPartial = async () => {
  api.get.mockImplementation((path) => (path === "/care/dose-outcomes" ? Promise.resolve({ data: PART_GIVEN })
    : Promise.resolve({ data: { items: [] } })));
  let view;
  await act(async () => { view = render(<Medications />); });
  await open();
  fireEvent.click(screen.getByLabelText("Part given"));
  fireEvent.change(screen.getByLabelText("Amount actually given"), { target: { value: "1 g" } });
  fireEvent.change(screen.getByLabelText("Why"), { target: { value: "spat some" } });
  await act(async () => { fireEvent.click(save()); });
  return view;
};

test("a partial just recorded shows on its row, read from the outcome whatever its word", async () => {
  await recordPartial();
  expect(screen.getByTestId("med-partly-dose")).toBeInTheDocument();
});

test.each(["failed", "held"])("a partial the queue %s is never read as recorded", async (state) => {
  const view = await recordPartial();
  mockSyncState = state;
  await act(async () => { view.rerender(<Medications />); });
  expect(screen.queryByTestId("med-partly-dose")).toBeNull();
});

test.each([["queued", "Queued"], ["syncing", "Syncing"], ["failed", "Sync failed"], ["held", "Held for review"],
           ["something new", "Not yet saved"]])("a record %s says so in words", async (state, words) => {
  mockSyncState = state;
  await show(true);
  expect(screen.getByTestId("med-sync-dose")).toHaveTextContent(words);
});

test("a recorded dose says the word the server sends, on any visit", async () => {
  mockTasks = [{ ...mockTasks[0], status: "completed", dose_word: "error" }];
  await show(true);
  expect(screen.getByText("error")).toBeInTheDocument();
  expect(screen.queryByText("given")).toBeNull();
});

test("the server's word wins over the one this visit recorded, as someone may have corrected it since", async () => {
  api.get.mockImplementation((path) => (path === "/care/dose-outcomes" ? Promise.resolve({ data: RULES })
    : Promise.resolve({ data: { items: [] } })));
  let view;
  await act(async () => { view = render(<Medications />); });
  await open();
  await act(async () => { fireEvent.click(save()); });   // administered, this visit
  mockTasks = [{ ...mockTasks[0], status: "completed", dose_word: "refused" }];   // corrected by someone else
  await act(async () => { view.rerender(<Medications />); });
  expect(screen.getByText("refused")).toBeInTheDocument();
  expect(screen.queryByText("administered")).toBeNull();
});
