import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "barn-a" },

  // Explicit confirmed synthetic authority for this existing role/navigation fixture.
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || user.primary_barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
function open(role) {
  useAuth.mockReturnValue({ loading: false, user: {
    id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true,
  } });
  return render(<MemoryRouter initialEntries={["/dashboard/manager"]}>
    <AppShell /><Location />
  </MemoryRouter>);
}

const realSetTimeout = window.setTimeout;

beforeEach(() => {
  jest.useFakeTimers("modern");
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("Entity search unavailable"));
});

afterEach(() => {
  try {
    cleanup();
    // Flush React act bookkeeping microtasks without running pending timers.
    jest.runAllTicks();
    // Check after unmounting Sidebar's interval; do not hide leaks by clearing timers.
    expect(jest.getTimerCount()).toBe(0);
  } finally {
    jest.useRealTimers();
    expect(window.setTimeout).toBe(realSetTimeout);
  }
});

// R004-2 (lead, 22 Nov 2026, RQ5): each role reads only the record sources whose pages it can open, and a failure
// names what that role searches. A role with none searches pages only, and nothing "could not be searched".
const STAFF_READS = ["/horses", "/tasks/today", "/feature-modules/health-documents", "/feature-modules/forms-signatures"];
const FAMILY_READS = ["/my-lessons", "/owner-portal/documents"];
const SEARCH_READS = new Set([...STAFF_READS, ...FAMILY_READS, "/owners", "/riders", "/owner/upcoming", "/document-signatures/requests"]);
const EXPECTED = {
  barn_manager: [["/horses", "/owners", "/tasks/today", "/feature-modules/health-documents", "/feature-modules/forms-signatures",
    "/document-signatures/requests"], "Could not search horses, people, work or documents. Try again."],
  trainer: [STAFF_READS, "Could not search horses, work or documents. Try again."],
  groom: [STAFF_READS, "Could not search horses, work or documents. Try again."],
  working_student: [STAFF_READS, "Could not search horses, work or documents. Try again."],
  horse_owner: [["/my-lessons", "/owner/upcoming", "/owner-portal/documents"], "Could not search work or documents. Try again."],
  parent: [FAMILY_READS, "Could not search work or documents. Try again."],
  rider: [FAMILY_READS, "Could not search work or documents. Try again."],
};
const searchRequests = () => api.get.mock.calls.filter(([path]) => SEARCH_READS.has(path));

async function searchSetupWithRejectedEntities(role) {
  const [reads, copy] = EXPECTED[role] || [[], null];
  fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Setup" } });
  await act(async () => { jest.advanceTimersByTime(179); });
  expect(searchRequests()).toEqual([]);
  expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();

  // Async act settles the real mocked rejections and Promise.allSettled state update.
  await act(async () => { jest.advanceTimersByTime(1); });
  if (copy) expect(screen.getByTestId("global-search-unavailable")).toHaveTextContent(copy);
  else expect(screen.queryByTestId("global-search-unavailable")).not.toBeInTheDocument();
  expect(searchRequests()).toEqual(reads.map((path) => [path]));
}


// Expandable sidebar sections (1 Nov 2026): open every section header, as a person would to reach an item.
const openMenu = () => document.querySelectorAll('button[aria-controls^="nav-section-"][aria-expanded="false"]').forEach(button => fireEvent.click(button));
test("a completed manager can open Setup from the real sidebar and page search without resetting setup", async () => {
  open("barn_manager");
  const links = screen.getAllByRole("link", { name: "Setup", exact: true });
  expect(links).toHaveLength(1);
  expect(links[0]).toHaveAttribute("href", "/setup/facility");
  fireEvent.click(links[0]);
  expect(screen.getByTestId("location")).toHaveTextContent("/setup/facility");
  fireEvent.click(screen.getByRole("link", { name: "Dashboard", exact: true }));
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/manager");
  await searchSetupWithRejectedEntities("barn_manager");
  fireEvent.click(screen.getByRole("button", { name: /^Setup Open workspace page Page$/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/setup/facility");
  expect(api.post).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});

test.each(["admin", "barn_owner"])("%s retains exactly one existing Setup entry", (role) => {
  open(role);
  expect(screen.getAllByRole("link", { name: "Setup", exact: true, hidden: true })).toHaveLength(1);
  openMenu();
  expect(screen.getAllByRole("link", { name: "Setup", exact: true })).toHaveLength(1);
});

test.each(["trainer", "groom", "working_student", "horse_owner", "parent", "rider", "veterinarian", "farrier", "service_provider", "unknown"])("%s gains no Setup sidebar or search entry", async (role) => {
  open(role);
  expect(screen.queryByRole("link", { name: "Setup", exact: true, hidden: true })).not.toBeInTheDocument();
  await searchSetupWithRejectedEntities(role);
  expect(screen.queryByRole("button", { name: /^Setup Open workspace page Page$/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/manager");
  expect(api.post).not.toHaveBeenCalled();
});
