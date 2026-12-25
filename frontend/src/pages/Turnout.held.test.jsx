// FF-09-R004: where the turnout read offers it (CARE_TURNOUT_EXCEPTIONS_ENABLED), a horse can be recorded as held
// inside for this occurrence, with a reason and, optionally, the manager contacted directly. Nothing moves the horse.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import useProtectedDraft from "../hooks/useProtectedDraft";
import { newClientCompletionId, enqueueComplete, enqueueSkip, getPendingForTask } from "../lib/taskSync";
import Turnout from "./Turnout";
let mockActor;
let mockRows;
let mockRecovery;
let mockRecoveryOptions;
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("../lib/taskSync", () => ({
  reconcileTurnoutForTask: jest.fn(), newClientCompletionId: jest.fn(), enqueueComplete: jest.fn(),
  enqueueSkip: jest.fn(),
  getPendingForTask: jest.fn(() => []),
  subscribeSyncState: fn => { fn([]); return () => {}; },
}));

const task = (overrides = {}) => ({ id: "one", category: "turnout_out", title: "Morning turnout", status: "planned",
  turnout_source_version: "a".repeat(64), turnout_held_offered: true, execution: null,
  scheduled_at: "2026-10-19T18:00:00Z",
  linked_horse_ids: ["h1"], payload: { paddock: "Pasture A", group: "Mares", gear: ["Fly mask"] }, ...overrides });
const view = () => <MemoryRouter><Turnout /></MemoryRouter>;
beforeEach(() => {
  mockActor = { id: "staff", barn_id: "barn", role: "groom" };
  mockRows = [task()]; jest.clearAllMocks();
  getPendingForTask.mockReturnValue([]); newClientCompletionId.mockReturnValue("stable-turnout-completion");
  mockRecovery = { ready: true, status: "ready", preserve: jest.fn().mockResolvedValue(true),
    complete: jest.fn().mockResolvedValue(true), guardLocalLeave: jest.fn(), flush: jest.fn().mockResolvedValue(true) };
  useProtectedDraft.mockImplementation(options => { mockRecoveryOptions = options; return mockRecovery; });
  enqueueComplete.mockReturnValue("durable-complete"); enqueueSkip.mockReturnValue("durable-skip");
  const horses = [{ id: "h1", name: "Juniper" }, { id: "h2", name: "Willow" }];
  api.get.mockImplementation(url => Promise.resolve({ data: url === "/horses" ? horses
    : { items: url.includes("category=turnout_out") ? mockRows : [] } }));
});
const open = async () => { fireEvent.click(await screen.findByTestId("turnout-complete-one")); };
const explain = () => {
  fireEvent.change(screen.getByLabelText("Determination"), { target: { value: "Juniper's fly mask is missing" } });
  fireEvent.change(screen.getByLabelText("Action taken"), { target: { value: "Kept Juniper in her stall" } });
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Required gear missing" } });
};
const holdJuniper = () => {
  fireEvent.click(screen.getByLabelText("Juniper was held inside"));
  fireEvent.change(screen.getByLabelText("Why Juniper was held inside"),
    { target: { value: "missing_required_gear" } });
};

test("without the read's offer the private draft holds main's form keys, so main's server takes it", async () => {
  mockRows = [task({ turnout_held_offered: undefined })]; render(view()); await open();
  expect(Object.keys(mockRecoveryOptions.value.form).sort())
    .toEqual(["action", "determination", "mode", "note", "reason", "results"]);
});

test("without the read's offer there is no held-inside choice, as before", async () => {
  mockRows = [task({ turnout_held_offered: undefined })]; render(view()); await open();
  expect(screen.queryByLabelText("Juniper was held inside")).not.toBeInTheDocument();
  expect(screen.getByText("Confirm every horse and its required gear. "
    + "If any horse did not make this move, record an exception instead.")).toBeInTheDocument();
});

test("Juniper held inside for missing gear after a direct manager contact is saved as skipped, nothing moved",
  async () => {
  render(view()); await open();
  expect(screen.queryByLabelText("Juniper was held inside")).toBeInTheDocument();
  holdJuniper();
  expect(screen.queryByLabelText("Gear outcome for Juniper")).not.toBeInTheDocument();
  const save = screen.getByRole("button", { name: "Save turnout record" });
  expect(save).toBeDisabled();
  explain(); expect(save).toBeEnabled();
  fireEvent.click(screen.getByLabelText("I contacted a manager directly"));
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText("How you contacted them"), { target: { value: "phone" } });
  fireEvent.change(screen.getByLabelText("Who you contacted"), { target: { value: "Sam Manager" } });
  fireEvent.change(screen.getByLabelText("When you contacted them"), { target: { value: "2026-10-19T12:58" } });
  fireEvent.change(screen.getByLabelText("What they said"),
    { target: { value: "Keep her in until the mask is found" } });
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  const [id, body] = enqueueComplete.mock.calls[0];
  expect(id).toBe("one");
  expect(body.outcome).toBe("skipped");
  expect(body.payload_actual.horse_results).toEqual([
    { horse_id: "h1", moved: false, held: true, held_reason: "missing_required_gear" }]);
  expect(body.payload_actual).toMatchObject({ determination: "Juniper's fly mask is missing",
    action_taken: "Kept Juniper in her stall", reason: "Required gear missing" });
  expect(body.payload_actual.manager_contact).toEqual({ method: "phone", contacted_name: "Sam Manager",
    contacted_at: new Date("2026-10-19T12:58").toISOString(), outcome: "Keep her in until the mask is found" });
  expect(body.notes).toContain("Action taken: Kept Juniper in her stall");
  expect(enqueueSkip).not.toHaveBeenCalled();
  expect(mockRecovery.preserve).toHaveBeenCalledWith(expect.objectContaining({ form: expect.objectContaining({
    results: { h1: expect.objectContaining({ held: true, heldReason: "missing_required_gear" }) },
    contact: expect.objectContaining({ recorded: true, method: "phone", name: "Sam Manager" }) }) }));
});

test("one horse held and one moved is a partial record; the moved one still needs its gear outcome", async () => {
  mockRows = [task({ linked_horse_ids: ["h1", "h2"] })]; render(view()); await open();
  holdJuniper(); explain();
  const save = screen.getByRole("button", { name: "Save turnout record" });
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByLabelText("Willow made this move"));
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Gear outcome for Willow"), { target: { value: "as_instructed" } });
  expect(save).toBeEnabled();
  fireEvent.click(save);
  await waitFor(() => expect(enqueueComplete).toHaveBeenCalledTimes(1));
  const body = enqueueComplete.mock.calls[0][1];
  expect(body.outcome).toBe("partial");
  expect(body.payload_actual.horse_results).toEqual([
    { horse_id: "h1", moved: false, held: true, held_reason: "missing_required_gear" },
    { horse_id: "h2", moved: true, gear_outcome: "as_instructed" }]);
  expect(body.payload_actual).not.toHaveProperty("manager_contact");
});

test("choosing that a held horse made the move after all clears the hold, and the reverse clears its gear",
  async () => {
  render(view()); await open();
  fireEvent.click(screen.getByLabelText("Juniper made this move"));
  fireEvent.change(screen.getByLabelText("Gear outcome for Juniper"), { target: { value: "substitute" } });
  holdJuniper();
  expect(screen.getByLabelText("Juniper made this move")).not.toBeChecked();
  fireEvent.click(screen.getByLabelText("Juniper made this move"));
  expect(screen.getByLabelText("Juniper was held inside")).not.toBeChecked();
  expect(screen.queryByLabelText("Why Juniper was held inside")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Gear outcome for Juniper")).toHaveValue("");
  expect(screen.getByRole("button", { name: "Save completed move" })).toBeDisabled();
});

test("a saved draft brings back the held horse and the contact", async () => {
  render(view()); await open();
  const contact = { recorded: true, method: "in_person", name: "Sam", at: "2026-10-19T12:58", outcome: "Keep her in" };
  act(() => mockRecoveryOptions.onRestore({ form: { mode: "move", results: { h1: { held: true, heldReason: "other" } },
    determination: "d", action: "a", reason: "r", contact }, submission: null }));
  expect(await screen.findByLabelText("Juniper was held inside")).toBeChecked();
  expect(screen.getByLabelText("Why Juniper was held inside")).toHaveValue("other");
  expect(screen.getByLabelText("I contacted a manager directly")).toBeChecked();
  expect(screen.getByLabelText("Who you contacted")).toHaveValue("Sam");
  expect(screen.getByLabelText("How you contacted them")).toHaveValue("in_person");
});

test("a recorded hold shows who was held inside, why, and the manager contact", async () => {
  mockRows = [task({ status: "skipped", execution: { outcome: "skipped", payload_actual: {
    horse_results: [{ horse_id: "h1", moved: false, held: true, held_reason: "missing_required_gear" }] },
    turnout_contact: { method: "phone", contacted_name: "Sam Manager", contacted_at: "2026-10-19T17:58:00+00:00",
      outcome: "Keep her in" } } })];
  render(view());
  const row = await screen.findByTestId("turnout-row-one");
  expect(within(row).queryByText("Juniper held inside: missing required gear")).toBeInTheDocument();
  expect(within(row).getByTestId("turnout-contact-one"))
    .toHaveTextContent(/Manager contacted by phone: Sam Manager, .+\. They said: Keep her in/);
  expect(within(row).getByText("Not completed — exception recorded")).toBeInTheDocument();
});

test("a contact time later than now keeps Save off and says why, so the server is never sent one it refuses",
  async () => {
    render(view()); await open(); holdJuniper(); explain();
    fireEvent.click(screen.getByLabelText("I contacted a manager directly"));
    fireEvent.change(screen.getByLabelText("How you contacted them"), { target: { value: "phone" } });
    fireEvent.change(screen.getByLabelText("Who you contacted"), { target: { value: "Sam Manager" } });
    fireEvent.change(screen.getByLabelText("What they said"), { target: { value: "Keep her in" } });
    fireEvent.change(screen.getByLabelText("When you contacted them"), { target: { value: "2999-01-01T09:00" } });
    const save = screen.getByRole("button", { name: "Save turnout record" });
    expect(save).toBeDisabled();
    expect(screen.getByText("The contact time can't be later than now.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("When you contacted them"), { target: { value: "2026-10-19T12:58" } });
    expect(save).toBeEnabled();
    expect(screen.queryByText("The contact time can't be later than now.")).not.toBeInTheDocument();
  });

// G-067: a turnout's note and reasons are typed once for every horse on it, so on a turnout with more than one horse
// the boxes say which owner reads them: one who may read every horse on it.
test("on a turnout with more than one horse, every note box says an owner reads it only if every horse is theirs",
  async () => {
  mockRows = [task({ linked_horse_ids: ["h1", "h2"] })]; render(view()); await open();
  holdJuniper();
  const hints = screen.getAllByTestId("owner-reads-hint");
  expect(hints).toHaveLength(4);   // Determination, Action taken, Reason and Additional notes
  hints.forEach(hint => {
    expect(hint).toHaveTextContent("An owner can read this only if every horse on the task is theirs.");
    expect(hint).not.toHaveTextContent("The horse's owner can read this.");
  });
});

test("on a turnout for one horse, the note box still says that horse's owner reads it", async () => {
  render(view()); await open();
  holdJuniper();
  screen.getAllByTestId("owner-reads-hint")
    .forEach(hint => expect(hint).toHaveTextContent("The horse's owner can read this."));
});
