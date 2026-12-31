import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { api } from "../lib/api";
import TrainingWeekPanel from "./TrainingWeekPanel";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const at = "2026-11-23T18:00:00Z";
const horseId = "h1";
const trainer = { id: "trainer1", role: "trainer" };
const scope = {
  barnId: "barn1", requestConfig: { _expectedUser: trainer.id, _expectedBarn: "barn1" },
  capture: () => () => true,
};
const weekPath = "/horses/h1/training-week";
const queuePath = "/training-work/queue";
const review = "More than one session is recorded for this day; a person should check it.";
const open = {
  id: "work-a", horse_id: horseId, trainer_user_id: trainer.id, date: monday, slot: 1,
  planned_category: "ride", state: "open", version: 1, corrections: [], goal_links: [],
};
const workB = { ...open, id: "work-b", slot: 2, planned_category: "lunge" };
const oldNotes = "Walked in the indoor ring.";
const correctedNotes = "Walked in the outdoor ring.";
const actualWork = "Actual work · hand walk · 15 min";
const correctionReason = "Checked the original log.";
const exceptionReason = "Arena flooded.";
const draftB = "Draft for the lunge session.";
const goal = "Keep an even rhythm";
const completed = {
  ...open, state: "completed", version: 2,
  completion: { performer_user_id: trainer.id, segments: [{ category: "hand_walk", measured_minutes: 15 }], notes: oldNotes },
};
const outcomes = {
  exception: {
    original: open, notice: "Exception recorded.", detail: exceptionReason,
    fields: { kind: "weather", reason: exceptionReason, makeup: "per_policy", actual_segments: [] },
    saved: { ...open, state: "exception", version: 2, exception: {
      kind: "weather", reason: exceptionReason, makeup: "per_policy", actual_segments: [],
      policy: { terms_version: 3, text: "Make up within one week." }, fees_changed: false, commitment_changed: false,
      recorded_by_user_id: trainer.id, recorded_at: at,
    } },
  },
  correction: {
    original: completed, notice: "Correction saved.", detail: correctedNotes,
    fields: { field: "notes", reason: correctionReason, value: correctedNotes },
    saved: { ...completed, version: 3, completion: { ...completed.completion, notes: correctedNotes },
      corrections: [{ record: "completion", field: "notes", old: oldNotes, new: correctedNotes,
        reason: correctionReason, by_user_id: trainer.id, at }] },
  },
  goals: {
    original: completed, notice: "Goal links saved.", detail: goal,
    fields: { goal_ids: ["goal-1"] },
    saved: { ...completed, version: 3,
      goal_links: [{ goal_id: "goal-1", goal, linked_by_user_id: trainer.id, linked_at: at }],
      goal_link_history: [{ goal_ids: ["goal-1"], previous: [], by_user_id: trainer.id, at }] },
  },
};

const reply = data => ({ data });
const refusal = status => ({ response: { status, data: { detail: "Private command detail" } } });
const button = name => screen.getByRole("button", { name, exact: true });
const click = name => fireEvent.click(button(name));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const workDetail = () => screen.getByRole("heading", { name: "Work Record" }).closest("section");
const readNewNotes = () => screen.queryByText(correctedNotes, { selector: "p" });

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function summary(row) {
  return { kind: "program_work", id: row.id, planned: row.planned_category, slot: row.slot, state: row.state,
    counts_toward_review: row.state !== "exception" };
}

function setup(action = "exception") {
  const outcome = outcomes[action];
  const post = deferred();
  let rowA = outcome.original;
  let heldQueue;
  let weekFailure;
  api.post.mockReturnValue(post.promise);
  api.get.mockImplementation(async (path, config) => {
    if (path === queuePath) {
      const data = { date: monday, open: [{ ...workB, carried_from_earlier_day: false }],
        outside_enrollment: [], settled_for_this_day: [], truncated: false };
      if (rowA.state === "open") data.open.unshift({ ...rowA, carried_from_earlier_day: false });
      else data.settled_for_this_day.push(rowA);
      if (heldQueue) {
        const pending = heldQueue;
        heldQueue = undefined;
        pending.answer = reply(data);
        return pending.promise;
      }
      return reply(data);
    }
    if (path === weekPath) {
      if (weekFailure) {
        const status = weekFailure;
        weekFailure = undefined;
        throw refusal(status);
      }
      const sessions = [summary(rowA), summary(workB)];
      return reply({
        horse: { id: horseId, name: "Juniper" }, week_of: config.params?.week_of || monday,
        barn_timezone: "America/Chicago", truncated: false,
        limits: ["Only recorded sessions appear; anything not entered in EquineSync is missing."],
        days: [{ date: monday, sessions, review: sessions.every(row => row.counts_toward_review) ? review : null }],
      });
    }
    if (path === "/feature-modules/training-plans") return reply({
      records: [{ id: "goal-1", data: { horse_id: horseId, trainer_user_id: trainer.id, goal } }],
    });
    throw new Error(`Unexpected GET ${path}`);
  });
  render(<TrainingWeekPanel horseId={horseId} user={trainer} scope={scope} />);
  return {
    finish: () => act(async () => { rowA = outcome.saved; post.resolve(reply(rowA)); }),
    reject: status => act(async () => { post.reject(refusal(status)); }),
    holdQueue: () => {
      const pending = deferred();
      heldQueue = pending;
      return () => act(async () => { pending.resolve(pending.answer); });
    },
    failNextWeek: status => { weekFailure = status; },
  };
}

async function openSlot(slot) {
  const control = await screen.findByRole("button", { name: `View work record for ${monday}, slot ${slot}` });
  await act(async () => { fireEvent.click(control); });
}

function fillException(reason) {
  click("Record exception");
  change("Exception type", "weather");
  change("Exception reason", reason);
}

async function submitA(action = "exception") {
  await openSlot(1);
  if (action === "exception") {
    fillException(exceptionReason);
    click("Save exception");
  } else if (action === "correction") {
    click("Correct record");
    change("Field to correct", "notes");
    change("Corrected notes", correctedNotes);
    change("Reason for correction", correctionReason);
    click("Save correction");
  } else {
    click("Edit linked goals");
    fireEvent.click(await screen.findByRole("checkbox", { name: goal }));
    click("Save goal links");
  }
  expect(api.post).toHaveBeenCalledTimes(1);
  const { original, fields } = outcomes[action];
  expect(api.post).toHaveBeenCalledWith(`/training-work/work-a/${action}`,
    { ...fields, version: original.version, request_id: expect.any(String) }, scope.requestConfig);
}

async function openDraftB() {
  await openSlot(2);
  fillException(draftB);
  expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);
}

beforeEach(() => jest.resetAllMocks());

test.each([403, 404])("a late work refusal (%i) fences reopened detail until the dated queue authorizes another read", async status => {
  const server = setup("correction");
  await submitA("correction");
  await openSlot(2);
  await openSlot(1);
  expect(screen.queryByText(oldNotes)).toBeVisible();
  const finishReauthorization = server.holdQueue();

  await server.reject(status);
  expect(screen.queryByText(oldNotes)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Correct record" })).not.toBeInTheDocument();
  expect(screen.queryByText("Private command detail")).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Training Week" })).toBeVisible();

  await finishReauthorization();
  // A new open is also a permitted way to return to the independently authorized detail.
  if (!screen.queryByText(oldNotes)) {
    await openSlot(2);
    await openSlot(1);
  }
  expect(screen.queryByText(oldNotes)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a late refusal for A leaves the independently opened slot two draft and week", async () => {
  const server = setup();
  await submitA();
  await openDraftB();

  await server.reject(404);
  expect(screen.queryByText(/work record for .*slot 1 is unavailable/i)).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Training Week" })).toBeVisible();
  expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);
  expect(screen.queryByText("Private command detail")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["exception", "correction", "goals"])("a detached %s success updates stale reopened detail from the dated queue", async action => {
  const server = setup(action);
  await submitA(action);
  await openSlot(2);
  await openSlot(1);
  const outcome = outcomes[action];
  expect(within(workDetail()).queryByText(outcome.detail, { exact: false })).not.toBeInTheDocument();
  const priorReads = api.get.mock.calls.length;

  await server.finish();
  expect(screen.queryByText(outcome.notice)).toBeVisible();
  const updated = action === "correction" ? readNewNotes() : screen.queryByText(outcome.detail, { exact: false });
  expect(updated).toBeVisible();
  const detail = within(workDetail());
  if (action === "exception") expect(detail.queryByRole("button", { name: "Record exception" })).not.toBeInTheDocument();
  if (action === "correction") expect(detail.queryByText(actualWork)).toBeVisible();
  expect(api.get.mock.calls.slice(priorReads)).toContainEqual([queuePath, { ...scope.requestConfig, params: { date: monday } }]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a stale reopened queue response arriving after the confirmed correction cannot overwrite fresh detail", async () => {
  const server = setup("correction");
  await submitA("correction");
  await openSlot(2);
  const finishOldQueue = server.holdQueue();
  await openSlot(1);
  expect(screen.queryByText("Loading the work record…")).toBeVisible();

  await server.finish();
  const showedFreshDetailBeforeOldResponse = Boolean(readNewNotes());
  await finishOldQueue();
  expect(showedFreshDetailBeforeOldResponse).toBe(true);
  expect(readNewNotes()).toBeVisible();
  expect(screen.queryByText(actualWork)).toBeVisible();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("reopening the in-flight version cannot submit a second command while another record stays editable", async () => {
  const server = setup();
  await submitA();
  await openDraftB();
  expect(button("Save exception")).toBeEnabled();
  await openSlot(1);

  const edit = screen.queryByRole("button", { name: "Record exception" });
  if (edit && !edit.matches(":disabled")) {
    fillException("A second version-one draft.");
    const save = screen.queryByRole("button", { name: "Save exception" });
    if (save) fireEvent.click(save);
  }
  expect(api.post).toHaveBeenCalledTimes(1);
  await server.finish();
});

test("a failed background week refresh hides stale review and preserves the other draft through retry", async () => {
  const server = setup();
  await submitA();
  await openDraftB();
  expect(screen.queryByText(review)).toBeVisible();
  server.failNextWeek(503);

  await server.finish();
  expect(screen.queryByText(/could not (load|refresh) the training week/i)).toBeVisible();
  expect(screen.queryByText(review)).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);

  const priorReads = api.get.mock.calls.length;
  await act(async () => { click("Try again"); });
  expect(screen.queryByRole("heading", { name: "Training Week" })).toBeVisible();
  expect(screen.queryByText(review)).not.toBeInTheDocument();
  const slotOne = button(`View work record for ${monday}, slot 1`).closest("li");
  expect(within(slotOne).queryByText("exception")).toBeVisible();
  expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);
  expect(api.get.mock.calls.slice(priorReads)).toContainEqual([weekPath, { ...scope.requestConfig, params: { week_of: monday, rides: "shown", days_off: "shown" } }]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([401, 403])("a background week access failure (%i) clears the other editor and its draft", async status => {
  const server = setup();
  await submitA();
  await openDraftB();
  server.failNextWeek(status);

  await server.finish();
  if (status === 401) expect(screen.queryByRole("link", { name: "Sign in again" })).toBeVisible();
  else expect(screen.queryByText("This view is unavailable.")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Training Week" })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Work Record" })).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue(draftB)).not.toBeInTheDocument();
  expect(screen.queryByText(review)).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});
