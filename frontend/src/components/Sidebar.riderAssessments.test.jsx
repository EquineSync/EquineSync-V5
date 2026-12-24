// FF-16-R008: the Rider assessments menu entry sits beside Training Sessions for the barn's
// trainers and management, and only where the server's rubric answers (switch on).
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Sidebar, { RIDER_ASSESSMENTS_ITEM, withRiderAssessments } from "./Sidebar";
import { resetRiderAssessmentsAvailable, riderAssessmentsAvailable } from "../lib/riderAssessmentsCapability";
import { api } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
jest.mock("./ProfileMenu", () => () => <button>Profile</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));

const RUBRIC = { rubric_version: "rider-rubric-2026-10-31-v2", disciplines: [] };
function serve(rubric) {
  api.get.mockImplementation((url) => {
    if (url === "/rider-rubric") return rubric === "network" ? Promise.reject(new Error("offline"))
      : rubric ? Promise.resolve({ data: rubric }) : Promise.reject({ response: { status: 404 } });
    return Promise.resolve({ data: [] });
  });
}
const draw = () => render(<MemoryRouter initialEntries={["/somewhere-unlisted"]}><Sidebar /></MemoryRouter>);
const openMenu = () => document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]')
  .forEach((button) => fireEvent.click(button));
const asked = () => api.get.mock.calls.filter(([url]) => url === "/rider-rubric").length;

beforeEach(() => { jest.clearAllMocks(); resetRiderAssessmentsAvailable(); window.localStorage.clear(); });

test.each(["admin", "barn_owner", "barn_manager", "trainer"])("%s sees Rider assessments right after Training Sessions", async (role) => {
  mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
  serve(RUBRIC);
  draw();
  openMenu();
  const entry = await screen.findByRole("link", { name: "Rider Assessments" });
  expect(entry).toHaveAttribute("href", "/rider-assessments");
  const links = screen.getAllByRole("link").map((link) => link.getAttribute("href"));
  expect(links.filter((href) => href === "/rider-assessments")).toHaveLength(1);
  expect(links[links.indexOf("/training") + 1]).toBe("/rider-assessments");
});

const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

test.each([404, 403])("a %s means no entry, and a remount (the phone drawer) does not ask again", async (status) => {
  mockActor = { id: "synthetic-trainer", role: "trainer", barn_id: "barn" };
  api.get.mockImplementation((url) => (url === "/rider-rubric" ? Promise.reject({ response: { status } }) : Promise.resolve({ data: [] })));
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  draw();
  openMenu();
  await settle();
  await screen.findByRole("link", { name: "Training Sessions" });
  expect(screen.queryByRole("link", { name: "Rider Assessments" })).not.toBeInTheDocument();
  expect(asked()).toBe(1);
});

test.each([503, 429])("a %s is asked again on the next mount", async (status) => {
  mockActor = { id: "synthetic-trainer", role: "trainer", barn_id: "barn" };
  api.get.mockImplementation((url) => (url === "/rider-rubric" ? Promise.reject({ response: { status } }) : Promise.resolve({ data: [] })));
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  serve(RUBRIC);
  draw();
  openMenu();
  expect(await screen.findByRole("link", { name: "Rider Assessments" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test("another person signed in on the same page gets their own answer", async () => {
  mockActor = { id: "synthetic-trainer", role: "trainer", barn_id: "barn" };
  serve(null);
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  await settle();
  first.unmount();
  mockActor = { id: "synthetic-trainer-2", role: "trainer", barn_id: "barn" };  // only the person differs
  serve(RUBRIC);
  draw();
  openMenu();
  expect(await screen.findByRole("link", { name: "Rider Assessments" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test("an earlier person's late failure never drops the next person's answer", async () => {
  let failFirst;
  api.get.mockImplementationOnce(() => new Promise((resolve, reject) => { failFirst = () => reject({ response: { status: 503 } }); }));
  const first = riderAssessmentsAvailable("a:barn:trainer");
  await settle();
  serve(RUBRIC);
  expect(await riderAssessmentsAvailable("b:barn:trainer")).toBe(true);
  failFirst();
  expect(await first).toBe(false);
  expect(await riderAssessmentsAvailable("b:barn:trainer")).toBe(true);
  expect(asked()).toBe(2);  // B's answer is still the cached one
});

test("an answer without a rubric is not a switch that is on", async () => {
  mockActor = { id: "synthetic-trainer", role: "trainer", barn_id: "barn" };
  serve({});
  draw();
  openMenu();
  await waitFor(() => expect(asked()).toBe(1));
  expect(screen.queryByRole("link", { name: "Rider Assessments" })).not.toBeInTheDocument();
});

test.each(["groom", "working_student", "horse_owner", "parent", "rider", "veterinarian"])("%s never sees it and never asks", async (role) => {
  mockActor = { id: `synthetic-${role}`, role, barn_id: "barn" };
  serve(RUBRIC);
  draw();
  openMenu();
  await settle();
  expect(asked()).toBe(0);
  expect(screen.queryByRole("link", { name: "Rider Assessments", hidden: true })).not.toBeInTheDocument();
});

test("a platform admin outside a barn's menu never asks", async () => {
  mockActor = { id: "synthetic-platform", role: "admin", platform_role: "super_admin" };
  serve(RUBRIC);
  draw();
  await settle();
  expect(asked()).toBe(0);
  expect(screen.queryByRole("link", { name: "Rider Assessments", hidden: true })).not.toBeInTheDocument();
});

test("a network failure is asked again on the next mount, not remembered", async () => {
  mockActor = { id: "synthetic-trainer", role: "trainer", barn_id: "barn" };
  serve("network");
  const first = draw();
  await waitFor(() => expect(asked()).toBe(1));
  first.unmount();
  serve(RUBRIC);
  draw();
  openMenu();
  expect(await screen.findByRole("link", { name: "Rider Assessments" })).toBeInTheDocument();
  expect(asked()).toBe(2);
});

test("the entry goes into the first section with Training Sessions, once", () => {
  const sections = [
    { label: "Daily", items: [{ to: "/today", label: "Today" }] },
    { label: "Trainer", items: [{ to: "/lessons", label: "Lessons" }, { to: "/training", label: "Training Sessions" }, { to: "/riders", label: "Riders" }] },
    { label: "Program", items: [{ to: "/training", label: "Training Sessions" }] },
  ];
  const shown = withRiderAssessments(sections, true);
  expect(shown[1].items.map((item) => item.to)).toEqual(["/lessons", "/training", "/rider-assessments", "/riders"]);
  expect(shown[2]).toBe(sections[2]);
  expect(withRiderAssessments(shown, true)).toBe(shown);  // already there
  expect(withRiderAssessments(sections, false)).toBe(sections);
  expect(withRiderAssessments([sections[0]], true)).toEqual([sections[0]]);  // no Training Sessions, no entry
  expect(RIDER_ASSESSMENTS_ITEM).toEqual({ to: "/rider-assessments", label: "Rider Assessments", icon: "clipboard" });
});
