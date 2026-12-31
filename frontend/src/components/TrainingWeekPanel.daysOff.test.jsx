import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingWeekPanel from "./TrainingWeekPanel";
import { api } from "../lib/api";

// FF-13-R002 C3: a horse's planned days off on its training week. The server decides who may plan or remove one; the
// screen shows who planned it and offers only what the server says this reader may do.
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const days = Array.from({ length: 7 }, (_, i) => ({ date: `2026-11-${23 + i}`, sessions: [], review: null,
  day_off: null, may_plan_day_off: false }));
const shownLine = "Days off show here with who planned them. Turnout is not recorded here.";
const base = { horse: { id: "h1", name: "Aspen" }, week_of: monday, barn_timezone: "America/Chicago", truncated: false,
  limits: ["Only recorded sessions appear.", "Rides line.", shownLine] };
const byTrainer = { id: "dof_1", recorded_as: "trainer", recorded_by_name: "Sam Lee", recorded_at: "2026-11-20T10:00:00Z",
  may_remove: false };
const byOwner = { id: "dof_2", recorded_as: "owner", recorded_by_name: null, recorded_at: "2026-11-20T11:00:00Z", may_remove: true };
const scope = { capture: () => () => true, requestConfig: { _expectedUser: "owner1", _expectedBarn: "barn1" } };
const owner = { role: "horse_owner", id: "owner1" };
const weekPath = "/horses/h1/training-week";
const firstRead = [weekPath, { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }];
const reRead = [weekPath, { ...scope.requestConfig, params: { week_of: monday, rides: "shown", days_off: "shown" } }];
const ok = data => Promise.resolve({ data });
// Each change carries a request id, so the same change sent again after a lost answer is made once.
const requestId = expect.stringMatching(/^[A-Za-z0-9_-]{6,128}$/);
const weekWith = changes => ({ ...base, days: days.map(day => ({ ...day, ...(changes[day.date] || {}) })) });
function serve(view) {
  api.get.mockImplementation(path => {
    if (path === weekPath) return ok(view);
    throw Error("Unexpected route");
  });
}
const mount = (user = owner, ownerView = true) =>
  render(<TrainingWeekPanel horseId="h1" user={user} scope={scope} ownerView={ownerView} />);
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("a planned day off says who planned it, and the week asks for days off", async () => {
  serve(weekWith({ "2026-11-24": { day_off: byTrainer }, "2026-11-25": { day_off: byOwner } }));
  mount();
  expect(await screen.findByText("Day off · planned by Sam Lee (the program trainer)")).toBeVisible();
  // A closed account's day off says only which side planned it.
  expect(screen.getByText("Day off · planned by the horse's owner")).toBeVisible();
  expect(screen.getByText(shownLine)).toBeVisible();
  expect(api.get.mock.calls).toEqual([firstRead]);
  // Only the day off this reader may remove offers Remove; no day offers a plan the server didn't.
  expect(screen.getAllByRole("button", { name: "Remove Day Off" })).toHaveLength(1);
  expect(screen.getByTestId("training-week-remove-day-off-2026-11-25")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Plan Day Off" })).toBeNull();
});

test("Plan Day Off sends that day, says so, and reads the week again", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true } }));
  api.post.mockResolvedValue({ data: { date: "2026-11-25", day_off: { ...byOwner, id: "dof_3" } } });
  mount();
  fireEvent.click(await screen.findByTestId("training-week-plan-day-off-2026-11-25"));
  expect(await screen.findByText("Day off planned for 2026-11-25.")).toBeVisible();
  expect(api.post.mock.calls).toEqual([["/horses/h1/training-week/days-off", { date: "2026-11-25", request_id: requestId },
    scope.requestConfig]]);
  await waitFor(() => expect(api.get.mock.calls).toEqual([firstRead, reRead]));
});

test("a trainer on the staff view plans a day off too, as the server allows", async () => {
  serve(weekWith({ "2026-11-26": { may_plan_day_off: true } }));
  api.post.mockResolvedValue({ data: { date: "2026-11-26", day_off: byTrainer } });
  mount({ role: "trainer", id: "trainer1" }, false);
  fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByText("Day off planned for 2026-11-26.")).toBeVisible();
});

test("Remove Day Off sends the removal of that day off and reads the week again", async () => {
  serve(weekWith({ "2026-11-25": { day_off: byOwner } }));
  api.post.mockResolvedValue({ data: { date: "2026-11-25", day_off: null } });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Remove Day Off" }));
  expect(await screen.findByText("Day off removed for 2026-11-25.")).toBeVisible();
  expect(api.post.mock.calls).toEqual([["/horses/h1/training-week/days-off/dof_2/remove", { request_id: requestId },
    scope.requestConfig]]);
  await waitFor(() => expect(api.get.mock.calls).toEqual([firstRead, reRead]));
});

test("a refusal says the server's sentence and reads the week again", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true } }));
  api.post.mockRejectedValue({ response: { status: 409, data: { detail: "A day off is already planned for this day." } } });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByText("A day off is already planned for this day. Reading this week again.")).toBeVisible();
  await waitFor(() => expect(api.get.mock.calls).toEqual([firstRead, reRead]));
});

test("a failed save says so without the server's words and reads the week again", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true } }));
  api.post.mockRejectedValue({ response: { status: 500, data: { detail: "private detail" } } });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByText("Could not confirm the day off for 2026-11-25. Try again. Reading this week again."))
    .toBeVisible();
  expect(screen.queryByText(/private detail/)).toBeNull();
  await waitFor(() => expect(api.get.mock.calls).toEqual([firstRead, reRead]));
});

test("one change at a time: while one saves, no day-off button sends another", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true }, "2026-11-26": { day_off: byOwner } }));
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByRole("button", { name: "Saving..." })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Remove Day Off" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Remove Day Off" }));
  expect(api.post).toHaveBeenCalledTimes(1);
  finish({ data: { date: "2026-11-25", day_off: byOwner } });
  expect(await screen.findByText("Day off planned for 2026-11-25.")).toBeVisible();
});

test("an ended sign-in on a save says sign in again and reads nothing more", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true } }));
  api.post.mockRejectedValue({ response: { status: 401, data: { detail: "Not authenticated" } } });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByText(/Sign in again/)).toBeVisible();
  expect(api.get.mock.calls).toEqual([firstRead]);
  expect(screen.queryByText(/Reading this week again/)).toBeNull();
});

test("a day off or a plan in a shape the server never sends is not shown", async () => {
  serve(weekWith({ "2026-11-24": { day_off: "dof_1" }, "2026-11-25": { day_off: { recorded_as: "owner" } },
    "2026-11-26": { may_plan_day_off: "true" } }));
  mount();
  expect(await screen.findByText("Week of 2026-11-23 · America/Chicago")).toBeVisible();
  expect(screen.queryByText(/^Day off/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Day Off/ })).toBeNull();
});

test("a change whose answer was lost goes again with the same request id; an answered one starts a new id", async () => {
  serve(weekWith({ "2026-11-25": { may_plan_day_off: true } }));
  api.post.mockRejectedValueOnce(new Error("Network Error"))
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: "A day off is already planned for this day." } } })
    .mockResolvedValueOnce({ data: { date: "2026-11-25", day_off: byOwner } });
  mount();
  const plan = async () => fireEvent.click(await screen.findByRole("button", { name: "Plan Day Off" }));
  await plan();
  expect(await screen.findByText(/Could not confirm the day off for 2026-11-25/)).toBeVisible();
  await plan();
  expect(await screen.findByText(/already planned for this day/)).toBeVisible();
  await plan();
  expect(await screen.findByText("Day off planned for 2026-11-25.")).toBeVisible();
  const [lost, again, fresh] = api.post.mock.calls.map(call => call[1].request_id);
  expect(again).toBe(lost);           // no answer: the same change, the same id
  expect(fresh).not.toBe(again);      // a refusal is an answer: the next change is a new request
});

test("barn management's week shows other trainers' sessions as such, with days off and no session actions", async () => {
  const masked = { kind: "other_trainer_session", counts_toward_review: true };
  // Its own program work outside its enrollment comes with no id: it reads as its own and opens nothing.
  const ownWork = { kind: "program_work", slot: 1, planned: "ride", state: "open", counts_toward_review: true };
  serve(weekWith({ "2026-11-23": { sessions: [masked] }, "2026-11-24": { sessions: [ownWork] },
    "2026-11-26": { sessions: [masked], may_plan_day_off: true } }));
  api.post.mockResolvedValue({ data: { date: "2026-11-26", day_off: { ...byOwner, recorded_as: "barn" } } });
  mount({ role: "barn_manager", id: "manager1" }, false);
  expect(await screen.findAllByText("Another trainer’s session")).toHaveLength(2);
  expect(screen.getByText("Planned ride · slot 1")).toBeVisible();
  expect(screen.queryByRole("button", { name: /work record/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Plan Day Off" }));
  expect(await screen.findByText("Day off planned for 2026-11-26.")).toBeVisible();
});
