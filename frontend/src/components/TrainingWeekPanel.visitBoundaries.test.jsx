import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { AxiosError } from "axios";
import { activeBarn, api, sessionIdentity, tokens } from "../lib/api";
import TrainingWeekPanel from "./TrainingWeekPanel";

const monday = "2026-11-23";
const nextMonday = "2026-11-30";
const user = { id: "trainer1", role: "trainer", barn_id: "barn1" };
const horseId = "h1";
const weekPath = "/horses/h1/training-week";
const queuePath = "/training-work/queue";
const plansPath = "/feature-modules/training-plans";
const exceptionPath = "/training-work/work-a/exception";
const reason = "The arena flooded.";
const draft = "Draft for slot two.";
const rowA = {
  id: "work-a", horse_id: horseId, trainer_user_id: user.id, version: 1, date: monday,
  slot: 1, planned_category: "ride", state: "open", goal_links: [], corrections: [],
};
const rowB = { ...rowA, id: "work-b", slot: 2, planned_category: "lunge" };
const completedA = {
  ...rowA, version: 2, state: "completed",
  completion: { performer_user_id: user.id, notes: "Completed warm-up.",
    segments: [{ category: "hand_walk", measured_minutes: 15 }] },
};
const savedA = {
  ...rowA, version: 2, state: "exception", exception: {
    kind: "weather", reason, makeup: "per_policy", actual_segments: [],
    policy: { terms_version: 3, text: "Make up within one week." },
    fees_changed: false, commitment_changed: false, recorded_by_user_id: user.id,
    recorded_at: "2026-11-23T19:00:00Z",
  },
};

function deferred() {
  let resolve;
  const promise = new Promise(complete => { resolve = complete; });
  return { promise, resolve };
}

const reply = (config, data) => ({ config, data, status: 200, statusText: "OK", headers: {} });
function refused(config, status) {
  const data = { detail: status === 401 ? "Session ended" : "Restricted server detail" };
  throw new AxiosError(`Request failed with status code ${status}`, undefined, config, undefined,
    { ...reply(config, data), status });
}

function queue(date, rows, truncated = false) {
  return { date, truncated, outside_enrollment: [],
    open: rows.filter(row => row.state === "open").map(row => ({ ...row, carried_from_earlier_day: row.date < date })),
    settled_for_this_day: rows.filter(row => row.state !== "open" && row.date === date) };
}

function week(id, date, rows) {
  const sessions = rows.map(row => ({ kind: "program_work", id: row.id, slot: row.slot, planned: row.planned_category,
    state: row.state, counts_toward_review: row.state !== "exception" }));
  return { horse: { id, name: "Juniper" }, week_of: date, barn_timezone: "America/Chicago",
    days: [{ date, sessions, review: sessions.filter(row => row.counts_toward_review).length > 1
      ? "More than one session is recorded for this day; a person should check it." : null }],
    limits: ["Only recorded sessions appear; anything not entered in EquineSync is missing."], truncated: false };
}

function panel(adapter, { actor = user, horse = horseId } = {}) {
  const scope = {
    barnId: actor.barn_id, requestConfig: { adapter, _expectedUser: actor.id, _expectedBarn: actor.barn_id },
    // Exercise the component's visit boundary separately from the Axios identity fence.
    capture: () => () => true,
  };
  return <TrainingWeekPanel horseId={horse} user={actor} scope={scope} />;
}

function confirmSession(actor = user, token = "test-access") {
  tokens.set({ token });
  sessionIdentity.set(actor);
}

const button = name => screen.getByRole("button", { name, exact: true });
const queryButton = name => screen.queryByRole("button", { name, exact: true });
const recordLabel = slot => `View work record for ${monday}, slot ${slot}`;
const weekOf = date => screen.queryByText(`Week of ${date} · America/Chicago`);
const signIn = () => screen.queryByRole("link", { name: "Sign in again" });
const draftField = () => screen.queryByLabelText("Exception reason");
const update = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

async function click(element) {
  await act(async () => { fireEvent.click(element); });
}

async function openSlot(slot) {
  await click(await screen.findByRole("button", { name: recordLabel(slot), exact: true }));
}

function fillException(text) {
  fireEvent.click(button("Record exception"));
  update("Exception type", "weather");
  update("Exception reason", text);
}

beforeEach(() => {
  activeBarn.clear();
  tokens.clear();
  confirmSession(); // Access-only sessions deliver a regular 401 to the caller in api.js.
});
afterEach(() => {
  jest.restoreAllMocks();
  activeBarn.clear();
  sessionIdentity.set(null);
  tokens.clear();
});

async function revisitDuringSave({ holdSettledQueue = false } = {}) {
  const pendingPost = deferred();
  const pendingQueue = deferred();
  let current = rowA;
  const adapter = jest.fn(async config => {
    if (config.url === weekPath) {
      const date = config.params?.week_of ?? monday;
      return reply(config, week(horseId, date, date === monday ? [current] : []));
    }
    if (config.url === queuePath) {
      if (holdSettledQueue && current === savedA) await pendingQueue.promise;
      return reply(config, queue(config.params.date, [current]));
    }
    if (config.url === exceptionPath) {
      await pendingPost.promise;
      return reply(config, savedA);
    }
    throw new Error(`Unexpected request ${config.url}`);
  });
  render(panel(adapter));
  await openSlot(1);
  fillException(reason);
  await click(button("Save exception"));
  const firstPost = adapter.mock.calls.find(([config]) => config.url === exceptionPath)?.[0];
  expect(firstPost?.method).toBe("post");
  expect(firstPost?.data && JSON.parse(firstPost.data)).toEqual({
    version: 1, request_id: expect.any(String), kind: "weather", reason, makeup: "per_policy", actual_segments: [],
  });
  await click(button("Next week"));
  expect(weekOf(nextMonday)).toBeVisible();
  await click(button("Previous week"));
  expect(weekOf(monday)).toBeVisible();
  await openSlot(1);
  const calls = () => adapter.mock.calls.map(([config]) => config);
  return {
    calls,
    postCount: () => calls().filter(config => config.url === exceptionPath).length,
    finish: () => act(async () => { current = savedA; pendingPost.resolve(); }),
    finishQueue: () => act(async () => { pendingQueue.resolve(); }),
  };
}

test("returning to Monday before a save settles cannot resubmit the same work version", async () => {
  const visit = await revisitDuringSave();
  const edit = queryButton("Record exception");
  if (edit && !edit.matches(":disabled")) {
    fillException(reason);
    const save = queryButton("Save exception");
    if (save) await click(save);
  }
  const postsWhilePending = visit.postCount();
  await visit.finish();
  expect(postsWhilePending).toBe(1);
});

test("an earlier visit's confirmed exception refreshes the revisited Monday without its old notice", async () => {
  const visit = await revisitDuringSave({ holdSettledQueue: true });
  const row = () => within(button(recordLabel(1)).closest("li"));
  expect(row().queryByText("open")).toBeVisible();
  const before = visit.calls().length;

  await visit.finish();
  const newReads = visit.calls().slice(before);
  const showedReceiptDuringQueueRead = Boolean(screen.queryByText(reason));
  await visit.finishQueue();
  const weekReads = newReads.filter(config => config.url === weekPath);
  expect(weekReads.map(config => [config.params?.week_of, config._expectedUser, config._expectedBarn]))
    .toContainEqual([monday, user.id, user.barn_id]);
  expect(weekReads.every(config => config.params?.week_of === monday)).toBe(true);
  expect(weekOf(monday)).toBeVisible();
  expect(row().queryByText("exception")).toBeVisible();
  expect(visit.calls().slice(before)).toContainEqual(expect.objectContaining({
    url: queuePath, params: { date: monday }, _expectedUser: user.id, _expectedBarn: user.barn_id,
  }));
  expect(showedReceiptDuringQueueRead).toBe(false);
  expect(screen.queryByText(reason)).toBeVisible();
  expect(screen.queryByText("Exception recorded.")).not.toBeInTheDocument();
  expect(visit.postCount()).toBe(1);
});

async function holdGoalRead() {
  const pending = deferred();
  // Observe the caller's promise without bypassing either Axios interceptor.
  const get = jest.spyOn(api, "get");
  const adapter = jest.fn(async config => {
    const requestedHorse = /^\/horses\/([^/]+)\/training-week$/.exec(config.url);
    if (requestedHorse) {
      const date = config.params?.week_of ?? monday;
      const id = requestedHorse[1];
      const originalBarnReader = config._expectedUser === user.id && config._expectedBarn === user.barn_id;
      const rows = originalBarnReader && id === horseId && date === monday ? [completedA, rowB] : [];
      return reply(config, week(id, date, rows));
    }
    if (config.url === queuePath) return reply(config, queue(config.params.date, [completedA, rowB]));
    if (config.url === plansPath) refused(config, await pending.promise);
    throw new Error(`Unexpected request ${config.url}`);
  });
  const view = render(panel(adapter));
  await openSlot(1);
  await click(button("Edit linked goals"));
  expect(screen.queryByText("Loading plan goals…")).toBeVisible();
  const plansRequest = adapter.mock.calls.find(([config]) => config.url === plansPath)?.[0];
  expect(plansRequest?.headers.Authorization).toBe("Bearer test-access");
  expect(tokens.getRefresh()).toBeNull();
  const requestIndex = get.mock.calls.findIndex(([path]) => path === plansPath);
  const outcome = get.mock.results[requestIndex].value.catch(error => error);
  return {
    view, adapter,
    settle: async status => {
      await act(async () => { pending.resolve(status); await outcome; });
      return outcome;
    },
  };
}

async function editB() {
  await openSlot(2);
  fillException(draft);
  expect(draftField()).toHaveValue(draft);
}

test("a terminal goal GET 401 from a closed editor clears the same visit and its newer selection", async () => {
  const request = await holdGoalRead();
  await editB();
  expect((await request.settle(401)).response?.status).toBe(401);
  expect(signIn()).toBeVisible();
  expect(weekOf(monday)).not.toBeInTheDocument();
  expect(draftField()).not.toBeInTheDocument();
  expect(screen.queryByText("Session ended")).not.toBeInTheDocument();
});

test("a late non-auth goal GET failure leaves another editor on the same visit intact", async () => {
  const request = await holdGoalRead();
  await editB();
  expect((await request.settle(503)).response?.status).toBe(503);
  expect(draftField()).toHaveValue(draft);
  expect(signIn()).not.toBeInTheDocument();
  expect(screen.queryByText(/Could not load plan goals|Restricted server detail/)).not.toBeInTheDocument();
});

test.each(["week", "horse", "role", "user", "barn", "auth generation"])(
  "a late goal GET 401 cannot clear the current %s view", async boundary => {
    const { view, adapter, settle } = await holdGoalRead();
    if (boundary === "week") await click(button("Next week"));
    if (boundary === "horse") view.rerender(panel(adapter, { horse: "h2" }));
    if (boundary === "role") view.rerender(panel(adapter, { actor: { ...user, role: "barn_manager" } }));
    if (boundary === "user" || boundary === "barn") {
      const actor = boundary === "user" ? { ...user, id: "trainer2" } : { ...user, barn_id: "barn2" };
      confirmSession(actor, "replacement-access");
      view.rerender(panel(adapter, { actor }));
    }
    if (boundary === "auth generation") {
      confirmSession(user, "replacement-access");
      await editB();
    }
    const date = boundary === "week" ? nextMonday : monday;
    await screen.findByText(`Week of ${date} · America/Chicago`);
    const focus = draftField() || button("Next week");
    focus.focus();

    const error = await settle(401);
    if (["user", "barn", "auth generation"].includes(boundary)) {
      expect(error.message).toMatch(/earlier session or barn/i);
      expect(error.response).toBeUndefined();
    } else {
      expect(error.response?.status).toBe(401);
    }
    expect(signIn()).not.toBeInTheDocument();
    expect(weekOf(date)).toBeVisible();
    expect(focus).toHaveFocus();
    if (boundary === "auth generation") expect(draftField()).toHaveValue(draft);
  },
);

const limitedRows = Array.from({ length: 1000 }, (_, index) => ({
  ...rowA, id: `other-work-${index}`, horse_id: `other-horse-${index}`, date: "2026-11-22",
}));

function singleRecord(initial) {
  let available = initial == null;
  const adapter = jest.fn(async config => {
    if (config.url === weekPath) return reply(config, week(horseId, monday, [rowA]));
    if (config.url === queuePath) {
      if (available) return reply(config, queue(config.params.date, [rowA]));
      if (initial === "limited") return reply(config, queue(config.params.date, limitedRows, true));
      refused(config, initial);
    }
    throw new Error(`Unexpected request ${config.url}`);
  });
  render(panel(adapter));
  return {
    authorize: () => { available = true; },
    queueReads: () => adapter.mock.calls.map(([config]) => config).filter(config => config.url === queuePath),
  };
}

test.each([403, 404, "limited"])("a single unavailable work record (%s) can be retried from its week", async initial => {
  const server = singleRecord(initial);
  await openSlot(1);
  expect(screen.queryByText(initial === "limited"
    ? "The queue was limited. This record could not be loaded." : "This view is unavailable.")).toBeVisible();
  expect(queryButton("Record exception")).not.toBeInTheDocument();
  expect(screen.queryByText("Restricted server detail")).not.toBeInTheDocument();
  server.authorize();

  const priorReads = server.queueReads().length;
  const retry = screen.queryByRole("button", { name: /^(try again|retry work record)$/i });
  if (retry) await click(retry);
  else await openSlot(1);
  expect(queryButton("Record exception")).toBeVisible();
  expect(server.queueReads().slice(priorReads)).toEqual([expect.objectContaining({
    params: { date: monday }, _expectedUser: user.id, _expectedBarn: user.barn_id,
  })]);
});

test("selecting the same available work record again keeps its editable draft", async () => {
  singleRecord();
  await openSlot(1);
  fillException(reason);
  await openSlot(1);
  expect(draftField()).toHaveValue(reason);
  expect(queryButton("Save exception")).toBeEnabled();
});
