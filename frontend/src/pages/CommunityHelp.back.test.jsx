// FF-23-R009: "Back returns to recorded origin preserving authorized filters." The real Community Help page under the
// app's own origin tracker (FF-01-R002, #829): Back goes to the page it was opened from, filters and all; switching
// between its own views keeps that origin; opened directly it is its feature home and offers no Back; and a view the
// person can't use falls back to their own board instead of failing or showing another view's records.
jest.mock("../hooks/useCareRead", () => ({ __esModule: true, default: () => require("../lib/api").api.get }));
jest.mock("../hooks/useCareEditor", () => ({ __esModule: true, default: () => ({
  disabled: false, locked: false, pending: null, busy: false, recovery: { status: "inactive" }, requestConfig: {},
  capture: () => () => true, guardLeave: (action) => action(), execute: jest.fn() }) }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "owner-1", role: "horse_owner", barn_id: "barn-1" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { NavigationOriginTracker, resetNavigationOrigins } from "../lib/navigationOrigin";
import CommunityHelp from "./CommunityHelp";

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

test("a view the person can't use falls back to their own board, showing nothing from another view", async () => {
  render(<App initial={["/community-help?view=review"]} />);
  expect(await screen.findByTestId("community-help-board")).toHaveTextContent("Morning feed · Valencia");
  expect(screen.getByTestId("community-help-tab-available")).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByTestId("community-help-review-queue")).toBeNull();
});
