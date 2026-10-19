// The dashboard's bottom button: a working create-or-join link for an account
// on its own; an account in a barn keeps its configured button.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";

let mockUser = null;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../components/TrustWorkflowPanel", () => () => null);
jest.mock("../../components/OwnerWellbeingPanel", () => () => null);
jest.mock("../../components/CompactBillingCard", () => () => null);
import PersonalDashboard from "./PersonalDashboard";

test("an owner on their own is offered create or join; one in a barn reaches their authorized horses", () => {
  mockUser = { id: "u1", role: "horse_owner", workspace: "private" };
  const { unmount } = render(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>);
  expect(screen.getByRole("link", { name: /Create a barn or join one/ })).toHaveAttribute("href", "/barn-access");
  expect(screen.queryByText(/Facility Connection Pending/)).not.toBeInTheDocument();
  unmount();

  mockUser = { id: "u2", role: "horse_owner", workspace: "barn", barn_id: "barn-1" };
  render(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>);
  expect(screen.getByRole("link", { name: /View my horses/ })).toHaveAttribute("href", "/my-horses");
  expect(screen.queryByRole("link", { name: /Create a barn or join one/ })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Messages/ })).toBeInTheDocument();
});

test("a rider on their own gets the same link; a rider in a barn reaches their own schedule", () => {
  mockUser = { id: "u3", role: "rider", workspace: "private" };
  const { unmount } = render(<MemoryRouter><PersonalDashboard profile="rider" /></MemoryRouter>);
  expect(screen.getByRole("link", { name: /Create a barn or join one/ })).toBeInTheDocument();
  unmount();
  mockUser = { id: "u4", role: "rider", workspace: "barn" };
  render(<MemoryRouter><PersonalDashboard profile="rider" /></MemoryRouter>);
  expect(screen.getByRole("link", { name: /View Schedule/ })).toHaveAttribute("href", "/my-lessons");
  expect(screen.getByRole("link", { name: "Schedule" })).toHaveAttribute("href", "/my-lessons");
  expect(screen.getByRole("link", { name: "Lessons" })).toHaveAttribute("href", "/my-lessons");
});


test("a connected guardian reaches the current linked-rider workspace from overview and schedule", () => {
  mockUser = { id: "guardian", role: "parent", workspace: "barn", barn_id: "barn-a" };
  render(<MemoryRouter><PersonalDashboard profile="guardian" /></MemoryRouter>);
  for (const name of ["View Rider Overview", "Rider Overview", "Schedule"]) expect(screen.getByRole("link", { name })).toHaveAttribute("href", "/my-lessons");
});


test("owner Documents guidance describes recorded status without enabling signature delivery", () => {
  mockUser = { id: "owner-docs", role: "horse_owner", workspace: "barn", barn_id: "barn-a" };
  render(<MemoryRouter><PersonalDashboard profile="owner" /></MemoryRouter>);
  expect(screen.getByText("Open Documents to review requests and recorded status shared with you. Legal signature sending remains unavailable unless separately enabled by the barn.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /sign|send signature|upload/i })).not.toBeInTheDocument();
  expect(screen.queryByText(/signatures are live|uploads ready|sign any document/i)).not.toBeInTheDocument();
});
