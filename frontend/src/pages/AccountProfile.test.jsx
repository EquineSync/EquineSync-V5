import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import MyProfile from "./MyProfile";
import Account from "./Account";
jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../components/SessionsCard", () => () => <div data-testid="sessions-card">Sessions</div>);
jest.mock("../components/MfaCard", () => () => <div data-testid="mfa-card">MFA</div>);
const person = { full_name: "Alex Morgan", email: "alex@example.test", role: "trainer", barn_name: "Home Barn" };
const show = (component, user = person) => { useAuth.mockReturnValue({ user }); return render(<MemoryRouter>{component}</MemoryRouter>); };
test.each([["trainer", "trainer"], ["barn_owner", "barn-owner"], ["parent", "guardian"], ["horse_owner", "owner"], ["rider", "rider"], ["barn_manager", "manager"], ["groom", "staff"]])("%s opens only its existing role profile", (role, path) => {
  show(<MyProfile />, { ...person, role });
  expect(screen.getByRole("heading", { name: "My Profile" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open role profile" })).toHaveAttribute("href", `/role-intake/${path}`);
  expect(screen.getByText(person.email)).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});
test("a role without an editor shows honest availability", () => {
  show(<MyProfile />, { ...person, role: "service_provider" });
  expect(screen.queryByRole("link", { name: "Open role profile" })).not.toBeInTheDocument();
  expect(screen.getByText(/separate role profile editor is not available/)).toBeInTheDocument();
});
test("Account reuses security and the authorized subscription route", () => {
  show(<Account />, { ...person, role: "horse_owner" });
  expect(screen.getByRole("heading", { name: "Account" })).toBeInTheDocument();
  expect(screen.getByTestId("sessions-card")).toBeInTheDocument();
  expect(screen.getByTestId("mfa-card")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Manage EquineSync subscription" })).toHaveAttribute("href", "/billing/subscription");
});
test.each(["rider", "trainer", "parent", "service_provider"])("Account does not broaden %s subscription privileges", (role) => {
  show(<Account />, { ...person, role });
  expect(screen.queryByRole("link", { name: "Manage EquineSync subscription" })).not.toBeInTheDocument();
  expect(screen.getByText(/Subscription management is not available/)).toBeInTheDocument();
});
test.each(["minor_13_to_17", "under_13", "unknown"])("%s cannot see subscriptions even with an eligible role", (minor_status) => {
  show(<Account />, { ...person, role: "horse_owner", minor_status });
  expect(screen.queryByTestId("account-subscription")).not.toBeInTheDocument();
  expect(screen.getByTestId("sessions-card")).toBeInTheDocument();
});
