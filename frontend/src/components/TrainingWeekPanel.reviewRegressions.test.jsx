import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { api } from "../lib/api";
import TrainingWeekPanel from "./TrainingWeekPanel";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const wednesday = "2026-11-25";
const nextMonday = "2026-11-30";
const horseId = "h1";
const weekPath = "/horses/h1/training-week";
const queuePath = "/training-work/queue";
const goalsPath = "/feature-modules/training-plans";
const trainer = { id: "trainer1", role: "trainer" };
const scopeFor = (user, barnId) => ({
  barnId, requestConfig: { _expectedUser: user.id, _expectedBarn: barnId }, capture: () => () => true,
});
const scope = scopeFor(trainer, "barn1");

const openRow = {
  id: "work-a", horse_id: horseId, date: monday, slot: 1, trainer_user_id: trainer.id,
  version: 1, planned_category: "ride", state: "open", corrections: [], goal_links: [],
};
const secondRow = { ...openRow, id: "work-b", slot: 2, planned_category: "lunge" };
const reason = "Arena flooded";
const receipt = {
  kind: "weather", reason, makeup: "per_policy",
  actual_segments: [{ category: "hand_walk", measured_minutes: 12 }],
  policy: { terms_version: 3, text: "Make up within one week." },
  fees_changed: false, commitment_changed: false,
};
const savedRow = { ...openRow, version: 2, state: "exception", exception: receipt };
const review = "More than one session is recorded for this day; a person should check it.";
const existingLink = { goal_id: "existing-goal", goal: "Retained rhythm goal" };
const completedRow = {
  ...openRow, version: 2, state: "completed", goal_links: [existingLink],
  completion: { performer_user_id: trainer.id, segments: [], notes: "Completed quietly." },
};
const safeLesson = {
  kind: "lesson", id: "lesson-a", start_time: `${monday}T16:00:00Z`, duration_min: 30,
  trainer_name: "Shared coach", actual_recorded: true, counts_toward_review: true,
};

const workSummary = row => ({
  kind: "program_work", id: row.id, slot: row.slot, planned: row.planned_category, state: row.state,
  counts_toward_review: row.state !== "exception",
});
const day = (date, sessions, review = null) => ({ date, sessions, review });
const week = (days, anchor = monday, id = horseId) => ({
  horse: { id, name: "Juniper" }, week_of: anchor, barn_timezone: "America/Chicago",
  days, limits: ["Only recorded sessions appear."], truncated: false,
});
const queue = (date, rows) => ({
  date, open: rows.filter(row => row.state === "open"), outside_enrollment: [],
  settled_for_this_day: rows.filter(row => row.state !== "open"), truncated: false,
});
const ok = data => Promise.resolve({ data });

class RenderBoundary extends React.Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <p>Unexpected render error</p> : this.props.children;
  }
}

function panel({ user = trainer, requestScope = scope, id = horseId } = {}) {
  return <RenderBoundary><TrainingWeekPanel horseId={id} user={user} scope={requestScope} /></RenderBoundary>;
}

function serve({ readWeek, readQueue, plans } = {}) {
  api.get.mockImplementation((path, config) => {
    if (path === weekPath) return ok(readWeek ? readWeek(config) : week([day(monday, [workSummary(openRow)])]));
    if (path === queuePath) return ok(queue(config.params.date, readQueue ? readQueue(config) : [openRow]));
    if (path === goalsPath && plans) return ok({ records: plans });
    throw new Error(`Unexpected GET ${path}`);
  });
}

const button = name => screen.getByRole("button", { name, exact: true });
const click = name => fireEvent.click(button(name));
const workButton = (date, slot) => `View work record for ${date}, slot ${slot}`;
const allWeekGets = () => api.get.mock.calls.filter(([path]) => path.endsWith("/training-week"));

async function openWork(date = monday, slot = 1) {
  fireEvent.click(await screen.findByRole("button", { name: workButton(date, slot), exact: true }));
}

function startSave() {
  click("Record exception");
  fireEvent.change(screen.getByLabelText("Exception type"), { target: { value: "weather" } });
  fireEvent.change(screen.getByLabelText("Exception reason"), { target: { value: reason } });
  click("Save exception");
}

beforeEach(() => jest.resetAllMocks());

test.each(["trainer", "barn_manager"])("R002 a co-owning %s needs the independent queue for work on an owner-readable week", async role => {
  const user = { ...trainer, role };
  const ownerOnlyRow = { ...openRow, trainer_user_id: "another-trainer" };
  const assignedRow = { ...secondRow, date: wednesday };
  serve({
    readWeek: () => week([
      day(monday, [workSummary(ownerOnlyRow), safeLesson], review),
      day("2026-11-24", []),
      day(wednesday, [workSummary(assignedRow)]),
      ...["2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29"].map(date => day(date, [])),
    ]),
    readQueue: ({ params }) => [
      ...(role === "barn_manager" ? [ownerOnlyRow] : []),
      ...(params.date === wednesday ? [assignedRow] : []),
    ],
  });
  render(panel({ user }));
  expect(await screen.findByText(/Lesson · Actual horse recorded · Shared coach/)).toBeVisible();
  expect(screen.queryByText(/no show|late cancel|attended/i)).not.toBeInTheDocument();
  expect(api.get.mock.calls).toEqual([[weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }]]);
  await openWork();
  if (role === "trainer") {
    expect(await screen.findByText("No work record available for this session.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Record exception" })).not.toBeInTheDocument();
  } else {
    expect(await screen.findByRole("button", { name: "Record exception" })).toBeEnabled();
  }
  expect(api.get).toHaveBeenLastCalledWith(queuePath, { ...scope.requestConfig, params: { date: monday } });

  await openWork(wednesday, 2);
  expect(await screen.findByRole("button", { name: "Record exception" })).toBeEnabled();
  expect(api.get).toHaveBeenLastCalledWith(queuePath, { ...scope.requestConfig, params: { date: wednesday } });
  expect(api.post).not.toHaveBeenCalled();
});

test("R008 a pending exception refreshes its week without replacing another selected work record", async () => {
  let finish;
  let committed = false;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  serve({
    readWeek: () => week([
      day(monday, [workSummary(committed ? savedRow : openRow), workSummary(secondRow)], committed ? null : review),
    ]),
    readQueue: () => [committed ? savedRow : openRow, secondRow],
  });
  render(panel());
  await openWork();
  await screen.findByRole("button", { name: "Record exception" });
  startSave();
  expect(button("Save exception")).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/training-work/work-a/exception",
    expect.objectContaining({ request_id: expect.any(String), version: 1, reason }), scope.requestConfig);
  click(workButton(monday, 2));
  expect(await screen.findByText(/2026-11-23 · slot 2 · Planned lunge/)).toBeVisible();
  expect(allWeekGets()).toHaveLength(1);

  await act(async () => {
    committed = true;
    finish({ data: savedRow });
  });
  const mondayDay = within(screen.getByRole("heading", { name: monday }).closest("section"));
  const firstWork = within(mondayDay.getByText("Planned ride · slot 1").closest("li"));
  expect(firstWork.queryByText("exception")).toBeVisible();
  expect(mondayDay.queryByText(review)).not.toBeInTheDocument();
  expect(screen.queryByText(/2026-11-23 · slot 2 · Planned lunge/)).toBeVisible();
  expect(screen.queryByText("Exception recorded.")).toHaveFocus();
  expect(allWeekGets()).toHaveLength(2);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("R008 a confirmed exception refreshes the displayed Monday after the barn week rolls over", async () => {
  let finish;
  let committed = false;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  serve({
    readWeek: config => {
      if (committed && config.params?.week_of !== monday) {
        return week([day(nextMonday, [{ ...safeLesson, start_time: `${nextMonday}T16:00:00Z`, trainer_name: "New week coach" }])], nextMonday);
      }
      return week([day(monday, [workSummary(committed ? savedRow : openRow)])]);
    },
  });
  render(panel());
  await openWork();
  await screen.findByRole("button", { name: "Record exception" });
  startSave();
  expect(allWeekGets()).toEqual([[weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }]]);

  await act(async () => {
    committed = true;
    finish({ data: savedRow });
  });
  expect(allWeekGets()).toEqual([
    [weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }],
    [weekPath, { ...scope.requestConfig, params: { week_of: monday, rides: "shown", days_off: "shown" } }],
  ]);
  expect(screen.queryByText(`Week of ${monday} · America/Chicago`)).toBeVisible();
  expect(screen.queryByText("exception")).toBeVisible();
  expect(screen.queryByText(/New week coach/)).not.toBeInTheDocument();
  expect(screen.queryByText("Exception recorded.")).toHaveFocus();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each(["horse", "user", "barn", "week"])("R008 an exception receipt cannot refresh or focus a different %s", async boundary => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  api.get.mockImplementation((path, config) => {
    if (path === queuePath) return ok(queue(monday, [openRow]));
    if (!path.endsWith("/training-week")) throw new Error(`Unexpected GET ${path}`);
    const requestDay = config.params?.week_of || monday;
    const id = path === weekPath ? horseId : "h2";
    const foreign = id !== horseId || config._expectedUser !== trainer.id ||
      config._expectedBarn !== scope.barnId || requestDay !== monday;
    return ok(week([day(requestDay, foreign ? [{ ...safeLesson, start_time: `${requestDay}T16:00:00Z`, trainer_name: "Current scope coach" }] :
      [workSummary(openRow)])], requestDay, id));
  });
  const view = render(panel());
  await openWork();
  await screen.findByRole("button", { name: "Record exception" });
  startSave();
  expect(api.post).toHaveBeenCalledTimes(1);

  if (boundary === "week") click("Next week");
  if (boundary === "horse") view.rerender(panel({ id: "h2" }));
  if (boundary === "user") {
    const user = { ...trainer, id: "trainer2" };
    view.rerender(panel({ user, requestScope: scopeFor(user, "barn1") }));
  }
  if (boundary === "barn") view.rerender(panel({ requestScope: scopeFor(trainer, "barn2") }));
  expect(await screen.findByText(/Current scope coach/)).toBeVisible();
  const reads = allWeekGets();
  expect(reads).toHaveLength(2);
  const focus = document.activeElement;
  await act(async () => finish({ data: savedRow }));
  expect(allWeekGets()).toEqual(reads);
  expect(screen.queryByText(/Current scope coach/)).toBeVisible();
  expect(screen.queryByText(/Exception recorded|Arena flooded/)).not.toBeInTheDocument();
  expect(document.activeElement).toBe(focus);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test.each([["null", null], ["non-object", "unexpected session"]])(
  "R002 a %s session produces a retryable week error without rendering stale data", async (_kind, malformed) => {
    let attempts = 0;
    serve({ readWeek: config => {
      if (!config.params?.week_of) return week([day(monday, [safeLesson])]);
      const nextLesson = { ...safeLesson, start_time: `${nextMonday}T16:00:00Z`, trainer_name: "Recovered coach" };
      return week([day(nextMonday, [++attempts === 1 ? malformed : nextLesson])], nextMonday);
    } });
    render(panel());
    expect(await screen.findByText(/Shared coach/)).toBeVisible();
    await act(async () => click("Next week"));
    expect(screen.queryByText("Unexpected render error")).not.toBeInTheDocument();
    expect(screen.queryByText(/Could not load the training week/)).toBeVisible();
    expect(screen.queryByText(/Shared coach|No sessions to show|Recorded session/)).not.toBeInTheDocument();

    click("Try again");
    expect(await screen.findByText(/Recovered coach/)).toBeVisible();
    expect(allWeekGets()).toEqual([
      [weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }],
      [weekPath, { ...scope.requestConfig, params: { week_of: nextMonday, rides: "shown", days_off: "shown" } }],
      [weekPath, { ...scope.requestConfig, params: { week_of: nextMonday, rides: "shown", days_off: "shown" } }],
    ]);
    expect(api.post).not.toHaveBeenCalled();
  },
);

test.each([
  ["absent", {}],
  ["null", { policy: null }],
  ["malformed", { policy: { terms_version: "unknown", text: "Unverified terms" } }],
])("R008 an exception with %s policy still shows its safe receipt fields", async (_kind, policy) => {
  const row = { ...savedRow, exception: {
    kind: receipt.kind, reason, makeup: receipt.makeup, actual_segments: receipt.actual_segments,
    fees_changed: false, commitment_changed: "false", ...policy,
  } };
  serve({ readWeek: () => week([day(monday, [workSummary(row)])]), readQueue: () => [row] });
  render(panel());
  const record = await screen.findByRole("button", { name: workButton(monday, 1), exact: true });
  await act(async () => fireEvent.click(record));
  expect(screen.queryByText("Unexpected render error")).not.toBeInTheDocument();
  expect(screen.queryByText(/Accepted policy unavailable/i)).toBeVisible();
  expect(screen.queryByText(/Accepted terms version|Unverified terms/)).not.toBeInTheDocument();
  expect(screen.queryByText(reason)).toBeVisible();
  expect(screen.queryByText("Actual work · hand walk · 12 min")).toBeVisible();
  expect(screen.queryByText("Per accepted policy")).toBeVisible();
  expect(screen.queryByText("Fees unchanged by this exception.")).toBeVisible();
  expect(screen.queryByText("Weekly commitment unchanged by this exception.")).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test.each([[499, true], [499, false], [500, true], [500, false]])(
  "R009 reports possible plan limits for %i returned records with a permitted new goal (%s)", async (count, permitted) => {
    const permittedPlan = {
      id: "eligible", data: { horse_id: horseId, trainer_user_id: trainer.id, goal: "Lengthen stride" },
    };
    const plans = Array.from({ length: count - Number(permitted) }, (_, i) => ({
      id: `other-${i}`, data: { horse_id: "h2", trainer_user_id: trainer.id, goal: "Other horse goal" },
    }));
    if (permitted) plans.push(permittedPlan);
    serve({ readWeek: () => week([day(monday, [workSummary(completedRow)])]),
      readQueue: () => [completedRow], plans });
    render(panel());
    await openWork();
    await screen.findByRole("button", { name: "Edit linked goals" });
    await act(async () => click("Edit linked goals"));

    expect(screen.queryByRole("checkbox", { name: existingLink.goal })).toBeChecked();
    expect(screen.queryByRole("checkbox", { name: "Other horse goal" })).not.toBeInTheDocument();
    const newGoal = screen.queryByRole("checkbox", { name: "Lengthen stride" });
    if (permitted) expect(newGoal).toBeVisible();
    else expect(newGoal).not.toBeInTheDocument();
    expect(api.get.mock.calls.filter(([path]) => path === goalsPath)).toEqual([[goalsPath, scope.requestConfig]]);
    expect(api.post).not.toHaveBeenCalled();

    const notice = screen.queryByText(/More training plan goals may exist/i);
    if (count === 500) expect(notice).toBeVisible();
    else expect(notice).not.toBeInTheDocument();
    expect(screen.queryByText(/No .*goals (exist|are available)/i)).not.toBeInTheDocument();
    const empty = screen.queryByText("No current plan goals were returned for this session.");
    if (!permitted && count < 500) expect(empty).toBeVisible();
  },
);
