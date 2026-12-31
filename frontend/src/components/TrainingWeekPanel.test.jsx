import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import TrainingWeekPanel from "./TrainingWeekPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

const monday = "2026-11-23";
const days = Array.from({ length: 7 }, (_, i) => ({ date: `2026-11-${23 + i}`, sessions: [], review: null }));
const work = { id: "w1", kind: "program_work", planned: "ride", slot: 1, state: "open" };
const week = { horse: { id: "h1", name: "Aspen" }, week_of: monday, barn_timezone: "America/Chicago",
  days: [{ ...days[0], sessions: [work] }, ...days.slice(1)], truncated: false,
  limits: ["Owner rides are not recorded in EquineSync, so they are not shown.", "Days off and turnout are not recorded here yet."] };
const open = { id: "w1", version: 1, horse_id: "h1", trainer_user_id: "trainer1", date: monday, state: "open",
  slot: 1, planned_category: "ride", corrections: [], goal_links: [] };
const done = { ...open, version: 2, state: "completed",
  completion: { performer_user_id: "trainer1", segments: [{ category: "groundwork", measured_minutes: 20 }], notes: "Worked calmly." } };
const exception = { ...open, version: 2, state: "exception", exception: { kind: "weather", reason: "Rain", makeup: "per_policy",
  actual_segments: [{ category: "hand_walk", measured_minutes: 12 }], policy: { terms_version: 3, text: "Make up within one week." },
  fees_changed: false, commitment_changed: false } };
const queue = row => ({ date: monday, open: row.state === "open" ? [row] : [], outside_enrollment: [],
  settled_for_this_day: row.state !== "open" ? [row] : [], truncated: false });
const plans = { records: [
  { id: "linked", data: { horse_id: "h1", trainer_id: "trainer1", goal: "Steady rhythm" } },
  { id: "new", data: { horse_id: "h1", trainer_user_id: "trainer1", goal: "Lengthen stride" } },
  { id: "different", data: { horse_id: "h1", trainer_user_id: "another", goal: "Other trainer goal" } },
  { id: "otherhorse", data: { horse_id: "h2", trainer_user_id: "trainer1", goal: "Other horse goal" } }
] };
const ok = data => Promise.resolve({ data });
const rejected = status => Promise.reject({ response: { status, data: { detail: "private detail" } } });
const session = { role: "trainer", id: "trainer1" };
const scope = { capture: () => () => true, requestConfig: { _expectedUser: "trainer1", _expectedBarn: "barn1" } };
const mount = (user = session) => render(<TrainingWeekPanel horseId="h1" user={user} scope={scope} />);
const btn = name => screen.getByRole("button", { name });
const click = name => fireEvent.click(btn(name));
const choose = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
function serve({ row = open, weekRead = () => ok(week), queueRead = () => ok(queue(row)), planRead = () => ok(plans) } = {}) {
  api.get.mockImplementation(path => {
    if (path === "/horses/h1/training-week") return weekRead();
    if (path === "/training-work/queue") return queueRead();
    if (path === "/feature-modules/training-plans") return planRead();
    throw Error("Unexpected route");
  });
}
async function openRecord() {
  fireEvent.click(await screen.findByRole("button", { name: /View work record/ }));
  await screen.findByRole("heading", { name: "Work Record" });
}
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("R002 a ride its rider added shows as a ride with its length, never its rider, and the week asks for rides", async () => {
  const shown = "A ride shows here only if its rider added it from their own device, on a day the program runs.";
  serve({ weekRead: () => ok({ ...week, limits: [week.limits[0], shown], days: [
    { ...days[0], sessions: [{ kind: "ride_entry", id: "rre_1", duration_min: 60, counts_toward_review: true }] },
    { ...days[1], sessions: [{ kind: "ride_entry", id: "rre_2", duration_min: null, rider_name: "Hidden rider",
      counts_toward_review: true }] }, ...days.slice(2)] }) });
  mount({ role: "horse_owner", id: "owner1" });
  expect(await screen.findByText("A ride · 60 min")).toBeVisible();
  expect(screen.getByText(shown)).toBeVisible();
  // No length is said as none; a stray field is never read out.
  expect(screen.getAllByText(/^A ride( · \d+ min)?$/).map(node => node.textContent)).toEqual(["A ride · 60 min", "A ride"]);
  expect(screen.queryByText(/Hidden rider|Recorded session/)).toBeNull();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/training-week", { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } });
});

test("R002 lists the server's barn-local days and records, preserves limits and redacts other trainers", async () => {
  const review = "More than one session is recorded for this day; a person should check it.";
  serve({ weekRead: () => ok({ ...week, truncated: true, days: [{ ...days[0], review,
    sessions: [work, { kind: "lesson", trainer_name: "Jordan", actual_recorded: false },
      { kind: "other_trainer_session", trainer_name: "Hidden name" }, { kind: "training_log", discipline: "Dressage" }] }, ...days.slice(1)] }) });
  const { container } = mount();
  // The current week renders nothing until it is read, so a refused read never flashes a loading line.
  expect(container).toBeEmptyDOMElement();
  expect(await screen.findByText(review)).toBeVisible();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/training-week", { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } });
  for (const line of ["Planned ride", "Jordan", "Dressage", "Another trainer’s session", ...week.limits]) {
    expect(screen.queryByText(line, { exact: false })).toBeVisible();
  }
  expect(screen.queryByText(/more records/i)).toBeVisible();
  expect(screen.queryByText(/Hidden name|cleared for work/i)).toBeNull();
  expect(screen.queryAllByText("No sessions to show for this day.")).toHaveLength(6);
});

test("R002 server flags alone prompt review, including when multiple rows are present", async () => {
  serve({ weekRead: () => ok({ ...week, days: [{ ...days[0], sessions: [work, { kind: "lesson", attendance: "no_show" }] }, ...days.slice(1)] }) });
  mount();
  await screen.findByText(/planned ride/i);
  expect(screen.queryByText(/person should check|review overlap|overwork/i)).toBeNull();
  click("Previous week");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/horses/h1/training-week",
    { ...scope.requestConfig, params: { week_of: "2026-11-16", rides: "shown", days_off: "shown" } }));
});

// Lets the refused read settle: every pending promise callback runs before a timer does.
const settle = () => act(() => new Promise(resolve => setTimeout(resolve, 0)));
test.each(["groom", "working_student"])("R002 shows nothing to a %s on the horse profile without week access", async role => {
  serve({ weekRead: () => rejected(404) });
  const { container } = mount({ ...session, role });
  await settle();
  expect(api.get.mock.calls).toEqual([["/horses/h1/training-week", { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } }]]);
  expect(container).toBeEmptyDOMElement();
  expect(api.post).not.toHaveBeenCalled();
});
test.each([403, 404])("programs switched off or staff-week refused (%i) shows no card and names no reason", async status => {
  serve({ weekRead: () => rejected(status) });
  const { container } = mount();
  await settle();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(container).toBeEmptyDOMElement();
});
test("a refusal that answers Try again is said aloud, not silent", async () => {
  const results = [() => rejected(503), () => rejected(403)];
  serve({ weekRead: () => results.shift()() }); mount();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeVisible());
  click("Try again");
  expect(screen.queryByRole("status")).toHaveTextContent(/loading/i);
  await waitFor(() => expect(screen.queryByText("This view is unavailable.")).toBeVisible());
  expect(screen.queryByText(/private detail|no sessions/i)).toBeNull();
});
test("a failed week read offers Try again and an ended sign-in clears the prior week", async () => {
  const results = [() => rejected(503), () => ok(week), () => rejected(401)];
  serve({ weekRead: () => results.shift()() }); mount();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Try again" })).toBeVisible());
  expect(screen.queryByText(/no sessions/i)).toBeNull(); click("Try again");
  expect(await screen.findByText(/planned ride/i)).toBeVisible();
  click("Next week");
  await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })).toBeVisible());
  expect(screen.queryByText(/planned ride|no sessions|private detail/i)).toBeNull();
});
test("an actor can review a covered week session but only their authorized matching work record offers edits", async () => {
  serve({ queueRead: () => ok({ ...queue({ ...open, id: "other" }), outside_enrollment: [{ ...open, horse_id: "h2" }] }) });
  mount(); fireEvent.click(await screen.findByRole("button", { name: /View work record/ }));
  await waitFor(() => expect(screen.queryByText(/No work record available/)).toBeVisible());
  expect(screen.queryByRole("button", { name: "Record exception" })).toBeNull();
});
test("R008 an exception records reason and any actual work once and focuses the outcome", async () => {
  let finish;
  api.post.mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  serve(); mount(); await openRecord();
  click("Record exception");
  choose("Exception type", "weather"); choose("Exception reason", "Rain");
  click("Add actual segment"); choose("Activity 1", "hand_walk"); choose("Measured minutes 1 (optional)", "12");
  click("Save exception");
  expect(btn("Save exception")).toBeDisabled(); click("Save exception");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/training-work/w1/exception",
    { request_id: expect.any(String), version: 1, kind: "weather", reason: "Rain", makeup: "per_policy",
      actual_segments: [{ category: "hand_walk", measured_minutes: 12 }] }, scope.requestConfig);
  await act(async () => finish({ data: exception }));
  expect(await screen.findByText("Exception recorded.")).toHaveFocus();
});
test("R008 shows the returned accepted policy version, makeup and actual work beside planned work", async () => {
  serve({ row: exception }); mount(); await openRecord();
  expect(screen.queryByText("Make up within one week.")).toBeVisible();
  expect(screen.queryByText(/accepted terms version 3/i)).toBeVisible();
  expect(screen.queryByText(/hand walk · 12 min/i)).toBeVisible();
  expect(screen.getByText(/Per accepted policy/)).toBeVisible();
  expect(screen.queryByRole("button", { name: /charge|change commitment|carryover|reschedule/i })).toBeNull();
});
test("R009 links only permitted plan goals to this completed session and keeps earlier links", async () => {
  const linked = { ...done, goal_links: [{ goal_id: "linked", goal: "Steady rhythm" }] };
  serve({ row: linked }); api.post.mockResolvedValue({ data: { ...linked, version: 3, goal_links: [
    ...linked.goal_links, { goal_id: "new", goal: "Lengthen stride" }] } });
  mount(); await openRecord(); click("Edit linked goals");
  const newGoal = await screen.findByRole("checkbox", { name: "Lengthen stride" });
  expect(screen.getByRole("checkbox", { name: "Steady rhythm" })).toBeChecked();
  expect(screen.queryByText("Other trainer goal")).toBeNull(); expect(screen.queryByText("Other horse goal")).toBeNull();
  fireEvent.click(newGoal); click("Save goal links");
  expect(api.post).toHaveBeenCalledWith("/training-work/w1/goals",
    { request_id: expect.any(String), version: 2, goal_ids: ["linked", "new"] }, scope.requestConfig);
  expect(await screen.findByText("Goal links saved.")).toHaveFocus();
  expect(screen.queryByText(/practice completed|self-reported/i)).toBeNull();
});
test("R010 corrections retain the recorded old and new value, author, time and reason without publishing", async () => {
  serve({ row: done });
  api.post.mockResolvedValue({ data: { ...done, version: 3, completion: { ...done.completion, notes: "Lengthened." }, corrections: [{
    field: "notes", record: "completion", old: "Worked calmly.", new: "Lengthened.", at: "2026-11-23T18:00:00Z",
    by_user_id: "trainer1", reason: "Checked the log." }] } });
  mount(); await openRecord(); click("Correct record"); choose("Field to correct", "notes");
  choose("Corrected notes", "Lengthened."); choose("Reason for correction", "Checked the log."); click("Save correction");
  expect(api.post).toHaveBeenCalledWith("/training-work/w1/correction", { version: 2, request_id: expect.any(String),
    field: "notes", value: "Lengthened.", reason: "Checked the log." }, scope.requestConfig);
  expect(await screen.findByText("Correction saved.")).toHaveFocus();
  const history = within(screen.getByRole("region", { name: "Correction History" }));
  for (const line of ["Worked calmly.", "Lengthened.", "trainer1", "Checked the log."]) {
    expect(history.queryByText(line, { exact: false })).toBeVisible();
  }
  expect(history.getByText(/12:00/)).toHaveAttribute("datetime", "2026-11-23T18:00:00Z");
  expect(api.post).toHaveBeenCalledTimes(1);
});
test.each([401, 403, 404])("a rejected write (%i) clears prior work and reports only the neutral outcome", async status => {
  serve({ row: done }); api.post.mockImplementation(() => rejected(status));
  mount(); await openRecord(); click("Correct record"); choose("Field to correct", "notes");
  choose("Corrected notes", "Different."); choose("Reason for correction", "Reviewed."); click("Save correction");
  if (status === 401) await waitFor(() => expect(screen.queryByRole("link", { name: "Sign in again" })).toBeVisible());
  else await waitFor(() => expect(screen.queryByText("This view is unavailable.")).toBeVisible());
  expect(screen.queryByText(/Worked calmly|planned ride|private detail/i)).toBeNull();
});

test("a queue read failure can be retried for the original day and refuses neutrally when the work is no longer available", async () => {
  const answers = [() => rejected(503), () => rejected(404)];
  serve({ queueRead: () => answers.shift()() }); mount();
  fireEvent.click(await screen.findByRole("button", { name: /View work record/ }));
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await waitFor(() => expect(screen.queryByText("This view is unavailable.")).toBeVisible());
  expect(api.get).toHaveBeenCalledWith("/training-work/queue", { ...scope.requestConfig, params: { date: monday } });
  expect(screen.queryByText(/private detail|no work record available/i)).toBeNull();
});
test("R009 a plan read failure never clears previous links or calls a write", async () => {
  const linked = { ...done, goal_links: [{ goal_id: "linked", goal: "Steady rhythm" }] };
  let tries = 0;
  serve({ row: linked, planRead: () => ++tries === 1 ? rejected(503) : ok({ records: [] }) });
  mount(); await openRecord(); click("Edit linked goals");
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  expect(await screen.findByText(/No current plan goals/)).toBeVisible();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getAllByText("Steady rhythm")[0]).toBeVisible();
});
test("R010 a stale correction reloads the original record for a fresh review", async () => {
  const revised = { ...done, version: 3, completion: { ...done.completion, notes: "Revised elsewhere." } };
  let tries = 0;
  serve({ queueRead: () => ok(queue(++tries === 1 ? done : revised)) }); api.post.mockImplementation(() => rejected(409));
  mount(); await openRecord(); click("Correct record"); choose("Field to correct", "notes");
  choose("Corrected notes", "Edit."); choose("Reason for correction", "Reviewed."); click("Save correction");
  await waitFor(() => expect(screen.queryByText("Revised elsewhere.")).toBeVisible());
  expect(screen.queryByText("Worked calmly.")).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});
test("R008 retrying an unconfirmed exception reuses its request id and version", async () => {
  serve(); api.post.mockRejectedValueOnce(new Error("network")).mockResolvedValueOnce({ data: exception });
  mount(); await openRecord(); click("Record exception");
  choose("Exception type", "weather"); choose("Exception reason", "Rain"); click("Save exception");
  expect(await screen.findByText(/could not confirm/i)).toHaveFocus();
  click("Save exception");
  expect(await screen.findByText("Exception recorded.")).toHaveFocus();
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});

test("selecting another horse drops an outstanding week and never restores its private details", async () => {
  let finish;
  api.get.mockImplementation(path => {
    if (path === "/horses/h2/training-week") return rejected(403);
    return new Promise(resolve => { finish = resolve; });
  });
  const page = mount();
  await waitFor(() => expect(finish).toBeDefined());
  page.rerender(<TrainingWeekPanel horseId="h2" user={session} scope={scope} />);
  await settle();
  expect(api.get).toHaveBeenCalledWith("/horses/h2/training-week", { ...scope.requestConfig, params: { rides: "shown", days_off: "shown" } });
  await act(async () => finish({ data: week }));
  expect(screen.queryByText(/planned ride/i)).toBeNull();
  expect(page.container).toBeEmptyDOMElement();
});
test("R010 pending notes have no previous value to correct and exception fields stay separate", async () => {
  serve({ row: { ...done, completion: { ...done.completion, notes: null, notes_pending: true } } });
  mount(); await openRecord(); click("Correct record");
  expect(screen.queryByRole("option", { name: "Notes" })).toBeNull();
  expect(screen.queryByRole("option", { name: "Actual segments" })).toBeVisible();
  expect(screen.queryByRole("option", { name: "Exception reason" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Record exception" })).toBeNull();
});
test("R009 management may link another trainer's same-horse goal", async () => {
  serve({ row: done }); mount({ id: "manager", role: "barn_manager" }); await openRecord();
  click("Edit linked goals");
  await screen.findByRole("checkbox", { name: "Steady rhythm" });
  expect(screen.queryByRole("checkbox", { name: "Other trainer goal" })).toBeVisible();
  expect(screen.queryByRole("checkbox", { name: "Other horse goal" })).toBeNull();
});
test("R008 optional unmeasured segments retain their category and omit invented minutes", async () => {
  serve();
  api.post.mockResolvedValue({ data: { ...exception, exception: { ...exception.exception, actual_segments: [
    { category: "lunge", measured_minutes: null }, { category: "other", measured_minutes: null },
  ] } } });
  mount(); await openRecord(); click("Record exception");
  choose("Exception type", "weather"); choose("Exception reason", "Rain");
  click("Add actual segment"); choose("Activity 1", "lunge"); click("Add actual segment"); choose("Activity 2", "other");
  click("Save exception");
  await screen.findByText("Exception recorded.");
  expect(api.post.mock.calls[0][1].actual_segments).toEqual([
    { category: "lunge", measured_minutes: null }, { category: "other", measured_minutes: null }
  ]);
});
