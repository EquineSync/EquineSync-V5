import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingWeekPanel from "./TrainingWeekPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const sunday = "2026-11-29";
const first = { horseId: "h1", userId: "trainer1", barnId: "barn1" };
const changes = [
  ["barn", { ...first, barnId: "barn2" }],
  ["user", { ...first, userId: "trainer2" }],
  ["horse", { ...first, horseId: "h2" }],
];
const weekPath = ({ horseId }) => `/horses/${horseId}/training-week`;
const requestConfig = ({ userId, barnId }) => ({ _expectedUser: userId, _expectedBarn: barnId });
const resolveScope = () => () => true;
const ok = data => Promise.resolve({ data });
const fail = status => Promise.reject({ response: { status, data: { detail: "Private server detail" } } });
const days = Array.from({ length: 7 }, (_, i) => ({
  date: `2026-11-${23 + i}`, sessions: [], review: null,
}));
const work = { kind: "program_work", id: "old-work", slot: 1, planned: "ride", state: "completed" };
const lesson = trainer_name => ({ id: "lesson", kind: "lesson", trainer_name });

function week(horseId, session) {
  return {
    horse: { id: horseId }, week_of: monday, barn_timezone: "America/Chicago", truncated: false,
    days: [{ ...days[0], sessions: [session] }, ...days.slice(1)],
    limits: ["Only recorded sessions appear."],
  };
}

function panel(identity) {
  const user = { id: identity.userId, role: "trainer", barn_id: identity.barnId };
  const scope = { barnId: identity.barnId, requestConfig: requestConfig(identity), capture: resolveScope };
  return <TrainingWeekPanel horseId={identity.horseId} user={user} scope={scope} />;
}

function expectDefault(identity, call) {
  const [path, config] = call;
  expect(path).toBe(weekPath(identity));
  expect(config).toEqual(expect.objectContaining(requestConfig(identity)));
  expect(config.params || {}).not.toHaveProperty("week_of");
}

function isScope(config, identity) {
  return config?._expectedBarn === identity.barnId && config?._expectedUser === identity.userId;
}

beforeEach(() => {
  jest.resetAllMocks();
});

afterEach(() => {
  jest.useRealTimers();
});

test("R002 makes one omitted GET and renders server Monday across the browser date boundary", async () => {
  jest.useFakeTimers("modern");
  jest.setSystemTime(new Date("2026-11-30T02:00:00Z"));
  api.get.mockImplementation(path => path === weekPath(first) ?
    ok(week(first.horseId, lesson("Sunday barn week"))) : ok({ date: sunday }));
  render(panel(first));
  expect(await screen.findByText(`Week of ${monday} · America/Chicago`)).toBeVisible();
  expect(screen.getByText(/Sunday barn week/)).toBeVisible();
  expect(api.get).toHaveBeenCalledTimes(1);
  expectDefault(first, api.get.mock.calls[0]);
});

test("R002 retries the failed omitted GET and clears it when the next read ends the sign-in", async () => {
  const result = [() => fail(503), () => ok(week(first.horseId, lesson("Returned lesson"))), () => fail(401)];
  api.get.mockImplementation(path => path === weekPath(first) ? result.shift()() : ok({ date: sunday }));
  render(panel(first));
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText(/Returned lesson/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Next week" }));
  expect(await screen.findByRole("link", { name: "Sign in again" })).toBeVisible();
  expect(screen.queryByText(/Returned lesson|No sessions to show|Private server detail/)).not.toBeInTheDocument();
  const calls = api.get.mock.calls;
  expect(calls).toHaveLength(3);
  expectDefault(first, calls[0]);
  expectDefault(first, calls[1]);
  expect(calls[2]).toEqual([weekPath(first),
    expect.objectContaining({ ...requestConfig(first), params: { week_of: "2026-11-30", rides: "shown", days_off: "shown" } })]);
});

test.each(changes)("R002 cannot revive an old initial week after a %s switch", async (_dimension, next) => {
  let release;
  api.get.mockImplementation((path, cfg) => {
    if (path === "/training/loggable-horses") return ok({ date: sunday });
    if (path === weekPath(next) && isScope(cfg, next)) return ok(week(next.horseId, lesson("Current lesson")));
    if (path === weekPath(first) && isScope(cfg, first)) return new Promise(resolve => { release = resolve; });
    throw new Error("Unexpected endpoint or selected-barn scope");
  });
  const page = render(panel(first));
  await waitFor(() => expect(release).toBeDefined());
  page.rerender(panel(next));
  expect(await screen.findByText(/Current lesson/)).toBeVisible();
  await act(async () => { release({ data: week(first.horseId, lesson("Previous lesson")) }); });
  expect(screen.getByText(/Current lesson/)).toBeVisible();
  expect(screen.queryByText(/Previous lesson/)).not.toBeInTheDocument();
  const calls = api.get.mock.calls;
  expect(calls).toHaveLength(2);
  expectDefault(first, calls[0]);
  expectDefault(next, calls[1]);
});

test.each(changes)("R008–R010 discard outstanding work intake after a %s switch", async (_dimension, next) => {
  let releaseQueue;
  api.get.mockImplementation((path, cfg) => {
    if (path === "/training/loggable-horses") return ok({ date: sunday });
    if (path === weekPath(next) && isScope(cfg, next)) return ok(week(next.horseId, lesson("Current lesson")));
    if (path === weekPath(first) && isScope(cfg, first)) return ok(week(first.horseId, work));
    if (path === "/training-work/queue") return new Promise(resolve => { releaseQueue = resolve; });
    throw new Error("Unexpected endpoint or selected-barn scope");
  });
  const page = render(panel(first));
  fireEvent.click(await screen.findByRole("button", { name: /View work record/ }));
  await waitFor(() => expect(releaseQueue).toBeDefined());
  expect(api.get).toHaveBeenCalledWith("/training-work/queue",
    { ...requestConfig(first), params: { date: monday } });
  page.rerender(panel(next));
  expect(await screen.findByText(/Current lesson/)).toBeVisible();
  await act(async () => {
    releaseQueue({ data: { date: monday, open: [], outside_enrollment: [], settled_for_this_day: [{
      ...work, horse_id: first.horseId, trainer_user_id: first.userId, date: monday, version: 2,
      planned_category: "ride", completion: { notes: "Previous work notes", segments: [] },
    }] } });
  });
  expect(screen.queryByText(/Previous work notes/)).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Work Record" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Record exception|Edit linked goals|Correct record/ })).not.toBeInTheDocument();
  expect(api.get.mock.calls.filter(([path]) => path === "/training-work/queue")).toHaveLength(1);
  expect(api.post).not.toHaveBeenCalled();
});
