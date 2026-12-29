import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import TrainingWeekPanel from "./TrainingWeekPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));

// FF-13-R009: a completed session links to practice items on the lists its trainer keeps (staff only).
const monday = "2026-11-23";
const days = Array.from({ length: 7 }, (_, i) => ({ date: `2026-11-${23 + i}`, sessions: [], review: null }));
const week = { horse: { id: "h1", name: "Aspen" }, week_of: monday, barn_timezone: "America/Chicago", truncated: false, limits: [],
  days: [{ ...days[0], sessions: [{ id: "w1", kind: "program_work", planned: "ride", slot: 1, state: "completed" }] }, ...days.slice(1)] };
const done = { id: "w1", version: 2, horse_id: "h1", trainer_user_id: "trainer1", date: monday, state: "completed", slot: 1,
  planned_category: "ride", corrections: [], goal_links: [{ goal_id: "plan_a", goal: "Steady rhythm" }],
  practice_links: [{ item_id: "p_old", text: "Sitting trot, no stirrups" }],
  completion: { performer_user_id: "trainer1", segments: [{ category: "ride", measured_minutes: 30 }], notes: "Calm." } };
const offered = { available: true, more: false, items: [{ id: "p1", rider_id: "r1", rider_name: "Ola", text: "Two-point, 3 x 1 minute" }] };
const session = { role: "trainer", id: "trainer1" };
const scope = { capture: () => () => true, requestConfig: { _expectedUser: "trainer1", _expectedBarn: "barn1" } };
const ok = data => Promise.resolve({ data });
const click = name => fireEvent.click(screen.getByRole("button", { name }));
function serve(row = done, options = () => ok(offered)) {
  api.get.mockImplementation(path => {
    if (path === "/horses/h1/training-week") return ok(week);
    if (path === "/training-work/queue") return ok({ date: monday, open: [], outside_enrollment: [], settled_for_this_day: [row], truncated: false });
    if (path === "/training-work/w1/practice-options") return options();
    throw Error(`Unexpected route ${path}`);
  });
}
async function openRecord() {
  render(<TrainingWeekPanel horseId="h1" user={session} scope={scope} />);
  fireEvent.click(await screen.findByRole("button", { name: /View work record/ }));
  await screen.findByRole("heading", { name: "Work Record" });
}
beforeEach(() => { api.get.mockReset(); api.post.mockReset(); });

test("R009 links practice items its trainer keeps, keeping the goal links as they are", async () => {
  serve();
  api.post.mockResolvedValue({ data: { ...done, version: 3, practice_links: [...done.practice_links,
    { item_id: "p1", text: "Two-point, 3 x 1 minute" }] } });
  await openRecord();
  const linked = within(screen.getByRole("heading", { name: "Linked Practice Items" }).parentElement);
  expect(linked.getByText("Sitting trot, no stirrups")).toBeVisible();
  click("Link Practice Items");
  const added = await screen.findByRole("checkbox", { name: "Ola: Two-point, 3 x 1 minute" });
  expect(api.get).toHaveBeenCalledWith("/training-work/w1/practice-options", scope.requestConfig);
  expect(screen.getByRole("checkbox", { name: "Sitting trot, no stirrups" })).toBeChecked();
  expect(added).not.toBeChecked();
  expect(screen.getByRole("button", { name: "Save Practice Links" })).toBeDisabled();
  fireEvent.click(added); click("Save Practice Links");
  expect(api.post).toHaveBeenCalledWith("/training-work/w1/goals", { request_id: expect.any(String), version: 2,
    goal_ids: ["plan_a"], practice_item_ids: ["p_old", "p1"] }, scope.requestConfig);
  expect(await screen.findByText("Practice links saved.")).toHaveFocus();
});

test("R009 offers no practice links while the server sends none for the session", async () => {
  const { practice_links: _hidden, ...withoutPractice } = done;
  serve(withoutPractice);
  await openRecord();
  expect(screen.getByRole("button", { name: "Edit linked goals" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Link Practice Items" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Linked Practice Items" })).toBeNull();
  expect(api.get).not.toHaveBeenCalledWith("/training-work/w1/practice-options", expect.anything());
});

test("R009 says so when practice lists are off, and an empty list says none were returned", async () => {
  serve({ ...done, practice_links: [] }, () => ok({ available: false, items: [], more: false }));
  await openRecord();
  expect(screen.getByText("No practice items linked to this session.")).toBeVisible();
  click("Link Practice Items");
  expect(await screen.findByText("Practice lists are not turned on.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Save Practice Links" })).toBeDisabled();
  expect(screen.queryByText("No current practice items were returned for this session.")).toBeNull();
});

test("R009 an empty answer with practice lists on says none were returned, and more may exist", async () => {
  serve({ ...done, practice_links: [] }, () => ok({ available: true, items: [], more: true }));
  await openRecord();
  click("Link Practice Items");
  expect(await screen.findByText("No current practice items were returned for this session.")).toBeVisible();
  expect(screen.getByText("More practice items may exist.")).toBeVisible();
  expect(screen.queryByText("Practice lists are not turned on.")).toBeNull();
});

test("R009 an answer of the wrong shape links nothing", async () => {
  serve({ ...done, practice_links: [] }, () => ok({ available: "yes", items: [] }));
  await openRecord();
  click("Link Practice Items");
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load practice items.");
  expect(screen.queryByRole("button", { name: "Save Practice Links" })).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
