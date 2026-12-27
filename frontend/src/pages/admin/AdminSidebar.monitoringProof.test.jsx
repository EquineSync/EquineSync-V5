// FF-01-R008 clause 3: the portal's sidebar reaches the Monitoring Proof page, home of the SMS and push proofs, for
// the two platform roles the proof cards show to. The sidebar only hides the link: the two proof routes are the guard.
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import AdminSidebar from "./AdminSidebar";
import { ADMIN_SECTION_CAPS } from "../../lib/permissions";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ activeBarn: { get: () => null, set: jest.fn() }, api: { get: jest.fn() } }));

// The test setup resets mocks before each test, so the answer is set here, not in the factory. Only a super_admin
// reads it: the sidebar asks for overdue Emergency Access reviews for that role.
beforeEach(() => api.get.mockResolvedValue({ data: { items: [] } }));

const show = (user) => render(<MemoryRouter><AdminSidebar user={user} /></MemoryRouter>);

test("the section is exactly the two roles the proof cards show to", () => {
  expect(ADMIN_SECTION_CAPS.monitoring_proof).toEqual(["super_admin", "platform_admin"]);
});

test.each(["super_admin", "platform_admin"])("a %s reaches Monitoring Proof from the sidebar", (role) => {
  show({ id: "u", platform_role: role });
  const link = screen.getByTestId("admin-nav-monitoring_proof");
  expect(link).toHaveTextContent("Monitoring Proof");
  expect(link).toHaveAttribute("href", "/admin/portal/monitoring-proof");
});

test.each(["support_admin", "billing_admin", "read_only_auditor"])("a %s has no Monitoring Proof link", (role) => {
  show({ id: "u", platform_role: role });
  expect(screen.getByTestId("admin-sidebar-nav")).toBeInTheDocument();
  expect(screen.queryByTestId("admin-nav-monitoring_proof")).toBeNull();
});

test("a barn admin with no platform role has no Monitoring Proof link", () => {
  show({ id: "u", role: "admin" });
  expect(screen.queryByTestId("admin-nav-monitoring_proof")).toBeNull();
});
