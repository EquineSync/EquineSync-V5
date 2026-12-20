import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import AppShell from "./AppShell";
import { api, activeBarn } from "../lib/api";

let mockActor;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockActor, loading: false }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() },
  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("./Logo", () => ({ Logo: () => <span>EquineSync</span> }));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));
// Expandable sidebar sections (1 Nov 2026): open every section header, as a person would to reach an item.
const openMenu = () => document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]').forEach(button => fireEvent.click(button));
const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const shell = () => <MemoryRouter initialEntries={["/dashboard/manager"]}><AppShell /><Location /></MemoryRouter>;
// R004-2: the search reads that answer an object, each with its real empty shape (a list there is malformed, and a
// malformed answer never establishes that there are no matches).
const EMPTY_OBJECTS = {
  "/tasks/today": { groups: {} },
  "/my-lessons": { riders: [], lessons: [], allowances: [] },
  "/feature-modules/health-documents": { records: [] },
  "/feature-modules/forms-signatures": { records: [] },
  "/document-signatures/requests": { requests: [] },
  "/owner-portal/documents": { documents: [] },
};
beforeEach(() => {
  jest.clearAllMocks();
  activeBarn.clear();
  api.get.mockImplementation((path) => Promise.resolve({ data: path in EMPTY_OBJECTS ? EMPTY_OBJECTS[path] : [] }));
});

test.each(["admin", "barn_owner", "barn_manager", "trainer"])("existing %s writer can use ordinary menu and matching feature search", async role => {
  mockActor = { id: "writer", role, barn_id: "barn-a", minor_status: "adult" };
  render(shell());
  openMenu();
  const link = screen.getByRole("link", { name: "Training Sessions" });
  expect(link).toHaveAttribute("href", "/training");
  fireEvent.click(link);
  expect(screen.getByTestId("location")).toHaveTextContent("/training");
  expect(link).toHaveAttribute("aria-current", "page");
  expect(screen.getAllByRole("link").filter(item => item.getAttribute("aria-current") === "page")).toHaveLength(1);
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Training" } });
  const result = await screen.findByRole("button", { name: /Training Sessions/ });
  fireEvent.click(result);
  expect(screen.getByTestId("location")).toHaveTextContent("/training");
});

test.each(["horse_owner", "parent", "rider", "groom", "working_student", "veterinarian", "farrier", "service_provider", "unknown"])("%s gains no training writer destination", async role => {
  mockActor = { id: "nonwriter", role, barn_id: "barn-a", minor_status: "adult" };
  render(shell());
  expect(screen.queryByRole("link", { name: "Training Sessions", hidden: true })).not.toBeInTheDocument();
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Training Sessions" } });
  await screen.findByTestId("global-search-empty");
  expect(screen.queryByRole("button", { name: /Training Sessions/ })).not.toBeInTheDocument();
});

test("platform-only administration does not become a facility training role", async () => {
  mockActor = { id: "platform", role: "admin", platform_role: "super_admin" };
  render(shell());
  expect(screen.queryByRole("link", { name: "Training Sessions", hidden: true })).not.toBeInTheDocument();
});

test("ordinary role change removes prior writer menu and page search", async () => {
  mockActor = { id: "person", role: "barn_manager", barn_id: "barn-a" };
  const view = render(shell());
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Training Sessions" } });
  expect(await screen.findByRole("button", { name: /Training Sessions/ })).toBeInTheDocument();
  mockActor = { id: "person", role: "rider", barn_id: "barn-a" };
  view.rerender(shell());
  await waitFor(() => expect(screen.queryByRole("button", { name: /Training Sessions/ })).not.toBeInTheDocument());
  expect(screen.queryByRole("link", { name: "Training Sessions", hidden: true })).not.toBeInTheDocument();
});
