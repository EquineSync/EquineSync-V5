// FF-23-R009, "Visible entry and safe return". The real Community Help page under the app's own origin tracker
// (FF-01-R002, #829): Back goes to the page it was opened from, filters and all; switching between its own views keeps
// that origin; opened directly it is its feature home and offers no Back; clicking its title on another
// view opens the feature home; an unknown ?view= value shows the member's own board. A role outside the page's group fails its guard, and the
// Forbidden page sends them to their own home.
jest.mock("../hooks/useCareRead", () => ({ __esModule: true, default: () => require("../lib/api").api.get }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
  capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn() }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
let mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-1" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import CommunityHelp from "./CommunityHelp";
import Forbidden from "./Forbidden";
import { ROLE_GROUPS, canAccessRole } from "../lib/permissions";
import { resolvePostLoginPath } from "../lib/roleLanding";

const settings = {
  facility: { enabled: true }, trainer_programs: [], my_trainer_program: null,
  membership: { eligible: true, opted_in: true }, scope: { mode: "facility", covered_by: "facility", horse_ids: null, trainer_user_ids: [] },
  policy: { routine_task_categories: ["feed"], routine_custom_types: [], excluded_task_categories: [] }, can_manage_facility: false,
};
const board = {
  scope: { ...settings.scope, opted_in: true }, horses: { "horse-1": "Valencia" }, alertable_horses: [],
  tasks: [{ id: "t-1", title: "Morning feed · Valencia", category: "feed", linked_horse_ids: ["horse-1"],
            scheduled_at: "2026-11-09T12:00:00Z", status: "scheduled", community_review_state: null }],
  my_reports: [{ id: "r-1", task_title: "Evening hay", status: "approved" }], my_alerts: [],
};

function Where() { const l = useLocation(); return <output data-testid="where">{l.pathname}{l.search}</output>; }

function App({ initial }) {
  return (
    <MemoryRouter initialEntries={initial}>
      <NavigationOriginTracker identity="owner-1:horse_owner:barn-1" />
      <Routes>
        <Route path="/my-work" element={<Link to="/community-help">Community help</Link>} />
        <Route path="/community-help" element={<CommunityHelp />} />
      </Routes>
      <Where />
    </MemoryRouter>
  );
}

beforeEach(() => {
  mockUser = { id: "owner-1", role: "horse_owner", barn_id: "barn-1" };
  resetNavigationOrigins();
  api.get.mockImplementation((url) => Promise.resolve({ data:
    url === "/community-help/settings" ? settings
    : url === "/community-help/board" ? board
    : url === "/community-help/capabilities" ? { v2: true, unavailable: {} }
    : [] }));
});

test("opened from a filtered page, Back returns there with its filter, across the page's own view tabs", async () => {
  render(<App initial={["/my-work?show=overdue"]} />);
  fireEvent.click(screen.getByText("Community help"));
  expect(await screen.findByTestId("community-help-board")).toHaveTextContent("Morning feed · Valencia");
  const back = () => screen.getByTestId("app-back");
  expect(back()).toHaveAttribute("href", "/my-work?show=overdue");
  expect(back()).toHaveAttribute("data-origin", "page");

  fireEvent.click(screen.getByTestId("community-help-tab-helped"));  // a view of this page, not a new place
  expect(await screen.findByTestId("community-help-view-helped")).toHaveTextContent("Evening hay");
  expect(screen.getByTestId("where")).toHaveTextContent("/community-help?view=helped");
  expect(back()).toHaveAttribute("href", "/my-work?show=overdue");

  fireEvent.click(back());
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/my-work\?show=overdue$/);
});

test("opened directly, the page is its own feature home and offers no Back", async () => {
  render(<App initial={["/community-help?view=mine"]} />);
  expect(await screen.findByTestId("community-help-view-mine")).toBeInTheDocument();
  expect(screen.queryByTestId("app-back")).toBeNull();
});

test("an unknown view value shows the member's own board, not another view", async () => {
  render(<App initial={["/community-help?view=review"]} />);  // no such view for anyone; the board is the default
  expect(await screen.findByTestId("community-help-board")).toHaveTextContent("Morning feed · Valencia");
  expect(screen.getByTestId("community-help-tab-available")).toHaveAttribute("aria-selected", "true");
  for (const v of ["mine", "helped"]) expect(screen.queryByTestId(`community-help-view-${v}`)).toBeNull();
});

test("on another view, clicking the page title opens the feature home without the view", async () => {
  render(<App initial={["/my-work"]} />);
  fireEvent.click(screen.getByText("Community help"));
  fireEvent.click(await screen.findByTestId("community-help-tab-mine"));
  expect(await screen.findByTestId("community-help-view-mine")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("feature-home-title"));
  expect(screen.getByTestId("where")).toHaveTextContent(/^\/community-help$/);
  expect(await screen.findByTestId("community-help-board")).toBeInTheDocument();
});

test("a role outside Community Help's group fails its guard, and the Forbidden page sends them to their own home", () => {
  // App.js routes /community-help through permit(<CommunityHelp />, ROLE_GROUPS.communityHelp), whose RoleProtected
  // returns <Forbidden /> when canAccessRole fails, before the page mounts. RoleProtected isn't exported, so this pins
  // the group and the Forbidden page, not the route's choice of group.
  expect(canAccessRole({ role: "groom" }, ROLE_GROUPS.communityHelp)).toBe(false);
  expect(canAccessRole({ role: "horse_owner" }, ROLE_GROUPS.communityHelp)).toBe(true);
  mockUser = { id: "groom-1", role: "groom", barn_id: "barn-1" };
  render(<MemoryRouter initialEntries={["/community-help"]}><Forbidden /></MemoryRouter>);
  expect(screen.getByTestId("forbidden-page")).toHaveTextContent("This page is not available for your role.");
  expect(screen.getByTestId("forbidden-home")).toHaveAttribute("href", resolvePostLoginPath(mockUser));
  expect(resolvePostLoginPath(mockUser)).not.toBe("/community-help");
});
