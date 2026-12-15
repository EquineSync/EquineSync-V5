import React from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import RiderProfiles from "./RiderProfiles";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
const definition = { name: "Arena routine", discipline: "Flatwork", levels: [
  { id: "one", name: "Introduction", steps: [{ id: "s1", name: "Check tack", category: "tack_management" },
    { id: "s2", name: "Check grooming tools", category: "grooming" }, { id: "s3", name: "Check water", category: "care" }] },
  { id: "two", name: "Turns", steps: [{ id: "s4", name: "Practice turns", category: "riding" }] }] };
const trainer = { id: "trainer", role: "trainer", barn_id: "b" };
const parent = { id: "guardian", role: "parent", barn_id: "b" };
const when = "2026-11-10T12:34:56+00:00";
const enrollment = { id: "e1", version: 1, program_id: "p1", revision: 1, trainer_name: "Robin", level_id: "one",
  definition, marks: [], events: [{ kind: "enrolled", at: when, trainer_name: "Robin", level_id: "one" }] };
let user, data, programs;
const base = "/riders/r1/program";
const profile = id => ({ rider: { id, full_name: "Rider " + id, age_band: "adult" }, relationship: "guardian",
  trainer: { name: "Robin" }, lessons: { upcoming: 0, recent: 0, recent_days: 90 }, horses: [], barn_timezone: "UTC", horses_note: "Recorded lessons",
  ...(data && id === "r1" ? { rider_program: data } : {}) });
function routes(path = "/rider-profiles/r1") {
  return <MemoryRouter initialEntries={[path]}><Link to="/rider-profiles/r2">Switch rider</Link><Routes>
    <Route path="/rider-profiles" element={<RiderProfiles />} /><Route path="/rider-profiles/:riderId" element={<RiderProfiles />} />
  </Routes></MemoryRouter>;
}
const click = name => fireEvent.click(screen.getByRole("button", { name }));
const change = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
beforeEach(() => {
  jest.resetAllMocks();
  user = parent;
  useAuth.mockImplementation(() => ({ user }));
  data = { can_manage: false, current: enrollment };
  programs = [{ program_id: "p1", revision: 1, definition }];
  api.get.mockImplementation(async path => {
    if (path === "/practice/available") return { data: { available: true, rider_programs: true } };
    if (path === "/rider-programs") return { data: { programs, starters: [] } };
    if (path === "/riders") return { data: [{ id: "r1", full_name: "Rider r1" }] };
    if (path.endsWith("/profile")) return { data: profile(path.split("/")[2]) };
    if (path === base) return { data };
    throw { response: { status: 404 } };
  });
});

test("trainer creates a custom horsemanship program and reopens its revision to edit", async () => {
  user = trainer;
  programs = [];
  api.post.mockImplementation(async (_, body) => {
    programs = [{ program_id: "mine", revision: body.expected_version + 1, definition: body.definition }];
    return { data: { program_id: "mine", revision: body.expected_version + 1 } };
  });
  render(routes("/rider-profiles"));
  fireEvent.click(await screen.findByRole("link", { name: "Manage rider programs" }));
  await screen.findByLabelText("Program name");
  change("Program name", "Morning work"); change("Discipline", "Flatwork"); change("Level 1 name", "First");
  ["Water", "Brush", "Tack"].forEach((name, i) => change(`Step ${i + 1} name`, name));
  click("Add level"); change("Level 2 name", "Second");
  fireEvent.change(within(screen.getByRole("group", { name: "Level 2" })).getByLabelText("Step 1 name"), { target: { value: "Ride" } });
  expect(screen.getByText("Unsaved changes")).toBeVisible();
  click("Save program revision");
  await screen.findByRole("option", { name: "Morning work · revision 1" });
  const first = api.post.mock.calls[0][1];
  expect(first.definition.levels[0].steps.map(s => s.category)).toEqual(["care", "grooming", "tack_management"]);
  change("Program to edit", "mine"); change("Program name", "Later wording"); click("Move level 2 earlier"); click("Save program revision");
  await screen.findByRole("option", { name: "Later wording · revision 2" });
  expect(api.post.mock.calls[1]).toEqual(["/rider-programs/mine/revisions",
    expect.objectContaining({ expected_version: 1, definition: { ...first.definition, name: "Later wording", levels: [...first.definition.levels].reverse() } }),
    expect.objectContaining({ _expectedUser: "trainer", _expectedBarn: "b" })]);
});

test("trainer enrolls, retries a lost mark unchanged and explicitly advances on the assigned revision", async () => {
  user = trainer; data = { can_manage: true, current: null };
  let replies = 0;
  api.post.mockImplementation(async (path, body) => {
    if (path.endsWith("/enroll")) data = { can_manage: true, current: enrollment };
    if (path.endsWith("/mark")) {
      data = { can_manage: true, current: { ...enrollment, version: 2, marks: [{ step_id: body.step_id, trainer_name: "Robin", at: when }] } };
      if (!replies++) throw Error("lost reply");
    }
    if (path.endsWith("/advance")) data = { ...data, current: { ...data.current, version: 3, level_id: "two" } };
    return { data: { enrollment_id: "e1", version: data.current.version } };
  });
  render(routes());
  expect(await screen.findByText("No program is currently assigned.")).toBeVisible();
  await screen.findByLabelText("Program revision");
  change("Program revision", "p1"); change("Starting level", "one"); click("Confirm enrollment");
  await screen.findByRole("heading", { name: "Progress in Arena routine" });
  expect(api.post.mock.calls[0][1]).toMatchObject({ expected_version: 0, enrollment_id: null, program_id: "p1", revision: 1, level_id: "one" });
  click("Mark Check tack complete");
  fireEvent.click(await screen.findByRole("button", { name: "Retry original save" }));
  await screen.findByText(/Completed/, { selector: "li" });
  expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[2]);
  expect(api.post.mock.calls[1][1]).toMatchObject({ enrollment_id: "e1", expected_version: 1, step_id: "s1" });
  expect(screen.getByText("Current level · Introduction")).toBeVisible();
  click("Advance to Turns");
  expect(await screen.findByText("Current level · Turns")).toBeVisible();
  expect(api.post.mock.calls[3][1]).toMatchObject({ enrollment_id: "e1", expected_version: 2, level_id: "two" });
});

test.each(["parent", "rider", "barn_manager"])("authorized %s reads the pinned wording and dated marks with no edit controls", async role => {
  user = { ...parent, role };
  data.current = { ...enrollment, marks: [{ step_id: "s1", trainer_name: "Earlier Trainer", at: when }] };
  render(routes());
  expect(await screen.findByRole("heading", { name: "Progress in Arena routine" })).toBeVisible();
  expect(screen.getByText("Current level · Introduction")).toBeVisible();
  expect(screen.getByText(/Earlier Trainer/)).toHaveTextContent("2026-11-10");
  expect(screen.queryByRole("button", { name: /mark|enroll|advance|save/i })).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path === "/rider-programs")).toBe(false);
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  click("Refresh program");
  expect(await screen.findByText("Rider program is unavailable.")).toBeVisible();
  expect(screen.queryByText(/Earlier Trainer|Arena routine/)).toBeNull();
});

test("feature-off profile and directory keep existing surfaces and issue no program reads", async () => {
  user = trainer; data = null;
  const view = render(routes());
  await screen.findByRole("heading", { name: "Rider r1" });
  expect(screen.queryByRole("heading", { name: "Rider program" })).toBeNull();
  view.unmount();
  api.get.mockImplementationOnce(async () => ({ data: { available: true } }));
  render(routes("/rider-profiles"));
  await screen.findByRole("link", { name: "Rider r1" });
  expect(screen.queryByLabelText("Program name")).toBeNull();
  expect(api.get.mock.calls.some(([path]) => path.includes("program"))).toBe(false);
});

test.each(["rider", "account", "barn", "role"])("late progress after a %s switch cannot repopulate the profile", async kind => {
  const view = render(routes());
  await screen.findByText("Current level · Introduction");
  let resolve;
  api.get.mockImplementationOnce(() => new Promise(done => { resolve = done; }));
  click("Refresh program");
  const old = data; data = null;
  if (kind === "rider") fireEvent.click(screen.getByRole("link", { name: "Switch rider" }));
  else {
    user = { ...parent, ...(kind === "account" ? { id: "other" } : kind === "barn" ? { barn_id: "other" } : { role: "rider" }) };
    view.rerender(routes());
  }
  await screen.findByRole("heading", { name: kind === "rider" ? "Rider r2" : "Rider r1" });
  await act(async () => resolve({ data: old }));
  expect(screen.queryByText(/Arena routine|Introduction/)).toBeNull();
});

test("stale progress requires refresh before the trainer can submit another mark", async () => {
  user = trainer; data = { can_manage: true, current: enrollment };
  api.post.mockRejectedValue({ response: { status: 409 } });
  render(routes());
  fireEvent.click(await screen.findByRole("button", { name: "Mark Check tack complete" }));
  const reset = await screen.findByRole("button", { name: "Discard pending changes and refresh" });
  expect(screen.getByRole("button", { name: "Advance to Turns" })).toBeDisabled();
  data = { can_manage: false, current: null };
  fireEvent.click(reset);
  expect(await screen.findByText("No program is currently assigned.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /mark|enroll|advance/i })).toBeNull();
  expect(api.post).toHaveBeenCalledTimes(1);
});
