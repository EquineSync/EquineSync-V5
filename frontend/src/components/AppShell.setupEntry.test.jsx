import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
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
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
function open(role) {
  useAuth.mockReturnValue({ user: {
    id: "actor", role, full_name: "Synthetic actor", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true,
  } });
  return render(<MemoryRouter initialEntries={["/dashboard/manager"]}>
    <AppShell /><Location />
  </MemoryRouter>);
}

beforeEach(() => {
  jest.useFakeTimers();
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("Entity search unavailable"));
});

afterEach(() => jest.useRealTimers());

async function searchSetup() {
  await act(async () => {
    fireEvent.change(screen.getByTestId("global-search"), { target: { value: "Setup" } });
    jest.advanceTimersByTime(180);
  });
  expect(screen.getByTestId("global-search-unavailable")).toBeInTheDocument();
}

test("a completed manager can open Setup from the real sidebar and page search without resetting setup", async () => {
  open("barn_manager");
  const links = screen.getAllByRole("link", { name: "Setup", exact: true });
  expect(links).toHaveLength(1);
  expect(links[0]).toHaveAttribute("href", "/setup/facility");
  fireEvent.click(links[0]);
  expect(screen.getByTestId("location")).toHaveTextContent("/setup/facility");
  fireEvent.click(screen.getByRole("link", { name: "Dashboard", exact: true }));
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/manager");
  await searchSetup();
  fireEvent.click(screen.getByRole("button", { name: /^Setup Open workspace page Page$/ }));
  expect(screen.getByTestId("location")).toHaveTextContent("/setup/facility");
  expect(api.post).not.toHaveBeenCalled();
  expect(api.patch).not.toHaveBeenCalled();
  expect(api.delete).not.toHaveBeenCalled();
});

test.each(["admin", "barn_owner"])("%s retains exactly one existing Setup entry", (role) => {
  open(role);
  expect(screen.getAllByRole("link", { name: "Setup", exact: true })).toHaveLength(1);
});

test.each(["trainer", "groom", "working_student", "horse_owner", "parent", "rider", "veterinarian", "farrier", "service_provider", "unknown"])("%s gains no Setup sidebar or search entry", async (role) => {
  open(role);
  expect(screen.queryByRole("link", { name: "Setup", exact: true })).not.toBeInTheDocument();
  await searchSetup();
  expect(screen.queryByRole("button", { name: /^Setup Open workspace page Page$/ })).not.toBeInTheDocument();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard/manager");
  expect(api.post).not.toHaveBeenCalled();
});
