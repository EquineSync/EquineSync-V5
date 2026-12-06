import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "../lib/api";
import TrainingWorkPlan from "./TrainingWorkPlan";
import TrainingWorkSession from "./TrainingWorkSession";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const today = "2026-11-23";
const actor = { id: "manager-a", role: "barn_manager", barn_id: "barn-a" };
const scope = { _expectedUser: actor.id, _expectedBarn: actor.barn_id };
const planningPath = "/training-work/planning-options";
const enrollment = {
  id: "enrollment-a", horse_id: "horse-a", horse_name: "Comet", label: "Groundwork program",
  effective_from: "2026-11-01", effective_to: null,
};
const work = {
  id: "work-a", version: 1, enrollment_id: enrollment.id, program_id: "program-a",
  horse_id: enrollment.horse_id, trainer_user_id: "trainer-a", date: today, slot: 1,
  planned_category: "ride", state: "open", completion: null,
};
const rosterPath = `/training-work/${work.id}/performer-options`;
const completePath = `/training-work/${work.id}/complete`;
const guest = { id: "guest-a", full_name: "Robin Guest" };
const current = { id: "groom-a", full_name: "Avery Groom" };
const page = (items, next_cursor = null) => ({ data: { items, next_cursor } });
const error = (status, detail) => ({ response: { status, data: { detail } } });
const plan = () => render(<TrainingWorkPlan user={actor} today={today} requestConfig={scope} />);
const session = () => within(screen.getByRole("region", { name: "Training session" }));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

function openSession() {
  render(<TrainingWorkSession row={work} requestConfig={scope} horseName={enrollment.horse_name}
    onUpdate={jest.fn()} onUnavailable={jest.fn()} onClose={jest.fn()} onBusyChange={jest.fn()} />);
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function expectCompletionUnavailable() {
  const save = session().queryByRole("button", { name: "Save completion" });
  if (save) {
    expect(save).toBeDisabled();
    fireEvent.submit(save.closest("form"));
  }
  expect(api.post).toHaveBeenCalledTimes(1);
}

beforeEach(() => jest.resetAllMocks());

test("R003 keyboard paging keeps focus in planning through loading and retry and returns it to the exhausted picker", async () => {
  const user = userEvent.setup();
  const continuation = deferred();
  const retryRead = deferred();
  const nextHorse = { ...enrollment, id: "enrollment-b", horse_id: "horse-b", horse_name: "Juniper" };
  api.get.mockResolvedValueOnce(page([enrollment], enrollment.id))
    .mockReturnValueOnce(continuation.promise).mockReturnValueOnce(retryRead.promise);
  plan();

  const more = await screen.findByRole("button", { name: /load more planning options/i });
  const planner = screen.getByRole("region", { name: "Plan day-assigned work" });
  more.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByText(/loading planning options/i)).toBeVisible();
  expect(planner).toContainElement(document.activeElement);

  await act(async () => { continuation.reject(error(503, "Temporary read failure")); });
  const retry = screen.getByRole("button", { name: "Try again" });
  expect(retry).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(screen.getByText(/loading planning options/i)).toBeVisible();
  expect(planner).toContainElement(document.activeElement);

  await act(async () => { retryRead.resolve(page([nextHorse])); });
  expect(screen.getByRole("combobox", { name: /^Horse(?:\s|$)/ })).toHaveFocus();
  expect(screen.getByRole("option", { name: "Juniper" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /load more planning options/i })).not.toBeInTheDocument();
  expect(api.get.mock.calls).toEqual([
    [planningPath, scope],
    [planningPath, { ...scope, params: { cursor: enrollment.id } }],
    [planningPath, { ...scope, params: { cursor: enrollment.id } }],
  ]);
});

test("R004 performer paging leaves focus where the user moved during the pending read", async () => {
  const user = userEvent.setup();
  const continuation = deferred();
  api.get.mockResolvedValueOnce(page([current], current.id)).mockReturnValueOnce(continuation.promise);
  openSession();

  const more = await screen.findByRole("button", { name: /load more performers/i });
  more.focus();
  await user.keyboard("{Enter}");
  expect(session().getByText(/loading performers/i)).toBeVisible();
  const returnButton = session().getByRole("button", { name: "Return to queue" });
  returnButton.focus();
  expect(returnButton).toHaveFocus();

  await act(async () => { continuation.resolve(page([guest])); });
  expect(session().getByRole("option", { name: guest.full_name })).toBeVisible();
  expect(returnButton).toHaveFocus();
  expect(api.get.mock.calls).toEqual([[rosterPath, scope], [rosterPath, { ...scope, params: { cursor: current.id } }]]);
  expect(api.post).not.toHaveBeenCalled();
});

test("R003 visually identical enrollment names on a complete list identify both choices and submit the selected ID", async () => {
  const prior = { ...enrollment, id: "enrollment-prior", effective_from: "2026-10-01", effective_to: "2026-10-31" };
  const chosen = { ...enrollment, label: "Groundwork   program" };
  api.get.mockResolvedValueOnce(page([chosen, prior]));
  api.post.mockResolvedValueOnce({ data: { items: [work], created_dates: [today] } });
  plan();

  await screen.findByRole("option", { name: "Comet", exact: true });
  change("Horse", enrollment.horse_id);
  const picker = screen.getByRole("combobox", { name: /^Enrollment(?:\s|$)/ });
  const choices = within(picker);
  expect(choices.queryByRole("option", { name: /Groundwork\s+program.*enrollment-prior/ })).toBeVisible();
  const option = choices.getByRole("option", { name: /Groundwork\s+program.*enrollment-a/ });
  expect(option).toHaveValue(chosen.id);
  await userEvent.setup().selectOptions(picker, option);
  change("Planned activity", "ride");
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Plan work" })); });

  expect(api.get.mock.calls).toEqual([[planningPath, scope]]);
  expect(api.post.mock.calls).toEqual([[`/training-enrollments/${chosen.id}/work`, {
    date: today, slot: 1, planned_category: "ride", request_id: expect.any(String),
  }, scope]]);
  expect(screen.getByText(`Work planned for ${today}.`)).toHaveFocus();
});

test("R004 an empty roster after a departed performer can be refreshed without losing the completion draft", async () => {
  const user = userEvent.setup();
  const refreshRead = deferred();
  const notes = "Steady transitions.";
  const segments = [{ category: "lunge", measured_minutes: 18 }, { category: "hand_walk" }];
  api.get.mockResolvedValueOnce(page([guest])).mockResolvedValueOnce(page([])).mockReturnValueOnce(refreshRead.promise);
  api.post.mockRejectedValueOnce(error(422, "The performer must be a current staff member of this barn."))
    .mockResolvedValueOnce({ data: { ...work, version: 2, state: "completed", suggested_update: `${today}: lunge 18 min, hand walk.`, completion: {
      performer_user_id: current.id, recorded_by_user_id: actor.id, recorded_at: `${today}T13:00:00Z`, notes, notes_pending: false,
      segments: [segments[0], { ...segments[1], measured_minutes: null }], brief_update: null,
    } } });
  openSession();

  await screen.findByRole("option", { name: guest.full_name });
  change("Actual performer", guest.id);
  change("Actual activity 1", "lunge");
  change("Measured minutes 1 (optional)", "18");
  await user.click(session().getByRole("button", { name: "Add segment" }));
  change("Actual activity 2", "hand_walk");
  change("Session notes (optional)", notes);
  await user.click(session().getByRole("button", { name: "Save completion" }));

  expect(await session().findByText(/no performers are available/i)).toBeVisible();
  expect(api.get.mock.calls).toEqual([[rosterPath, scope], [rosterPath, scope]]);
  expectCompletionUnavailable();
  const refresh = session().queryByRole("button", { name: /(?:refresh|reload) (?:actual )?performers|try again/i });
  expect(refresh).toBeVisible();
  refresh.focus();
  await user.keyboard("{Enter}");
  expect(session().getByText(/loading performers/i)).toBeVisible();
  expectCompletionUnavailable();
  expect(api.get.mock.calls).toEqual([[rosterPath, scope], [rosterPath, scope], [rosterPath, scope]]);

  await act(async () => { refreshRead.resolve(page([current])); });
  expect(session().queryByRole("option", { name: guest.full_name })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Actual performer")).toHaveValue("");
  expect(screen.getByLabelText("Actual activity 1")).toHaveValue("lunge");
  expect(screen.getByLabelText("Measured minutes 1 (optional)")).toHaveValue(18);
  expect(screen.getByLabelText("Actual activity 2")).toHaveValue("hand_walk");
  expect(screen.getByLabelText("Session notes (optional)")).toHaveValue(notes);
  expect(session().getByRole("button", { name: "Save completion" })).toBeDisabled();
  await user.selectOptions(screen.getByLabelText("Actual performer"), current.id);
  await user.click(session().getByRole("button", { name: "Save completion" }));

  expect(api.post.mock.calls).toEqual([guest.id, current.id].map(performer => [completePath, {
    version: work.version, performer_user_id: performer, segments, notes, request_id: expect.any(String),
  }, scope]));
  expect(await session().findByText("Completion saved.")).toHaveFocus();
});

test.each([
  ["focuses the empty status", false],
  ["preserves focus on the outside button", true],
])("R003 %s after an empty planning retry", async (_outcome, movedFocus) => {
  const user = userEvent.setup();
  const retryRead = deferred();
  api.get.mockRejectedValueOnce(error(503, "Temporary read failure")).mockReturnValueOnce(retryRead.promise);
  render(<>
    <TrainingWorkPlan user={actor} today={today} requestConfig={scope} />
    <button type="button">Outside planning</button>
  </>);

  const retry = await screen.findByRole("button", { name: "Try again" });
  retry.focus();
  await user.keyboard("{Enter}");
  expect(await screen.findByText(/loading planning options/i)).toBeVisible();
  const outside = screen.getByRole("button", { name: "Outside planning" });
  if (movedFocus) {
    await user.tab();
    expect(outside).toHaveFocus();
  }

  await act(async () => { retryRead.resolve(page([])); });
  const empty = await screen.findByText("No horses are available to plan work.");
  expect(empty).toHaveAttribute("role", "status");
  expect(movedFocus ? outside : empty).toHaveFocus();
  expect(api.get.mock.calls).toEqual([[planningPath, scope], [planningPath, scope]]);
});
