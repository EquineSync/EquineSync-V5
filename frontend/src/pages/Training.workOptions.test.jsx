import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import Training from "./Training";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() }, fmtDate: value => value }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../components/TrainingLogDraft", () => () => null);

const day = "2026-11-23";
const trainer = { id: "trainer-a", role: "trainer", barn_id: "barn-a" };
const scope = { _expectedUser: trainer.id, _expectedBarn: trainer.barn_id };
const planningPath = "/training-work/planning-options";
const queuePath = "/training-work/queue";
const performersPath = work => `/training-work/${work.id}/performer-options`;
const open = {
  id: "work-a", horse_id: "horse-a", trainer_user_id: trainer.id, date: day, slot: 1,
  state: "open", version: 1, planned_category: "ride", carried_from_earlier_day: false,
};
const other = { ...open, id: "work-b", slot: 2 };
const barnPerformer = { id: "trainer-a", full_name: "Avery" };
const refused = (status, detail) => Object.assign(new Error("Request failed"), { response: { status, data: { detail } } });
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

function mount(answerOptions, { rows = [open], programsOn = true,
  queue = date => ({ date, open: rows, outside_enrollment: [], settled_for_this_day: [], truncated: false }) } = {}) {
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
      case queuePath: return { data: queue(config.params.date) };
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
  // Two enrollments for the first horse still make a single choice on the partial page.
  expect(horses.getAllByRole("option")).toHaveLength(2);
  expect(horses.queryByRole("option", { name: /Comet.*horse-a/ })).toBeVisible();
  chooseVisibleOption("Horse", /Comet.*horse-a/);
  expect(screen.getByLabelText("Horse")).toHaveValue(option.horse_id);
  await click(await findButton(/load more/i));
  expect(calls(planningPath)[1]).toEqual([planningPath, { ...scope, params: { cursor: earlier.id } }]);
  expect(horses.getByRole("option", { name: "Juniper", exact: true })).toBeVisible();
  expect(horses.getAllByRole("option")).toHaveLength(4);
  expect(screen.getByLabelText("Horse")).toHaveValue(option.horse_id);
  const firstEnrollments = within(screen.getByLabelText("Enrollment"));
  expect(firstEnrollments.getByRole("option", { name: option.label })).toBeVisible();
  expect(firstEnrollments.getByRole("option", { name: earlier.label })).toBeVisible();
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

test("R003 a first-page historical enrollment is identifiable before a same-label period loads", async () => {
  const first = { ...historical, id: "enrollment-01", horse_id: option.horse_id, horse_name: option.horse_name };
  const second = {
    ...first, id: "enrollment-02", effective_from: "2026-11-18", effective_to: "2026-11-21",
  };
  mount((url, config) => {
    if (url !== planningPath) throw new Error("Unexpected options read");
    return config.params?.cursor === first.id ? reply([second]) : reply([first], first.id);
  });

  await openQueue();
  await click(await findButton("Plan day-assigned work"));
  chooseVisibleOption("Horse", /Comet.*horse-a/);
  const enrollments = within(screen.getByLabelText("Enrollment"));
  const firstChoice = /Earlier program.*(?:enrollment-01|2026-11-09.*2026-11-17)/;
  expect(enrollments.queryByRole("option", { name: firstChoice })).toBeVisible();
  chooseVisibleOption("Enrollment", firstChoice);
  expect(screen.getByLabelText("Enrollment")).toHaveValue(first.id);
  change("Work date", first.effective_to);
  change("Planned activity", "lunge");
  api.post.mockResolvedValue({ data: {
    items: [{ ...open, enrollment_id: first.id, date: first.effective_to, planned_category: "lunge" }],
    created_dates: [first.effective_to],
  } });
  await click(await findButton("Plan work"));
  expect(calls(planningPath)).toEqual([[planningPath, scope]]);
  expect(api.post.mock.calls).toEqual([[`/training-enrollments/${first.id}/work`, {
    date: first.effective_to, slot: 1, planned_category: "lunge", request_id: expect.any(String),
  }, scope]]);
  expect(screen.getByText(`Work planned for ${first.effective_to}.`)).toHaveFocus();

  await click(await findButton(/load more/i));
  expect(enrollments.getByRole("option", { name: firstChoice })).toBeVisible();
  expect(enrollments.getByRole("option", { name: /Earlier program.*(?:enrollment-02|2026-11-18.*2026-11-21)/ })).toBeVisible();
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
  const people = within(screen.getByLabelText("Actual performer"));
  expect(people.queryByRole("option", { name: /Avery.*trainer-a/ })).toBeVisible();
  chooseVisibleOption("Actual performer", /Avery.*trainer-a/);
  expect(screen.getByLabelText("Actual performer")).toHaveValue(barnPerformer.id);
  await click(await findButton(/load more/i));
  expect(calls(path)[1]).toEqual([path, { ...scope, params: { cursor: barnPerformer.id } }]);
  expect(screen.getByLabelText("Actual performer")).toHaveValue(barnPerformer.id);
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
  expect(screen.queryByText(/Recorded performer.*Avery.*visiting-groom/)).toBeVisible();
});

test("R003 planning from a historical review day defaults to that day and returns its new work in the queue", async () => {
  const reviewDate = "2026-11-20";
  const enrollment = { ...option, effective_from: "2026-11-17" };
  let planned;
  mount(url => {
    if (url !== planningPath) throw new Error("Unexpected options read");
    return reply([enrollment]);
  }, { queue: date => ({
    date, open: planned && planned.date <= date ? [{ ...planned, carried_from_earlier_day: planned.date < date }] : [],
    outside_enrollment: [], settled_for_this_day: [], truncated: false,
  }) });
  api.post.mockImplementation(async (_path, fields) => {
    planned = { ...open, enrollment_id: enrollment.id, date: fields.date, planned_category: fields.planned_category };
    return { data: { items: [planned], created_dates: [planned.date] } };
  });

  await openQueue();
  change("Review day", reviewDate);
  await click(await findButton("Plan day-assigned work"));
  chooseVisibleOption("Horse", "Comet");
  chooseVisibleOption("Enrollment", enrollment.label);
  expect(screen.getByLabelText("Work date")).toHaveValue(reviewDate);
  change("Planned activity", "lunge");
  await click(await findButton("Plan work"));
  expect(api.post.mock.calls).toEqual([[`/training-enrollments/${enrollment.id}/work`, {
    date: reviewDate, slot: 1, planned_category: "lunge", request_id: expect.any(String),
  }, scope]]);
  const queue = within(await screen.findByRole("region", { name: "Open work for this day" }));
  expect(await queue.findByRole("button", { name: `Record completion for Comet, ${reviewDate}, slot 1` })).toBeVisible();
  expect(queue.getByText("Planned activity · Lunge")).toBeVisible();
  expect(screen.getByLabelText("Review day")).toHaveValue(reviewDate);
});

const savedNotes = "Kept a steady rhythm.";
const handWalk = [{ category: "hand_walk", measured_minutes: null }];
const completedWork = (performer, notes = null, version = 2, minutes = null) => ({
  ...open, version, state: "completed", suggested_update: day + (minutes ? `: hand walk ${minutes} min.` : ": hand walk."),
  completion: { performer_user_id: performer.id, recorded_by_user_id: trainer.id,
    segments: minutes === null ? handWalk : [{ category: "hand_walk", measured_minutes: minutes }],
    notes_pending: notes === null, notes, brief_update: null },
});
const completionPath = `/training-work/${open.id}/complete`;

test("R004 a qualified first-page performer can be selected and confirmed without loading another page", async () => {
  const second = { ...barnPerformer, id: "visiting-groom" };
  const path = performersPath(open);
  mount((url, config) => {
    expect(url).toBe(path);
    return config.params?.cursor ? reply([second]) : reply([barnPerformer], barnPerformer.id);
  });
  api.post.mockResolvedValue({ data: completedWork(barnPerformer) });

  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  const label = /Avery.*trainer-a/;
  expect(screen.queryByRole("option", { name: label })).toBeVisible();
  chooseVisibleOption("Actual performer", label);
  change("Actual activity 1", "hand_walk");
  await click(await findButton("Save completion"));
  expect(calls(path)).toEqual([[path, scope]]);
  expect(api.post.mock.calls).toEqual([[completionPath, {
    version: open.version, request_id: expect.any(String), performer_user_id: barnPerformer.id,
    segments: [{ category: "hand_walk" }],
  }, scope]]);
  expect(screen.getByText("Completion saved.")).toHaveFocus();
  expect(screen.getByText(/Recorded performer.*Avery.*trainer-a/)).toBeVisible();
});

test("R004 a lapsed performer refreshes in place without losing actuals or notes and a current choice can save", async () => {
  let guestCurrent = true;
  const path = performersPath(open);
  mount(url => {
    if (url !== path) throw new Error("Unexpected options read");
    return reply(guestCurrent ? [barnPerformer, guest] : [barnPerformer]);
  });
  api.post.mockImplementationOnce(async () => {
    throw refused(422, "The performer must be a current staff member of this barn.");
  }).mockResolvedValueOnce({ data: completedWork(barnPerformer, savedNotes, 2, 18) });

  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  chooseVisibleOption("Actual performer", guest.full_name);
  change("Actual activity 1", "hand_walk");
  change("Measured minutes 1 (optional)", "18");
  change("Session notes (optional)", savedNotes);
  guestCurrent = false;
  await click(await findButton("Save completion"));
  const refresh = screen.queryByRole("button", { name: /(?:refresh|reload) (?:actual )?performers/i });
  if (refresh) await click(refresh);
  expect(calls(path)).toEqual([[path, scope], [path, scope]]);
  expect(screen.queryByRole("option", { name: guest.full_name })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Actual performer")).not.toHaveValue(guest.id);
  expect(screen.getByLabelText("Actual activity 1")).toHaveValue("hand_walk");
  expect(screen.getByLabelText("Measured minutes 1 (optional)")).toHaveValue(18);
  expect(screen.getByLabelText("Session notes (optional)")).toHaveValue(savedNotes);
  expect(api.post).toHaveBeenCalledTimes(1);

  chooseVisibleOption("Actual performer", barnPerformer.full_name);
  await click(await findButton("Save completion"));
  const fields = { version: open.version, segments: [{ category: "hand_walk", measured_minutes: 18 }], notes: savedNotes };
  expect(api.post.mock.calls).toEqual([
    [completionPath, { ...fields, performer_user_id: guest.id, request_id: expect.any(String) }, scope],
    [completionPath, { ...fields, performer_user_id: barnPerformer.id, request_id: expect.any(String) }, scope],
  ]);
  expect(api.post.mock.calls[0][1].request_id).not.toBe(api.post.mock.calls[1][1].request_id);
  expect(screen.getByText("Completion saved.")).toHaveFocus();
});

test("R005 a completion replay after later notes guides review of current work without another completion", async () => {
  const laterNotes = "Notes added by the staff member reviewing the saved session.";
  const current = completedWork(guest, laterNotes, 3);
  let committed = false;
  mount(url => {
    if (url !== performersPath(open)) throw new Error("Unexpected options read");
    return reply([guest]);
  }, { queue: date => ({
    date, open: committed ? [] : [open], outside_enrollment: [], settled_for_this_day: committed && current.date === date ? [current] : [], truncated: false,
  }) });
  api.post.mockImplementationOnce(async () => {
    committed = true;
    throw new Error("Connection closed after commit");
  }).mockResolvedValueOnce({ data: current });

  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  chooseVisibleOption("Actual performer", guest.full_name);
  change("Actual activity 1", "hand_walk");
  await click(await findButton("Save completion"));
  expect(screen.getByText("The save could not be confirmed. Try again.")).toBeVisible();
  await click(await findButton("Save completion"));
  expect(api.post.mock.calls).toHaveLength(2);
  expect(api.post.mock.calls[0][0]).toBe(completionPath);
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
  expect(screen.queryByText(/return to the queue to review|review (?:the )?current (?:session|work|record)/i)).toBeVisible();
  expect(screen.queryByText("Completion saved.")).not.toBeInTheDocument();
  const completion = screen.queryByRole("button", { name: "Save completion" });
  if (completion) expect(completion).toBeDisabled();

  await click(await findButton("Return to queue"));
  await click(await findButton(/review session for comet.*slot 1/i));
  expect(screen.getByText(laterNotes)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.put).not.toHaveBeenCalled();
});

test("R004 a freshly reopened completion displays the performer and recorder from the dated queue", async () => {
  const completed = {
    ...completedWork(guest),
    staff_attribution: { performer_name: guest.full_name, recorder_name: "Recording Trainer" },
  };
  mount(() => { throw new Error("Unexpected options read"); }, { queue: date => ({
    date, open: [], outside_enrollment: [], settled_for_this_day: completed.date === date ? [completed] : [], truncated: false,
  }) });
  await openQueue();
  await click(await findButton(/review session for comet.*slot 1/i));
  expect(screen.getByText("Recorded performer · Visiting Groom")).toBeVisible();
  expect(screen.getByText("Recorded by · Recording Trainer")).toBeVisible();
  expect(calls(performersPath(open))).toHaveLength(0);

  api.put.mockResolvedValue({ data: completedWork(guest, savedNotes, 3) });
  change("Session notes", savedNotes);
  await click(await findButton("Save notes"));
  expect(screen.getByText("Recorded performer · Visiting Groom")).toBeVisible();
  expect(screen.getByText("Recorded by · Recording Trainer")).toBeVisible();
});

test("R004 the same person can still be displayed in each separately labelled role", async () => {
  const completed = {
    ...completedWork(barnPerformer),
    staff_attribution: { performer_name: "Avery", recorder_name: "Avery" },
  };
  mount(() => { throw new Error("Unexpected options read"); }, { queue: date => ({
    date, open: [], outside_enrollment: [], settled_for_this_day: completed.date === date ? [completed] : [], truncated: false,
  }) });
  await openQueue();
  await click(await findButton(/review session for comet.*slot 1/i));
  expect(screen.getByText("Recorded performer · Avery")).toBeVisible();
  expect(screen.getByText("Recorded by · Avery")).toBeVisible();
  expect(screen.queryByText(/different people with the same name/i)).not.toBeInTheDocument();
});

test.each([
  ["Avery Stone", "avery  stone"],
  ["José Stone", "Jose\u0301 Stone"],
])("R004 distinguishes different recorded identities named %s and %s", async (performer, recorder) => {
  const completed = {
    ...completedWork(guest),
    staff_attribution: { performer_name: performer, recorder_name: recorder },
  };
  mount(() => { throw new Error("Unexpected options read"); }, { queue: date => ({
    date, open: [], outside_enrollment: [], settled_for_this_day: completed.date === date ? [completed] : [], truncated: false,
  }) });
  await openQueue();
  await click(await findButton(/review session for comet.*slot 1/i));
  expect(screen.getByText(`Recorded performer · ${performer}`)).toBeVisible();
  expect(screen.getByText(`Recorded by · ${recorder.replace(/\s+/g, " ")}`)).toBeVisible();
  expect(screen.getByText("The performer and recorder are different people with the same name.")).toBeVisible();
});

test("R005 missing labels keep the notes draft independent of any directory read", async () => {
  const completed = completedWork(guest);
  mount(() => { throw new Error("Unexpected options read"); }, { queue: date => ({
    date, open: [], outside_enrollment: [], settled_for_this_day: completed.date === date ? [completed] : [], truncated: false,
  }) });
  await openQueue();
  const directoryReads = calls("/staff-portal/staff-directory").length;
  await click(await findButton(/review session for comet.*slot 1/i));
  change("Session notes", savedNotes);
  expect(calls("/trainer/directory")).toHaveLength(0);
  expect(calls("/staff-portal/staff-directory")).toHaveLength(directoryReads);
  expect(screen.queryByDisplayValue(savedNotes)).toBeVisible();
  expect(screen.getByText("Recorded performer · Name unavailable")).toBeVisible();
  expect(screen.getByText("Recorded by · Name unavailable")).toBeVisible();
  expect(screen.queryByText(guest.id, { exact: false })).not.toBeInTheDocument();

  api.put.mockResolvedValue({ data: completedWork(guest, savedNotes, 3) });
  await click(await findButton("Save notes"));
  expect(api.put.mock.calls).toEqual([[`/training-work/${open.id}/notes`, {
    version: 2, request_id: expect.any(String), notes: savedNotes,
  }, scope]]);
  expect(screen.getByText("Session notes saved.")).toHaveFocus();
  expect(api.post).not.toHaveBeenCalled();
});

const recoveryName = /(?:return|back) to (?:the )?queue|(?:refresh|reload) .*?(?:queue|training work)|try again/i;
const neutralRefusal = /(?:training work|(?:training )?session|work record|this work)(?: is)? unavailable/i;
const sensitiveDetail = "Private refusal detail";

test("R004 an ended sign-in from performer options clears the selected work and offers no recovery read", async () => {
  mount(url => {
    expect(url).toBe(performersPath(open));
    throw refused(401, "Session ended");
  }, { rows: [open, other] });
  await openQueue();
  await click(await findButton(/record completion for comet.*slot 1/i));
  expect(screen.getByRole("link", { name: "Sign in again" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Training session" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /record completion/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: recoveryName })).not.toBeInTheDocument();
  expect(calls(queuePath)).toEqual([[queuePath, { ...scope, params: { date: day } }]]);
  expect(api.post).not.toHaveBeenCalled();
});

test("R005 a refused notes command clears the draft and reloads the queue before offering another work record", async () => {
  let mayReview = true;
  const completed = completedWork(guest);
  mount(url => {
    expect(url).toBe(performersPath(other));
    return reply([barnPerformer]);
  }, { queue: date => ({
    date, open: mayReview ? [] : [other], outside_enrollment: [],
    settled_for_this_day: mayReview && completed.date === date ? [completed] : [], truncated: false,
  }) });
  api.put.mockImplementationOnce(async () => {
    mayReview = false;
    throw refused(403, sensitiveDetail);
  });
  await openQueue();
  await click(await findButton(/review session for comet.*slot 1/i));
  change("Session notes", savedNotes);
  await click(await findButton("Save notes"));
  expect(screen.getByText(neutralRefusal)).toBeVisible();
  expect(screen.queryByDisplayValue(savedNotes)).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Training session" })).not.toBeInTheDocument();
  expect(screen.queryByText(sensitiveDetail)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /record completion|review session/i })).not.toBeInTheDocument();
  expect(api.put).toHaveBeenCalledTimes(1);
  const recover = screen.queryByRole("button", { name: recoveryName });
  expect(recover).toBeVisible();
  await click(recover);
  expect(calls(queuePath)).toEqual(Array.from({ length: 2 }, () => [queuePath, { ...scope, params: { date: day } }]));
  await click(await findButton(/record completion for comet.*slot 2/i));
  expect(calls(performersPath(other))).toEqual([[performersPath(other), scope]]);
  expect(screen.queryByDisplayValue(savedNotes)).not.toBeInTheDocument();
  expect(api.put).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
});

test.each([[200, null], [403, neutralRefusal], [401, "Sign in again"]])(
  "R004 a refused work roster rereads the queue and respects its %i response", async (status, terminal) => {
    let rosterRefused = false;
    mount(url => {
      if (url === performersPath(open)) {
        rosterRefused = true;
        throw refused(404, "Work not found");
      }
      expect(url).toBe(performersPath(other));
      return reply([barnPerformer]);
    }, { queue: date => {
      if (rosterRefused && terminal) throw refused(status, sensitiveDetail);
      return { date, open: rosterRefused ? [other] : [open], outside_enrollment: [], settled_for_this_day: [], truncated: false };
    } });
    await openQueue();
    await click(await findButton(/record completion for comet.*slot 1/i));
    expect(screen.getByText(neutralRefusal)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Training session" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /record completion/i })).not.toBeInTheDocument();
    const recover = screen.queryByRole("button", { name: recoveryName });
    expect(recover).toBeVisible();
    await click(recover);
    expect(calls(queuePath)).toEqual(Array.from({ length: 2 }, () => [queuePath, { ...scope, params: { date: day } }]));
    if (terminal) {
      expect(screen.getByText(terminal)).toBeVisible();
      expect(screen.queryByText(sensitiveDetail)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /record completion/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: recoveryName })).not.toBeInTheDocument();
    } else {
      await click(await findButton(/record completion for comet.*slot 2/i));
      expect(calls(performersPath(other))).toEqual([[performersPath(other), scope]]);
    }
    expect(api.post).not.toHaveBeenCalled();
    expect(api.put).not.toHaveBeenCalled();
  },
);
