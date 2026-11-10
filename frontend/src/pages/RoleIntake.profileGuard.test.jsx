import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import RoleHome from "./RoleHome";
import RoleIntake from "./RoleIntake";
import { api } from "../lib/api";
import { ROLE_PROFILE_ROLES, resolveLoginReturnPath, resolvePostLoginPath } from "../lib/roleLanding";
jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, activeBarn: { get: () => null } }));
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => (
  { status: "ready", ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true) }
) }));

// FF-01-R010 slice 4: a role home or intake named in the address is shown only to the role it serves.
const Landed = () => <div data-testid="landed">{useLocation().pathname}</div>;
const visit = (path) => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes>
      <Route path="/role-intake/:profile" element={<RoleIntake />} />
      <Route path="/role-home/:profile" element={<RoleHome />} />
      <Route path="*" element={<Landed />} />
    </Routes>
  </MemoryRouter>
);
const intakeEndpoint = { manager: "/manager-intake/profile", "barn-owner": "/barn-owner-intake/profile",
  trainer: "/trainer-intake/profile", staff: "/staff-intake/profile", owner: "/owner-intake/profile",
  guardian: "/guardian/minor-rider-profile", rider: "/rider/profile" };
const rider = { id: "u-rider", barn_id: "barn", role: "rider", role_intake_completed: true };

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async () => ({ data: { recovery_version: "new", completion: { percent: 0 } } }));
});

test("a rider on /role-home/manager is sent to their own landing", async () => {
  mockUser = rider;
  visit("/role-home/manager");
  expect((await screen.findByTestId("landed")).textContent).toBe("/dashboard/rider");
  expect(api.get).not.toHaveBeenCalledWith("/manager-intake/profile", expect.anything());
});

test("a manager on /role-home/manager sees the manager home", async () => {
  mockUser = { id: "u-mgr", barn_id: "barn", role: "barn_manager", role_intake_completed: true };
  visit("/role-home/manager");
  expect(await screen.findByTestId("manager-preferred-name")).toBeInTheDocument();
  expect(screen.queryByTestId("landed")).toBeNull();
});

// Every role the map names keeps its own page, so a wrong entry cannot lock someone out of their home.
test.each([
  ["rider", "rider", "rider-profile-preferred-name"],
  ["guardian", "parent", "guardian-minor-display-name"],
  ["owner", "horse_owner", "owner-preferred-name"],
  ["barn-owner", "barn_owner", "barn-owner-preferred-name"],
  ["trainer", "trainer", "trainer-preferred-name"],
  ["manager", "barn_manager", "manager-preferred-name"],
  ["staff", "groom", "staff-preferred-name"],
  ["staff", "working_student", "staff-preferred-name"],
])("/role-home/%s keeps a %s", async (profile, role, field) => {
  mockUser = { id: `u-${role}`, barn_id: "barn", role, role_intake_completed: true };
  visit(`/role-home/${profile}`);
  expect(await screen.findByTestId(field)).toBeInTheDocument();
  expect(screen.queryByTestId("landed")).toBeNull();
});

test("an unknown profile sends the rider to their own landing", async () => {
  mockUser = rider;
  visit("/role-home/not-a-profile");
  expect((await screen.findByTestId("landed")).textContent).toBe("/dashboard/rider");
});

// Every profile, on both routes, refuses a role it does not serve without mounting the page.
const refusals = Object.keys(ROLE_PROFILE_ROLES).flatMap((profile) => ["role-home", "role-intake"].map((route) => {
  const role = profile === "rider" ? "groom" : "rider";
  return [route, profile, role];
}));
test.each(refusals)("/%s/%s refuses a %s", async (route, profile, role) => {
  mockUser = { id: `u-${role}`, barn_id: "barn", role, role_intake_completed: true };
  visit(`/${route}/${profile}`);
  expect((await screen.findByTestId("landed")).textContent).toBe(resolvePostLoginPath(mockUser));
  expect(api.get).not.toHaveBeenCalledWith(intakeEndpoint[profile], expect.anything());
});

test("a refused role still doing intake lands on its own intake, which it may see", async () => {
  mockUser = { id: "u-rider", barn_id: "barn", role: "rider" };
  expect(resolvePostLoginPath(mockUser)).toBe("/role-intake/rider");
  visit("/role-home/barn-owner");
  expect(await screen.findByTestId("rider-profile-preferred-name")).toBeInTheDocument();
  expect(screen.queryByTestId("landed")).toBeNull();
});

// The native shell sends an unknown address to /login, where a signed-in user goes to
// resolveLoginReturnPath(user, null): their own landing, the same one this guard uses.
test("the native shell's sign-in return is the same own landing", () => {
  for (const user of [rider, { id: "u-groom", barn_id: "barn", role: "groom", role_intake_completed: true },
    { id: "u-new", barn_id: "barn", role: "trainer" }]) {
    expect(resolveLoginReturnPath(user, null)).toBe(resolvePostLoginPath(user));
  }
});
