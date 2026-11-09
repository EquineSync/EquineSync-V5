// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): an account with no age gives its date of birth before
// any page; the step replaces every page and cannot be skipped. With the switch off main's rider banner stays.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import AppShell from "./AppShell";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("./ProfileMenu", () => () => <button>Profile menu</button>);
jest.mock("./NotificationsBell", () => () => <button>Notifications</button>);
jest.mock("./MissingAgesPrompt", () => () => null);
jest.mock("../lib/api", () => ({
  api: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
  activeBarn: { get: () => "barn-a" },
  sessionIdentity: {
    get: () => { const user = require("../context/AuthContext").useAuth().user; return user?.id ? { userId: user.id, barnId: user.barn_id || null } : null; },
    version: () => 1,
    credentialsCurrent: () => true,
  },
  tokens: { getAccess: () => "synthetic-access" },
  subscribeAuthorityChanges: () => () => {},
}));
jest.mock("../lib/edgeSwipe", () => ({ attachEdgeSwipe: () => () => {} }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => false }));

const refreshMe = jest.fn();
const logout = jest.fn();
function open(extra) {
  useAuth.mockReturnValue({ loading: false, refreshMe, logout, user: {
    id: "actor", role: "rider", full_name: "Synthetic rider", barn_id: "barn-a",
    onboarding_completed: true, facility_setup_complete: true, ...extra,
  } });
  return render(<MemoryRouter initialEntries={["/dashboard"]}>
    <Routes><Route element={<AppShell />}><Route path="/dashboard" element={<div data-testid="the-page">Page</div>} /></Route></Routes>
  </MemoryRouter>);
}

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockRejectedValue(new Error("not needed here"));
});

test("switch on: the step takes the place of the page, and the rider banner does not show", () => {
  open({ needs_birthdate: true, birthdate_required: true });
  expect(screen.getByTestId("birthdate-required-step")).toBeInTheDocument();
  expect(screen.queryByTestId("the-page")).toBeNull();
  expect(screen.queryByTestId("rider-birthdate-prompt")).toBeNull();
  expect(screen.queryByRole("button", { name: /skip|later|close|dismiss|not now/i })).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Add your date of birth" }));
});

test("switch off: main's rider banner shows above the page as before", () => {
  open({ needs_birthdate: true });
  expect(screen.getByTestId("rider-birthdate-prompt")).toBeInTheDocument();
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
  expect(screen.queryByTestId("birthdate-required-step")).toBeNull();
});

test("an account with an age sees the page", () => {
  open({});
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
  expect(screen.queryByTestId("birthdate-required-step")).toBeNull();
});

test("saving records the date once and reloads the account", async () => {
  api.post.mockResolvedValue({ data: { ok: true, minor_status: "adult" } });
  open({ needs_birthdate: true, birthdate_required: true });
  const save = screen.getByTestId("birthdate-required-save");
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "1985-03-04" } });
  fireEvent.click(save);
  await waitFor(() => expect(refreshMe).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith("/me/birthdate", { birthdate: "1985-03-04" });
});

test("a refused date says why and keeps the step", async () => {
  api.post.mockRejectedValue({ response: { data: { detail: "Enter a valid date of birth" } } });
  open({ needs_birthdate: true, birthdate_required: true });
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "2999-01-01" } });
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a valid date of birth");
  expect(refreshMe).not.toHaveBeenCalled();
  expect(screen.getByTestId("birthdate-required-step")).toBeInTheDocument();
});

test("signing out is the one way out of the step", () => {
  open({ needs_birthdate: true, birthdate_required: true });
  const step = screen.getByTestId("birthdate-required-step");
  const buttons = Array.from(step.querySelectorAll("button")).map((b) => b.textContent.trim());
  expect(buttons).toEqual(["Continue", "Sign out"]);
  fireEvent.click(screen.getByTestId("birthdate-required-sign-out"));
  expect(logout).toHaveBeenCalledTimes(1);
});
