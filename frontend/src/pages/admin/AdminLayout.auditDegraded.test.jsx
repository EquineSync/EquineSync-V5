// P01-E (ADM-005, D-08): the admin shell shows the audit store's recent failures as a process-local observation
// (Codex N-420-01): a count with a time and scope, an explicit unknown when the health read fails before any
// observation, and an explicit stale state when it fails afterwards; never a claim of a global action lock.
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
jest.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ user: { id: "es-platform", role: "horse_owner", platform_role: "platform_admin", email: "p@equinesync.test" }, loading: false }),
}));
jest.mock("./AdminSidebar", () => () => <nav data-testid="sidebar" />);
jest.mock("./AdminTopbar", () => () => <header data-testid="topbar" />);
import { api } from "../../lib/api";
import AdminLayout, { AuditDegradedBanner } from "./AdminLayout";

test("a healthy audit store shows no banner", async () => {
  api.get.mockResolvedValue({ data: { status: "ok", audit: { degraded: false, failures_in_window: 0, window_seconds: 600 } } });
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/admin/portal/health"));
  expect(screen.queryByTestId("admin-audit-degraded")).toBeNull();
});

test("a degraded audit store shows the banner with the failure count", async () => {
  api.get.mockResolvedValue({ data: { status: "ok", audit: { degraded: true, failures_in_window: 3, window_seconds: 600, last_failure_at: "2026-10-15T14:00:00+00:00" } } });
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  const banner = await screen.findByTestId("admin-audit-degraded");
  expect(banner).toHaveAttribute("role", "alert");
  expect(screen.getByTestId("admin-audit-degraded-count")).toHaveTextContent("3");
  expect(banner).toHaveTextContent("in this API process");
  expect(banner).toHaveTextContent("3 audit writes failed in the last 10 min");
  expect(banner).toHaveTextContent("checks its own audit write when it runs");
  expect(banner).not.toHaveTextContent("refused until audit recovers");
});

test("a health read that fails before any observation shows unknown, not degraded", async () => {
  api.get.mockRejectedValue(new Error("synthetic health failure"));
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  const note = await screen.findByTestId("admin-audit-health-unknown");
  expect(note).toHaveAttribute("role", "status");
  expect(note).toHaveTextContent("Audit health unknown");
  expect(note).toHaveTextContent("says nothing about the audit store itself");
  expect(screen.queryByTestId("admin-audit-degraded")).toBeNull();
});

test("a failed refresh marks the last observation stale instead of keeping an unqualified count", async () => {
  jest.useFakeTimers();
  api.get.mockResolvedValueOnce({ data: { audit: { degraded: true, failures_in_window: 3, window_seconds: 600, scope: "process" } } })
         .mockRejectedValue(new Error("synthetic health failure"));
  render(<MemoryRouter><AdminLayout /></MemoryRouter>);
  await act(async () => {});
  expect(screen.getByTestId("admin-audit-degraded-count")).toHaveTextContent("3");
  await act(async () => { jest.advanceTimersByTime(60000); });
  expect(api.get).toHaveBeenCalledTimes(2);
  const banner = screen.getByRole("alert");
  expect(banner).toHaveTextContent("the health read has failed since");
  expect(screen.getByTestId("admin-audit-stale")).toBeInTheDocument();
  jest.useRealTimers();
});

test("a healthy observation followed by a failed read shows a stale status", () => {
  render(<AuditDegradedBanner audit={{ degraded: false, failures_in_window: 0, window_seconds: 600 }} observedAt="2026-10-16T01:00:00Z" readFailedAt="2026-10-16T01:02:00Z" />);
  expect(screen.getByTestId("admin-audit-health-stale")).toHaveTextContent("Audit health stale");
});

test("the banner renders nothing for a null or healthy state", () => {
  const { container } = render(<AuditDegradedBanner audit={null} />);
  expect(container).toBeEmptyDOMElement();
});
