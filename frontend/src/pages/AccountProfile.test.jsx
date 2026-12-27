import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import MyProfile from "./MyProfile";
import Account from "./Account";
import { activeBarn, api } from "../lib/api";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/SessionsCard", () => () => <div data-testid="sessions-card">Sessions</div>);
jest.mock("../components/MfaCard", () => () => <div data-testid="mfa-card">MFA</div>);
const person = { full_name: "Alex Morgan", email: "alex@example.test", role: "trainer", barn_name: "Home Barn" };
const show = (component, user = person) => { useAuth.mockReturnValue({ user }); return render(<MemoryRouter>{component}</MemoryRouter>); };
test.each([["trainer", "trainer"], ["barn_owner", "barn-owner"], ["parent", "guardian"], ["horse_owner", "owner"], ["rider", "rider"], ["barn_manager", "manager"], ["groom", "staff"]])("%s opens only its existing role profile", (role, path) => {
  show(<MyProfile />, { ...person, role });
  expect(screen.getByRole("heading", { name: "My Profile" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Role Profile" })).toHaveAttribute("href", `/role-intake/${path}`);
  expect(screen.getByText(person.email)).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});
test("a role without an editor shows honest availability", () => {
  show(<MyProfile />, { ...person, role: "service_provider" });
  expect(screen.queryByRole("link", { name: "Open Role Profile" })).not.toBeInTheDocument();
  expect(screen.getByText(/separate role profile editor is not available/)).toBeInTheDocument();
});
test("Account reuses security and the authorized subscription route", () => {
  show(<Account />, { ...person, role: "horse_owner" });
  expect(screen.getByRole("heading", { name: "Account" })).toBeInTheDocument();
  expect(screen.getByTestId("sessions-card")).toBeInTheDocument();
  expect(screen.getByTestId("mfa-card")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage EquineSync Subscription" })).toHaveAttribute("href", "/billing/subscription");
});
// 13 Nov 2026: a role that can hold a plan of its own reaches its own My Membership page; the server shows only that plan.
test.each(["trainer", "service_provider", "veterinarian", "farrier"])("Account links %s to their own subscription", (role) => {
  show(<Account />, { ...person, role });
  expect(screen.getByRole("link", { name: "Manage EquineSync Subscription" })).toHaveAttribute("href", "/billing/subscription");
});
test("Account links an adult rider to their own subscription", () => {
  show(<Account />, { ...person, role: "rider", minor_status: "adult" });
  expect(screen.getByRole("link", { name: "Manage EquineSync Subscription" })).toHaveAttribute("href", "/billing/subscription");
});
test.each(["parent", "groom", "working_student"])("Account does not broaden %s subscription privileges", (role) => {
  show(<Account />, { ...person, role });
  expect(screen.queryByRole("link", { name: "Manage EquineSync Subscription" })).not.toBeInTheDocument();
  expect(screen.getByText(/Subscription management is not available/)).toBeInTheDocument();
});
test.each([
  ["with no age on record", {}],
  ["who is a minor", { minor_status: "minor_13_to_17" }],
  ["whose status is unknown", { minor_status: "unknown" }],
])("a rider %s sees no subscription card at all", (_name, age) => {
  const { minor_status: _dropped, birthdate: _also, ...ageless } = person;
  show(<Account />, { ...ageless, role: "rider", ...age });
  expect(screen.queryByTestId("account-subscription")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Manage EquineSync Subscription" })).not.toBeInTheDocument();
});
test.each(["minor_13_to_17", "under_13", "unknown"])("%s cannot see subscriptions even with an eligible role", (minor_status) => {
  show(<Account />, { ...person, role: "horse_owner", minor_status });
  expect(screen.queryByTestId("account-subscription")).not.toBeInTheDocument();
  expect(screen.getByTestId("sessions-card")).toBeInTheDocument();
});

test("Calendar cleanup follows the selected barn without unmounting the separate Google sign-in control", async () => {
  const get = jest.spyOn(api, "get").mockImplementation(async (url, config) => {
    if (url === "/auth/google/link") return {data: {linked: true}};
    if (url === "/calendar-sync/google/connection") return {data: {available: false,
      connection: config._expectedBarn === "home" ? {id: "owned", status: "connected"} : null}};
    return {data: {}};
  });
  try {
    activeBarn.set("home");
    show(<Account />, {...person, id: "owner", barn_id: "home"});
    await screen.findByRole("button", {name: "Disconnect Google Calendar"});
    const signIn = await screen.findByRole("button", {name: "Unlink Google account"});
    act(() => activeBarn.set("visiting"));
    await waitFor(() => expect(get).toHaveBeenCalledWith("/calendar-sync/google/connection",
      expect.objectContaining({_expectedUser: "owner", _expectedBarn: "visiting"})));
    expect(screen.queryByRole("button", {name: "Disconnect Google Calendar"})).not.toBeInTheDocument();
    expect(screen.getByRole("button", {name: "Unlink Google account"})).toBe(signIn);
    act(() => activeBarn.set("home"));
    await screen.findByRole("button", {name: "Disconnect Google Calendar"});
  } finally { act(() => activeBarn.clear()); get.mockRestore(); }
});
