// IDENTITY_FEATURES=birthdate_required (founder, 9 Nov 2026): an account with no age gives its date of birth before
// any page. Every signed-in route guard renders through BirthdateGate; the step has one way out, sign out, and asks
// before saving, since the date is saved once. With the switch off main's rider banner stays (AppShell).
import React from "react";
import fs from "fs";
import path from "path";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { BirthdateGate } from "./BirthdateRequiredStep";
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
const signedIn = (extra) => useAuth.mockReturnValue({ loading: false, refreshMe, logout, user: {
  id: "actor", role: "trainer", full_name: "Synthetic", barn_id: "barn-a", onboarding_completed: true, facility_setup_complete: true, ...extra,
} });
const gate = (extra) => { signedIn(extra); return render(<BirthdateGate><div data-testid="the-page">Page</div></BirthdateGate>); };

beforeEach(() => {
  jest.clearAllMocks();
  jest.useFakeTimers("modern");
  jest.setSystemTime(new Date(2026, 10, 9));     // 9 Nov 2026: 1985-03-04 is 41
  api.get.mockRejectedValue(new Error("not needed here"));
});
afterEach(() => jest.useRealTimers());

test("switch on: the step takes the place of the page, with sign out its only way out", () => {
  gate({ needs_birthdate: true, birthdate_required: true });
  expect(screen.getByTestId("birthdate-required-step")).toBeInTheDocument();
  expect(screen.queryByTestId("the-page")).toBeNull();
  const buttons = Array.from(screen.getByTestId("birthdate-required-step").querySelectorAll("button")).map((b) => b.textContent.trim());
  expect(buttons).toEqual(["Continue", "Sign out"]);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: "Add your date of birth" }));
  fireEvent.click(screen.getByTestId("birthdate-required-sign-out"));
  expect(logout).toHaveBeenCalledTimes(1);
});

test("an account with an age sees the page", () => {
  gate({});
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
  expect(screen.queryByTestId("birthdate-required-step")).toBeNull();
});

test("the age the date gives is shown and confirmed before anything is saved", async () => {
  api.post.mockResolvedValue({ data: { ok: true, minor_status: "adult" } });
  gate({ needs_birthdate: true, birthdate_required: true });
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "1985-03-04" } });
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  expect(screen.getByTestId("birthdate-required-age")).toHaveTextContent("That makes you 41 years old. Is that right?");
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("birthdate-required-change"));
  expect(screen.getByTestId("birthdate-required-input")).toHaveValue("1985-03-04");
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  fireEvent.click(screen.getByTestId("birthdate-required-confirm-save"));
  await waitFor(() => expect(refreshMe).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/me/birthdate", { birthdate: "1985-03-04" });
});

test("a date that is not a real past date is not offered for saving", () => {
  gate({ needs_birthdate: true, birthdate_required: true });
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "2030-01-01" } });
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  expect(screen.getByRole("alert")).toHaveTextContent("Enter a real date of birth.");
  expect(screen.queryByTestId("birthdate-required-confirm")).toBeNull();
});

test("a refused date says why and keeps the step", async () => {
  api.post.mockRejectedValue({ response: { data: { detail: "Your date of birth is already on record and can't be changed here." } } });
  gate({ needs_birthdate: true, birthdate_required: true });
  fireEvent.change(screen.getByTestId("birthdate-required-input"), { target: { value: "1985-03-04" } });
  fireEvent.click(screen.getByTestId("birthdate-required-save"));
  fireEvent.click(screen.getByTestId("birthdate-required-confirm-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("already on record");
  expect(refreshMe).not.toHaveBeenCalled();
  expect(screen.getByTestId("birthdate-required-step")).toBeInTheDocument();
});

test("every signed-in route guard renders through the gate: the app shell's guard, setup and the admin portal", () => {
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  const protectedGuard = app.slice(app.indexOf("const Protected ="), app.indexOf("const RoleProtected"));
  expect(protectedGuard).toContain("return <BirthdateGate><TermsGate>{children}</TermsGate></BirthdateGate>;");   // #1587 PR 5b
  const setupGuard = app.slice(app.indexOf("const SetupProtected"), app.indexOf("const permit ="));
  expect(setupGuard).toContain("if (user.birthdate_required) return <BirthdateGate>{null}</BirthdateGate>;");
  const admin = fs.readFileSync(path.join(__dirname, "..", "pages", "admin", "AdminLayout.jsx"), "utf8");
  expect(admin).toContain("export default function AdminLayout() {\n  return <BirthdateGate><TermsGate><AdminPortalLayout /></TermsGate></BirthdateGate>;");
});

test("switch off: main's rider banner shows above the page as before", () => {
  jest.useRealTimers();
  signedIn({ role: "rider", needs_birthdate: true });
  render(<MemoryRouter initialEntries={["/dashboard"]}>
    <Routes><Route element={<AppShell />}><Route path="/dashboard" element={<div data-testid="the-page">Page</div>} /></Route></Routes>
  </MemoryRouter>);
  expect(screen.getByTestId("rider-birthdate-prompt")).toBeInTheDocument();
  expect(screen.getByTestId("the-page")).toBeInTheDocument();
});
