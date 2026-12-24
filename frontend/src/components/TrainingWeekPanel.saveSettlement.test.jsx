import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { api } from "../lib/api";
import TrainingWeekPanel from "./TrainingWeekPanel";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const nextMonday = "2026-11-30";
const user = { id: "trainer1", role: "trainer" };
const scopeFor = (actor = user, barnId = "barn1") => ({
  barnId, requestConfig: { _expectedUser: actor.id, _expectedBarn: barnId },
  // The panel's own page boundary must hold even when the old POST settles.
  capture: () => () => true,
});
const scope = scopeFor();
const weekPath = "/horses/h1/training-week";
const queuePath = "/training-work/queue";
const rowA = {
  id: "work-a", horse_id: "h1", date: monday, slot: 1, trainer_user_id: user.id,
  version: 1, planned_category: "ride", state: "open", corrections: [], goal_links: [],
};
const rowB = { ...rowA, id: "work-b", slot: 2, planned_category: "lunge" };
const reasonA = "Arena flooded";
const draftB = "Draft for slot two";
const correctionDraft = "The outdoor ring flooded after the gate opened";
const settledA = {
  ...rowA, version: 2, state: "exception", exception: {
    kind: "weather", reason: reasonA, makeup: "per_policy", actual_segments: [],
    policy: { terms_version: 3, text: "Make up within one week." },
    fees_changed: false, commitment_changed: false,
  },
};
const oldReview = "More than one session is recorded for this day; a person should check it.";
const summary = row => ({
  kind: "program_work", id: row.id, slot: row.slot, planned: row.planned_category, state: row.state,
  counts_toward_review: row.state !== "exception",
});
const dto = (horseId, date, sessions, review = null) => ({
  horse: { id: horseId, name: "Juniper" }, week_of: date, barn_timezone: "America/Chicago",
  days: [{ date, sessions, review }], limits: ["Only recorded sessions appear."], truncated: false,
});
const ok = data => Promise.resolve({ data });
const failure = status => status === "network" ? new Error("Connection lost") :
  { response: { status, data: { detail: status === 409 ?
    { code: "work_changed", message: "This work changed. Review it again.", current: settledA } :
    "Private server response" } } };

function setup() {
  let settled = false;
  let moved = false;
  let finish;
  let reject;
  api.post.mockImplementationOnce(() => new Promise((resolve, fail) => {
    finish = resolve;
    reject = fail;
  }));
  api.get.mockImplementation((path, config) => {
    if (path === queuePath) {
      return ok({
        date: config.params.date, open: settled ? [rowB] : [rowA, rowB], outside_enrollment: [],
        settled_for_this_day: settled ? [settledA] : [], truncated: false,
      });
    }
    const route = /^\/horses\/(h1|h2)\/training-week$/.exec(path);
    if (!route) throw new Error(`Unexpected GET ${path}`);
    const date = config.params?.week_of || monday;
    if (moved) {
      return ok(dto(route[1], date, [{
        kind: "lesson", id: "current-lesson", start_time: `${date}T16:00:00Z`,
        trainer_name: "Current scope coach", actual_recorded: true, counts_toward_review: true,
      }]));
    }
    return ok(dto("h1", date, [summary(settled ? settledA : rowA), summary(rowB)], settled ? null : oldReview));
  });
  return {
    settleOnServer: () => { settled = true; },
    moveToOtherPage: () => { moved = true; },
    finish: () => act(async () => { finish({ data: settledA }); }),
    reject: status => act(async () => { reject(failure(status)); }),
  };
}

const renderPanel = ({ horseId = "h1", actor = user, requestScope = scope } = {}) =>
  <TrainingWeekPanel horseId={horseId} user={actor} scope={requestScope} />;

const button = name => screen.getByRole("button", { name, exact: true });
const click = name => fireEvent.click(button(name));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const recordLabel = slot => `View work record for ${monday}, slot ${slot}`;
const weekReads = () => api.get.mock.calls.filter(([path]) => path.endsWith("/training-week"));
const queueReads = () => api.get.mock.calls.filter(([path]) => path === queuePath);
const exactWeekRead = [weekPath, { ...scope.requestConfig, params: { week_of: monday, rides: "shown", days_off: "shown" } }];
const notice = pattern => [...screen.queryAllByRole("status"), ...screen.queryAllByRole("alert")]
  .find(element => pattern.test(element.textContent)) ?? null;

async function openSlot(slot) {
  const control = await screen.findByRole("button", { name: recordLabel(slot), exact: true });
  await act(async () => fireEvent.click(control));
}

async function submitA() {
  await openSlot(1);
  click("Record exception");
  change("Exception type", "weather");
  change("Exception reason", reasonA);
  click("Save exception");
  expect(button("Save exception")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/training-work/work-a/exception",
    expect.objectContaining({ request_id: expect.any(String), version: 1, reason: reasonA }), scope.requestConfig);
}

async function draftInB() {
  await openSlot(2);
  click("Record exception");
  change("Exception type", "other");
  change("Exception reason", draftB);
}

function expectWeekShowsSettledA() {
  const day = within(screen.getByRole("heading", { name: monday }).closest("section"));
  const firstRow = within(day.getByText("Planned ride · slot 1").closest("li"));
  expect(firstRow.queryByText("exception")).toBeVisible();
  expect(firstRow.queryByText("open")).not.toBeInTheDocument();
  expect(day.queryByText(oldReview)).not.toBeInTheDocument();
}

beforeEach(() => jest.resetAllMocks());

test("R008 an unconfirmed exception from slot one is reported without discarding the slot two draft", async () => {
  const server = setup();
  render(renderPanel());
  await submitA();
  await draftInB();
  await server.reject("network");

  const unconfirmed = notice(/could not confirm|unconfirmed/i);
  expect(unconfirmed).toBeVisible();
  expect(unconfirmed).toHaveTextContent(/slot 1\b/i);
  expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);
  expect(screen.queryByText("Private server response")).not.toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R008 a pending slot one 401 clears the still-current week and slot two draft", async () => {
  const server = setup();
  render(renderPanel());
  await submitA();
  await draftInB();
  const calls = [...api.get.mock.calls];
  await server.reject(401);

  expect(screen.queryByRole("link", { name: "Sign in again" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Training Week" })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Work Record" })).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue(draftB)).not.toBeInTheDocument();
  expect(screen.queryByText("Private server response")).not.toBeInTheDocument();
  expect(api.get.mock.calls).toEqual(calls);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([
  ["horse", 401], ["user", "network"], ["role", 409], ["barn", 401], ["week", "network"],
])("R008 a late exception failure cannot affect a different %s", async (boundary, status) => {
  const server = setup();
  const view = render(renderPanel());
  await submitA();
  server.moveToOtherPage();
  if (boundary === "horse") view.rerender(renderPanel({ horseId: "h2" }));
  if (boundary === "user") {
    const actor = { ...user, id: "trainer2" };
    view.rerender(renderPanel({ actor, requestScope: scopeFor(actor) }));
  }
  if (boundary === "role") view.rerender(renderPanel({ actor: { ...user, role: "barn_manager" } }));
  if (boundary === "barn") view.rerender(renderPanel({ requestScope: scopeFor(user, "barn2") }));
  if (boundary === "week") click("Next week");
  expect(await screen.findByText(/Current scope coach/)).toBeVisible();
  expect(weekReads()).toHaveLength(2);
  expect(weekReads()[1][1].params?.week_of || monday).toBe(boundary === "week" ? nextMonday : monday);
  const focus = button("Next week");
  focus.focus();
  const calls = [...api.get.mock.calls];

  await server.reject(status);
  expect(screen.queryByText(/Current scope coach/)).toBeVisible();
  expect(screen.queryByRole("link", { name: "Sign in again" })).not.toBeInTheDocument();
  expect(screen.queryByText(/could not confirm|unconfirmed|needs another review|private server response/i)).not.toBeInTheDocument();
  expect(api.get.mock.calls).toEqual(calls);
  expect(focus).toHaveFocus();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R008 an old exception receipt refreshes Monday and preserves a correction draft in the reopened same record", async () => {
  const server = setup();
  render(renderPanel());
  await submitA();
  await openSlot(2);
  server.settleOnServer();
  await openSlot(1);
  expect(screen.queryByText(reasonA)).toBeVisible();
  click("Correct record");
  change("Field to correct", "reason");
  change("Corrected exception reason", correctionDraft);
  expect(queueReads()).toHaveLength(3);

  await server.finish();
  expect(notice(/Exception recorded\./i)).toBeVisible();
  expect(weekReads()).toEqual([[weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }], exactWeekRead]);
  expectWeekShowsSettledA();
  expect(screen.queryByLabelText("Corrected exception reason")).toHaveValue(correctionDraft);
  expect(queueReads()).toHaveLength(3);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R008 the originating editor closes when its own confirmed exception settles", async () => {
  const server = setup();
  render(renderPanel());
  await submitA();
  server.settleOnServer();

  await server.finish();
  expect(notice(/Exception recorded\./i)).toHaveFocus();
  expect(screen.queryByRole("heading", { name: "Work Record" })).not.toBeInTheDocument();
  expectWeekShowsSettledA();
  expect(weekReads()).toEqual([[weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }], exactWeekRead]);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([["originating editor", false], ["slot two draft", true]])(
  "R008 a version conflict refreshes the displayed week with the %s selected", async (_label, switched) => {
    const server = setup();
    render(renderPanel());
    await submitA();
    if (switched) await draftInB();
    expect(screen.queryByText(oldReview)).toBeVisible();
    server.settleOnServer();

    await server.reject(409);
    if (!switched) {
      expect(screen.queryByText(reasonA)).toBeVisible();
      expect(screen.queryByRole("button", { name: "Save exception" })).not.toBeInTheDocument();
      expect(queueReads()).toEqual(Array.from({ length: 2 }, () =>
        [queuePath, { ...scope.requestConfig, params: { date: monday } }]));
    }
    expect(weekReads()).toEqual([[weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }], exactWeekRead]);
    expectWeekShowsSettledA();
    expect(notice(/another review|work changed/i)).toBeVisible();
    if (switched) {
      expect(screen.queryByLabelText("Exception reason")).toHaveValue(draftB);
      expect(screen.queryByText(reasonA)).not.toBeInTheDocument();
    }
    expect(api.post).toHaveBeenCalledTimes(1);
  },
);
