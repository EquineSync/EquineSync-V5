import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import Training from "./Training";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: value => value }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainingLogDraft", () => () => null);

const day = "2026-11-23";
const trainer = { id: "trainer-a", role: "trainer", barn_id: "barn-a" };
const scope = { _expectedUser: trainer.id, _expectedBarn: trainer.barn_id };
const planningPath = "/training-work/planning-options";
const performersPath = work => `/training-work/${work.id}/performer-options`;
const open = {
  id: "work-a", horse_id: "horse-a", trainer_user_id: trainer.id, date: day, slot: 1,
  state: "open", version: 1, planned_category: "ride", carried_from_earlier_day: false,
};
const other = { ...open, id: "work-b", slot: 2 };
const barnPerformer = { id: "trainer-a", full_name: "Avery" };
const guest = { id: "guest-groom", full_name: "Visiting Groom" };
const option = {
  id: "enrollment-a", horse_id: "horse-a", horse_name: "Comet", label: "Current program",
  effective_from: day, effective_to: null,
};
const historical = {
  id: "enrollment-ended", horse_id: "horse-b", horse_name: "Juniper", label: "Earlier program",
  effective_from: "2026-11-09", effective_to: "2026-11-17",
};
const reply = (items, next_cursor = null) => ({ data: { items, next_cursor } });
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const click = button => act(async () => { fireEvent.click(button); });
const findButton = name => screen.findByRole("button", { name });
const calls = path => api.get.mock.calls.filter(([url]) => url === path);

function mount(answerOptions, { rows = [open], programsOn = true } = {}) {
  useAuth.mockReturnValue({ user: trainer });
  api.get.mockImplementation(async (url, config) => {
    switch (url) {
      case "/training": return { data: [] };
      case "/staff-portal/staff-directory": return reply([]);
      case "/horses": return { data: [{ id: "horse-a", name: "Comet" }] };
      case "/trainer/directory": return reply([barnPerformer]);
      case "/training-programs":
        if (!programsOn) throw Object.assign(new Error("Unavailable"), { response: { status: 404 } });
        return { data: { items: [] } };
      case "/training/loggable-horses": return { data: { date: day, restricted: false, horse_ids: null } };
      case "/training-work/queue": return { data: {
        date: config.params.date, open: rows, outside_enrollment: [], settled_for_this_day: [], truncated: false,
      } };
      case "/horses/horse-a/training-enrollments":
        return { data: { horse_id: "horse-a", items: [{
          id: option.id, horse_id: "horse-a", trainer_user_id: trainer.id, state: "accepted",
          terms: { name: option.label }, effective_from: option.effective_from, effective_to: option.effective_to,
        }] } };
      default: return answerOptions(url, config);
    }
  });
  return render(<MemoryRouter initialEntries={["/training"]}><Training /></MemoryRouter>);
}

async function openQueue() {
  await click(await findButton("Training work"));
}

beforeEach(() => jest.resetAllMocks());

test("R003 the ordinary planner continues to a returned ended enrollment and plans on its inclusive end date", async () => {
  mount((url, config) => {
    if (url !== planningPath) throw new Error("Unexpected options read");
    return config.params?.cursor === "later" ? reply([historical]) : reply([option], "later");
  });
  await openQueue();
  await click(await findButton("Plan day-assigned work"));
  expect(calls(planningPath)).toEqual([[planningPath, expect.objectContaining(scope)]]);
  expect(screen.queryByRole("option", { name: "Juniper" })).not.toBeInTheDocument();
  await click(await findButton(/load more/i));
  expect(calls(planningPath)[1]).toEqual([planningPath, expect.objectContaining({
    ...scope, params: expect.objectContaining({ cursor: "later" }),
  })]);
  expect(screen.queryByRole("option", { name: "Comet" })).toBeVisible();
  change("Horse", historical.horse_id);
  change("Enrollment", historical.id);
  const date = screen.getByLabelText("Work date");
  expect(date).toHaveAttribute("min", historical.effective_from);
  expect(date).toHaveAttribute("max", historical.effective_to);
  change("Work date", historical.effective_to);
  change("Planned activity", "lunge");
  api.post.mockResolvedValue({ data: {
    items: [{ ...open, enrollment_id: historical.id, horse_id: historical.horse_id,
      date: historical.effective_to, planned_category: "lunge" }],
    created_dates: [historical.effective_to],
  } });
  await click(await findButton("Plan work"));
  expect(api.post.mock.calls).toEqual([[`/training-enrollments/${historical.id}/work`, {
    date: historical.effective_to, slot: 1, planned_category: "lunge", request_id: expect.any(String),
  }, scope]]);
});

test("R003 a former actor's delayed planning page cannot populate the next Training workspace", async () => {
  let finishOld;
  const pending = new Promise(resolve => { finishOld = resolve; });
  const next = { id: "trainer-next", role: "trainer", barn_id: "barn-next" };
  const view = mount((url, config) => {
    if (url !== planningPath) throw new Error("Unexpected options read");
    return config._expectedUser === trainer.id ? pending : reply([]);
  });
  await openQueue();
  await click(await findButton("Plan day-assigned work"));
  expect(calls(planningPath)).toHaveLength(1);
  useAuth.mockReturnValue({ user: next });
  view.rerender(<MemoryRouter initialEntries={["/training"]}><Training /></MemoryRouter>);
  await openQueue();
  await click(await findButton("Plan day-assigned work"));
  expect(calls(planningPath)[1]).toEqual([planningPath, expect.objectContaining({
    _expectedUser: next.id, _expectedBarn: next.barn_id,
  })]);
  await act(async () => finishOld(reply([option])));
  expect(screen.queryByRole("option", { name: "Comet" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("R004 completing from the queue picks a later-page guest performer separately from the recorder", async () => {
  mount((url, config) => {
    if (url !== performersPath(open)) throw new Error("Unexpected options read");
    return config.params?.cursor === "guests" ? reply([guest]) : reply([barnPerformer], "guests");
  });
  await openQueue();
  const generalReads = calls("/staff-portal/staff-directory").length;
  await click(await findButton(/record completion for comet.*slot 1/i));
  expect(calls(performersPath(open))).toEqual([[performersPath(open), expect.objectContaining(scope)]]);
  expect(screen.getByLabelText("Actual performer")).toHaveValue("");
  await click(await findButton(/load more/i));
  expect(calls(performersPath(open))[1]).toEqual([performersPath(open), expect.objectContaining({
    ...scope, params: expect.objectContaining({ cursor: "guests" }),
  })]);
  expect(screen.queryByRole("option", { name: "Avery" })).toBeVisible();
  expect(calls("/staff-portal/staff-directory")).toHaveLength(generalReads);
  expect(calls("/trainer/directory")).toHaveLength(0);
  change("Actual performer", guest.id);
  change("Actual activity 1", "hand_walk");
  api.post.mockResolvedValue({ data: {
    ...open, version: 2, state: "completed", suggested_update: day + ": hand walk.",
    completion: { performer_user_id: guest.id, recorded_by_user_id: trainer.id, notes_pending: true, notes: null,
      segments: [{ category: "hand_walk", measured_minutes: null }], brief_update: null },
  } });
  await click(await findButton("Save completion"));
  expect(api.post.mock.calls).toEqual([[`/training-work/${open.id}/complete`, {
    version: open.version, request_id: expect.any(String), performer_user_id: guest.id,
    segments: [{ category: "hand_walk" }],
  }, scope]]);
  expect(screen.getByText("Recorded performer · Visiting Groom")).toBeVisible();
  expect(screen.getByText("Notes pending")).toBeVisible();
  expect(screen.getByText("Completion saved.")).toHaveFocus();
});

test("R004 a late performer page is scoped to its original queue selection", async () => {
  let finishOld;
  const pending = new Promise(resolve => { finishOld = resolve; });
  mount(url => {
    if (url === performersPath(open)) return pending;
    if (url === performersPath(other)) return reply([barnPerformer]);
    throw new Error("Unexpected options read");
  }, { rows: [open, other] });
  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  expect(calls(performersPath(open))).toHaveLength(1);
  await click(await findButton("Return to queue"));
  await click(await findButton(/record completion for comet.*slot 2/i));
  expect(calls(performersPath(other))).toEqual([[performersPath(other), expect.objectContaining(scope)]]);
  await act(async () => finishOld(reply([guest])));
  expect(screen.queryByRole("option", { name: "Avery" })).toBeVisible();
  expect(screen.queryByRole("option", { name: "Visiting Groom" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Actual performer")).toHaveValue("");
  expect(api.post).not.toHaveBeenCalled();
});

test("R003 and R004 the programs switch refusal leaves both option surfaces closed", async () => {
  mount(() => { throw new Error("Option reads must stay closed"); }, { programsOn: false });
  await act(async () => {});
  expect(calls("/training-programs")).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Training work" })).not.toBeInTheDocument();
  expect(calls(planningPath)).toHaveLength(0);
  expect(calls(performersPath(open))).toHaveLength(0);
});

function chooseVisibleOption(label, name) {
  const select = screen.getByLabelText(label);
  const selected = within(select).getByRole("option", { name });
  fireEvent.change(select, { target: { value: selected.value } });
}

test("R003 same-named horses on different pages have distinct visible choices bound to the selected enrollment", async () => {
  const earlier = { ...historical, id: "enrollment-a-previous", horse_id: option.horse_id,
    horse_name: option.horse_name, label: "Earlier Comet program" };
  const otherComet = { ...option, id: "enrollment-b", horse_id: "horse-b", label: "Second Comet program" };
  const juniper = { ...historical, horse_id: "horse-c" };
  mount((url, config) => {
    if (url !== planningPath) throw new Error("Unexpected options read");
    return config.params?.cursor === earlier.id ? reply([otherComet, juniper]) : reply([option, earlier], earlier.id);
  });

  await openQueue();
  await click(await findButton("Plan day-assigned work"));
  const horses = within(screen.getByLabelText("Horse"));
  // Two enrollments for the first horse still make a single, unqualified horse choice.
  expect(horses.getAllByRole("option")).toHaveLength(2);
  chooseVisibleOption("Horse", "Comet");
  const firstEnrollments = within(screen.getByLabelText("Enrollment"));
  expect(firstEnrollments.getByRole("option", { name: option.label })).toBeVisible();
  expect(firstEnrollments.getByRole("option", { name: earlier.label })).toBeVisible();
  await click(await findButton(/load more/i));
  expect(calls(planningPath)[1]).toEqual([planningPath, { ...scope, params: { cursor: earlier.id } }]);
  expect(horses.getByRole("option", { name: "Juniper", exact: true })).toBeVisible();
  expect(horses.getAllByRole("option")).toHaveLength(4);
  expect(screen.getByLabelText("Horse")).toHaveValue(option.horse_id);
  const cometChoices = horses.getAllByRole("option", { name: /Comet/ }).map(choice => choice.textContent);
  expect(cometChoices).toEqual(expect.arrayContaining([
    expect.stringMatching(/Comet.*horse-a/), expect.stringMatching(/Comet.*horse-b/),
  ]));

  chooseVisibleOption("Horse", /Comet.*horse-b/);
  chooseVisibleOption("Enrollment", otherComet.label);
  change("Planned activity", "lunge");
  api.post.mockResolvedValue({ data: {
    items: [{ ...open, enrollment_id: otherComet.id, horse_id: otherComet.horse_id, planned_category: "lunge" }],
    created_dates: [day],
  } });
  await click(await findButton("Plan work"));
  expect(api.post.mock.calls).toEqual([[`/training-enrollments/${otherComet.id}/work`, {
    date: day, slot: 1, planned_category: "lunge", request_id: expect.any(String),
  }, scope]]);
  expect(screen.getByText(`Work planned for ${day}.`)).toHaveFocus();
});

test("R004 same-named performers on different pages have distinct visible choices bound to the selected performer", async () => {
  const visitingAvery = { id: "visiting-groom", full_name: barnPerformer.full_name };
  const morgan = { id: "working-student", full_name: "Morgan" };
  const path = performersPath(open);
  mount((url, config) => {
    if (url !== path) throw new Error("Unexpected options read");
    return config.params?.cursor === barnPerformer.id ? reply([visitingAvery, morgan]) : reply([barnPerformer], barnPerformer.id);
  });

  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  chooseVisibleOption("Actual performer", "Avery");
  await click(await findButton(/load more/i));
  expect(calls(path)[1]).toEqual([path, { ...scope, params: { cursor: barnPerformer.id } }]);
  expect(screen.getByLabelText("Actual performer")).toHaveValue(barnPerformer.id);
  const people = within(screen.getByLabelText("Actual performer"));
  expect(people.getByRole("option", { name: "Morgan", exact: true })).toBeVisible();
  const averyChoices = people.getAllByRole("option", { name: /Avery/ }).map(choice => choice.textContent);
  expect(averyChoices).toEqual(expect.arrayContaining([
    expect.stringMatching(/Avery.*trainer-a/), expect.stringMatching(/Avery.*visiting-groom/),
  ]));

  chooseVisibleOption("Actual performer", /Avery.*visiting-groom/);
  change("Actual activity 1", "hand_walk");
  api.post.mockResolvedValue({ data: {
    ...open, version: 2, state: "completed", suggested_update: day + ": hand walk.",
    completion: { performer_user_id: visitingAvery.id, recorded_by_user_id: trainer.id,
      notes_pending: true, notes: null, segments: [{ category: "hand_walk", measured_minutes: null }], brief_update: null },
  } });
  await click(await findButton("Save completion"));
  expect(api.post.mock.calls).toEqual([[`/training-work/${open.id}/complete`, {
    version: open.version, request_id: expect.any(String), performer_user_id: visitingAvery.id,
    segments: [{ category: "hand_walk" }],
  }, scope]]);
  expect(screen.getByText("Completion saved.")).toHaveFocus();
});
