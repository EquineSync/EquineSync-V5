import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import OperationalResources from "./OperationalResources";

const renderResources = (user, extra = {}) => render(<MemoryRouter><OperationalResources user={user} barnId="barn-1" {...extra} /></MemoryRouter>);

test.each([
  ["admin", ["Waitlist", "Equipment & Tack", "Expenses"]],
  ["barn_manager", ["Waitlist", "Equipment & Tack", "Expenses"]],
  ["trainer", ["Waitlist", "Equipment & Tack"]],
  ["groom", ["Waitlist", "Equipment & Tack"]],
  ["working_student", ["Waitlist", "Equipment & Tack"]],
  ["barn_owner", ["Equipment & Tack", "Expenses"]],
  ["horse_owner", []], ["parent", []], ["rider", []], ["service_provider", []],
])("%s sees only existing route-permitted operational resources", (role, expected) => {
  renderResources({ id: "viewer", role, minor_status: "adult" });
  expect(screen.queryAllByRole("link").map(link => link.textContent)).toEqual(expected);
});

test.each(["under_13", "minor_13_to_17", "unknown"])("%s cannot receive a financial navigation entry", minor_status => {
  renderResources({ id: "viewer", role: "barn_manager", minor_status });
  expect(screen.queryByRole("link", { name: "Expenses" })).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Equipment & Tack" })).toHaveAttribute("href", "/equipment");
});

test.each([{ locked: true }, { barnId: "" }, { barnId: " " }, { barnId: null }])("sealed or missing facility context exposes no resources: %j", extra => {
  renderResources({ id: "viewer", role: "admin" }, extra);
  expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
});

test("missing identity exposes no links", () => {
  renderResources(null);
  expect(screen.queryAllByRole("link")).toHaveLength(0);
});

test("resource uses a normal named link and navigates within the app", () => {
  render(<MemoryRouter initialEntries={["/today"]}><Routes>
    <Route path="/today" element={<OperationalResources user={{ id: "viewer", role: "trainer" }} barnId="barn-1" />} />
    <Route path="/equipment" element={<p>Equipment destination</p>} />
  </Routes></MemoryRouter>);
  const link = screen.getByRole("link", { name: "Equipment & Tack" });
  expect(link).toHaveAttribute("href", "/equipment");
  expect(link.className).toContain("min-h-[44px]");
  fireEvent.click(link);
  expect(screen.getByText("Equipment destination")).toBeInTheDocument();
});


test.each([{ disabled: true }, { account_status: "suspended" }, { status: "deleted" }])("unavailable account state exposes no links: %j", state => {
  renderResources({ id: "viewer", role: "admin", ...state });
  expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
});
