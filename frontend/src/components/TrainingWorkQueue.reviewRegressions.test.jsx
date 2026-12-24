import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import TrainingWorkQueue from "./TrainingWorkQueue";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));

const today = "2026-11-23";
const earlier = "2026-11-20";
const trainer = { id: "trainer-a", role: "trainer", barn_id: "barn-a" };
const scope = { _expectedUser: trainer.id, _expectedBarn: trainer.barn_id };
const queuePath = "/training-work/queue";
const performer = { id: "groom-a", full_name: "Robin" };
const replacement = { id: "groom-b", full_name: "Morgan" };
const staff = { id: "manager-a" };
const at = today + "T13:00:00Z";
const handWalk = [{ category: "hand_walk", measured_minutes: null }];
const lunge = [{ category: "lunge", measured_minutes: 15 }];
const open = {
  id: "work-a", version: 1, horse_id: "horse-a", trainer_user_id: trainer.id,
  enrollment_id: "enrollment-a", program_id: "program-a", date: today, slot: 1,
  planned_category: "ride", state: "open", completion: null, exception: null,
  corrections: [], goal_links: [], goal_link_history: [], created_at: at, created_by_user_id: trainer.id,
};
const completed = {
  ...open, state: "completed", version: 2, suggested_update: today + ": hand walk.",
  staff_attribution: { performer_name: performer.full_name, recorder_name: "Recording Trainer" },
  completion: {
    performer_user_id: performer.id, recorded_by_user_id: trainer.id, recorded_at: at,
    segments: handWalk, notes: null, notes_pending: true, brief_update: null,
  },
};
const original = "Steady walk on the left rein.";
const correction = "Steady walk on the right rein.";
const brief = "Worked quietly today.";

function withNotes(row, notes) {
  return { ...row, version: row.version + 1, completion: {
    ...row.completion, notes, notes_pending: false, notes_added_at: at, notes_added_by_user_id: trainer.id,
  } };
}

function withDecision(row, state, text = null, by = trainer.id) {
  return { ...row, version: row.version + 1, completion: {
    ...row.completion, brief_update: { state, text, decided_by_user_id: by, decided_at: at, published: false, stale: false },
  } };
}

function correct(row, field, value) {
  const decision = row.completion.brief_update;
  return {
    ...row, version: row.version + 1,
    staff_attribution: field === "performer_user_id" ? {
      ...row.staff_attribution, performer_name: [performer, replacement].find(person => person.id === value)?.full_name,
    } : row.staff_attribution,
    corrections: [...row.corrections, {
      record: "completion", field, old: row.completion[field], new: value,
      reason: "Checked the session record.", by_user_id: staff.id, at,
    }],
    completion: {
      ...row.completion, [field]: value,
      brief_update: decision?.state === "accepted" ? { ...decision, stale: true } : decision,
    },
  };
}

function mount(readRow, {
  reviewDay = today, role = trainer.role, directory = [performer, replacement],
  readPerformers = () => ({ data: { items: [performer, replacement], next_cursor: null } }),
} = {}) {
  api.get.mockImplementation(async (url, config) => {
    if (url === "/training-programs") return { data: { items: [] } };
    if (url === "/training/loggable-horses") return { data: { date: reviewDay, restricted: false, horse_ids: null } };
    if (["/trainer/directory", "/staff-portal/staff-directory"].includes(url)) {
      return { data: { items: directory } };
    }
    if (url === `/training-work/${open.id}/performer-options`) {
      return readPerformers();
    }
    if (url === queuePath) {
      const { date } = config.params;
      const row = readRow();
      return { data: {
        date, outside_enrollment: [], truncated: false,
        open: row.state === "open" && row.date <= date ? [{ ...row, carried_from_earlier_day: row.date < date }] : [],
        settled_for_this_day: row.state === "completed" && row.date === date ? [row] : [],
      } };
    }
    throw new Error(`Unexpected GET ${url}`);
  });
  // In a router: beside Training work the queue links to Training Programs (FF-13-R001).
  render(<MemoryRouter><TrainingWorkQueue user={{ ...trainer, role }} requestConfig={scope}
    horses={[{ id: open.horse_id, name: "Comet" }]} /></MemoryRouter>);
}

const queueCalls = () => api.get.mock.calls.filter(([path]) => path === queuePath);
const findButton = name => screen.findByRole("button", { name });
const selectWork = (action, date = today) => click(`${action} for Comet, ${date}, slot 1`);
const session = () => within(screen.getByRole("region", { name: "Training session" }));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const currentGuidance = /return to the queue to review|review (?:the )?current (?:session|work|record)/i;
const uncertain = "The save could not be confirmed. Try again.";

async function click(name) {
  const button = await findButton(name);
  await act(async () => { fireEvent.click(button); });
}

async function enterCompletion() {
  await selectWork("Record completion");
  await screen.findByRole("option", { name: performer.full_name });
  change("Actual performer", performer.id);
  change("Actual activity 1", "hand_walk");
}

beforeEach(() => jest.resetAllMocks());

const replayCases = [
  {
    action: "completion", initial: open, method: "post", endpoint: "complete",
    button: "Save completion", success: "Completion saved.", enter: enterCompletion,
    fields: { performer_user_id: performer.id, segments: [{ category: "hand_walk" }] },
    current: {
      ...correct(correct(completed, "performer_user_id", replacement.id), "segments", lunge),
      suggested_update: today + ": lunge 15 min.",
    },
    settledText: "Lunge · 15 min",
  },
  {
    action: "notes", initial: completed, method: "put", endpoint: "notes",
    button: "Save notes", success: "Session notes saved.",
    enter: async () => { await selectWork("Review session"); change("Session notes", original); },
    fields: { notes: original }, current: correct(withNotes(completed, original), "notes", correction),
    settledText: correction,
  },
  {
    action: "brief", initial: withNotes(completed, original), method: "post", endpoint: "brief-update",
    button: "Accept brief update", success: "Brief update accepted.",
    enter: async () => { await selectWork("Review session"); change("Brief update text", brief); },
    fields: { decision: "accept", text: brief },
    current: withDecision(correct(withDecision(withNotes(completed, original), "accepted", brief), "notes", correction),
      "declined", null, staff.id),
    settledText: "Declined brief update",
  },
];

test.each(replayCases)("R004/R005 a later $action replay directs review of the current work without another write", async ({
  initial, method, endpoint, button, success, enter, fields, current, settledText,
}) => {
  let serverRow = initial;
  mount(() => serverRow);
  api[method].mockImplementationOnce(async () => {
    serverRow = current;
    throw new Error("Connection closed after the save committed");
  }).mockResolvedValueOnce({ data: current });

  await click("Training work");
  await enter();
  await click(button);
  expect(screen.getByText(uncertain)).toBeVisible();
  await click(button);
  const writes = api[method].mock.calls;
  expect(writes).toEqual([
    [`/training-work/${open.id}/${endpoint}`, { version: initial.version, request_id: expect.any(String), ...fields }, scope],
    writes[0],
  ]);
  expect(screen.queryByText(currentGuidance)).toBeVisible();
  expect(screen.queryByText(uncertain)).not.toBeInTheDocument();
  expect(screen.queryByText(success)).not.toBeInTheDocument();
  const originalAction = screen.queryByRole("button", { name: button });
  if (originalAction) expect(originalAction).toBeDisabled();
  expect(queueCalls()).toEqual([[queuePath, { ...scope, params: { date: today } }]]);

  await click("Return to queue");
  expect(queueCalls()).toEqual(Array.from({ length: 2 }, () => [queuePath, { ...scope, params: { date: today } }]));
  await selectWork("Review session");
  expect(session().getByRole("heading", { name: "Comet" })).toBeVisible();
  expect(session().getByText(settledText)).toBeVisible();
  if (endpoint === "complete") {
    expect(session().getByText(/^Recorded performer.*(?:Morgan|groom-b)/)).toBeVisible();
    expect(session().queryByText(/^Recorded performer.*(?:Robin|groom-a)/)).not.toBeInTheDocument();
    expect(session().queryByText("Hand walk")).not.toBeInTheDocument();
  }
  expect(api[method]).toHaveBeenCalledTimes(2);
  expect(api[method === "put" ? "post" : "put"]).not.toHaveBeenCalled();
});

test("R004 a later matching completion reply can still confirm the submitted actual work", async () => {
  mount(() => open);
  api.post.mockRejectedValueOnce(new Error("Connection closed after the save committed"))
    .mockResolvedValueOnce({ data: withDecision(completed, "accepted", brief, staff.id) });
  await click("Training work");
  await enterCompletion();
  await click("Save completion");
  expect(screen.getByText(uncertain)).toBeVisible();
  await click("Save completion");
  expect(screen.getByText("Completion saved.")).toHaveFocus();
  expect(screen.queryByText(currentGuidance)).not.toBeInTheDocument();
  expect(api.post.mock.calls).toEqual([api.post.mock.calls[0], api.post.mock.calls[0]]);
});

test("R005 a later reply for a different work ID cannot supersede the selected notes draft", async () => {
  const current = correct(withNotes(completed, original), "notes", correction);
  mount(() => completed);
  api.put.mockResolvedValueOnce({ data: {
    ...current, id: "different-work", enrollment_id: "enrollment-b", program_id: "program-b",
  } });
  await click("Training work");
  await selectWork("Review session");
  change("Session notes", original);
  await click("Save notes");
  expect(screen.getByText(uncertain)).toHaveFocus();
  expect(screen.queryByText(currentGuidance)).not.toBeInTheDocument();
  expect(screen.getByLabelText("Session notes")).toHaveValue(original);
  expect(api.put).toHaveBeenCalledTimes(1);
});

test("R005 a work conflict leaves the queue return as the way to reread and reselect that work", async () => {
  let serverRow = completed;
  mount(() => serverRow);
  api.put.mockImplementationOnce(async () => {
    serverRow = withNotes(completed, correction);
    throw { response: { status: 409, data: { detail: {
      code: "work_changed", message: "This work changed. Review it again.", current: serverRow,
    } } } };
  });
  await click("Training work");
  expect(await findButton("Plan day-assigned work")).toBeVisible();
  await selectWork("Review session");
  change("Session notes", original);
  const plannerWasVisibleWithDraft = screen.queryByRole("button", { name: "Plan day-assigned work" });
  await click("Save notes");
  expect(screen.getByText(/session changed/i)).toHaveFocus();
  expect(screen.queryByRole("button", { name: "Plan day-assigned work" })).not.toBeInTheDocument();
  expect(plannerWasVisibleWithDraft).toBeNull();
  expect(screen.queryByRole("button", { name: "Save notes" })).not.toBeInTheDocument();
  expect(queueCalls()).toHaveLength(1);

  await click("Return to queue");
  expect(queueCalls()).toEqual(Array.from({ length: 2 }, () => [queuePath, { ...scope, params: { date: today } }]));
  await selectWork("Review session");
  expect(session().getByText(correction)).toBeVisible();
  expect(session().queryByLabelText("Session notes")).not.toBeInTheDocument();
  expect(api.put.mock.calls).toEqual([[`/training-work/${open.id}/notes`, {
    version: completed.version, request_id: expect.any(String), notes: original,
  }, scope]]);
  expect(api.post).not.toHaveBeenCalled();
});

test.each(["trainer", "barn_manager", "admin"])(
  "R004 a %s reopens the recorded staff labels without reading a bulk directory", async role => {
    mount(() => completed, { role, directory: [performer, { ...replacement, full_name: performer.full_name }] });
    await click("Training work");
    await selectWork("Review session");
    expect(api.get.mock.calls.filter(([path]) =>
      ["/trainer/directory", "/staff-portal/staff-directory"].includes(path))).toEqual([]);
    expect(session().getByText(`Recorded performer · ${performer.full_name}`)).toBeVisible();
    expect(session().getByText("Recorded by · Recording Trainer")).toBeVisible();
    expect(session().queryByText(/^Recorded performer.*Morgan/)).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
    expect(api.put).not.toHaveBeenCalled();
  },
);

test.each(["write conflict", "advanced replay", "confirmed save"])(
  "R004 a Wednesday review of Monday's carried work returns to the appropriate queue after a %s", async outcome => {
    const wednesday = "2026-11-25";
    const settled = { ...completed, completion: { ...completed.completion, recorded_at: wednesday + "T13:00:00Z" } };
    const withCurrentNotes = withNotes(settled, correction);
    const current = { ...withCurrentNotes, completion: { ...withCurrentNotes.completion, notes_added_at: wednesday + "T14:00:00Z" } };
    let serverRow = open;
    mount(() => serverRow, { reviewDay: wednesday });
    api.post.mockImplementationOnce(async () => {
      serverRow = outcome === "confirmed save" ? settled : current;
      if (outcome === "confirmed save") return { data: settled };
      if (outcome === "write conflict") {
        throw { response: { status: 409, data: { detail: {
          code: "work_changed", message: "This work changed. Review it again.", current,
        } } } };
      }
      throw new Error("Connection closed after the save committed");
    }).mockResolvedValueOnce({ data: current });

    await click("Training work");
    expect(screen.getByLabelText("Review day")).toHaveValue(wednesday);
    await enterCompletion();
    await click("Save completion");
    if (outcome === "advanced replay") {
      expect(screen.getByText(uncertain)).toBeVisible();
      await click("Save completion");
      expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
    }
    if (outcome === "confirmed save") expect(screen.getByText("Completion saved.")).toHaveFocus();
    else expect(screen.getByText(/session changed|review (?:the )?current (?:session|work|record)/i)).toHaveFocus();

    await click(/return to (?:the )?queue|review (?:work|session) (?:on|for)/i);
    const targetDay = outcome === "confirmed save" ? wednesday : today;
    expect(queueCalls()).toEqual([wednesday, targetDay].map(date => [queuePath, { ...scope, params: { date } }]));
    expect(screen.getByLabelText("Review day")).toHaveValue(targetDay);
    if (outcome !== "confirmed save") {
      await selectWork("Review session");
      expect(session().getByText(correction)).toBeVisible();
      expect(session().getByText(`Recorded performer · ${performer.full_name}`)).toBeVisible();
    } else {
      expect(screen.getByText("No outcomes recorded for this day.")).toBeVisible();
    }
    expect(api.post).toHaveBeenCalledTimes(outcome === "advanced replay" ? 2 : 1);
    expect(api.put).not.toHaveBeenCalled();
  },
);

test("R004 a performer-options conflict on carried work returns to its dated settled queue", async () => {
  const wednesday = "2026-11-25";
  const actual = {
    ...completed, suggested_update: today + ": lunge 15 min.",
    completion: { ...completed.completion, recorded_at: wednesday + "T13:00:00Z", segments: lunge },
  };
  let serverRow = open;
  mount(() => serverRow, { reviewDay: wednesday, readPerformers: () => {
    serverRow = actual;
    throw { response: { status: 409, data: { detail: {
      code: "not_open", message: "This work already has an outcome.",
    } } } };
  } });

  await click("Training work");
  expect(screen.getByLabelText("Review day")).toHaveValue(wednesday);
  await selectWork("Record completion");
  expect(api.get).toHaveBeenCalledWith(`/training-work/${open.id}/performer-options`, scope);
  expect(session().queryByRole("button", { name: "Save completion" })).not.toBeInTheDocument();

  await click(/return to (?:the )?queue|review (?:work|session) (?:on|for)/i);
  expect(queueCalls()).toEqual([wednesday, today].map(date => [queuePath, { ...scope, params: { date } }]));
  expect(screen.getByLabelText("Review day")).toHaveValue(today);
  await selectWork("Review session");
  expect(session().getByText("Lunge · 15 min")).toBeVisible();
  expect(session().getByText(`Recorded performer · ${performer.full_name}`)).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
});

test("R003 a future review date sends no queue request and keeps the current work draft", async () => {
  const future = "2026-11-24";
  mount(() => ({ ...completed, date: earlier, suggested_update: earlier + ": hand walk." }));
  await click("Training work");
  expect(await findButton("Plan day-assigned work")).toBeVisible();
  expect(screen.getByLabelText("Review day")).toHaveAttribute("max", today);
  await act(async () => { change("Review day", earlier); });
  await selectWork("Review session", earlier);
  change("Session notes", original);
  await act(async () => { change("Review day", future); });

  expect(queueCalls()).toEqual([today, earlier].map(date => [queuePath, { ...scope, params: { date } }]));
  expect(screen.getByLabelText("Review day")).toHaveValue(earlier);
  expect(session().getByLabelText("Session notes")).toHaveValue(original);
  expect(api.post).not.toHaveBeenCalled();
  expect(api.put).not.toHaveBeenCalled();
});
