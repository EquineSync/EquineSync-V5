// P01-G (ADM-009): the integrations page shows what was observed apart from what is configured,
// and renders the two new labels (unavailable; configured, unobserved) without falling back to "Attention".
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "es-platform", role: "horse_owner", platform_role: "platform_admin", email: "p@equinesync.test" }, loading: false }) }));
import { api } from "../../lib/api";
import AdminIntegrations from "./AdminIntegrations";

const ITEMS = [
  { slug: "stripe", label: "Stripe (Payments)", configured: true, status_label: "unavailable",
    observed: { status: "unavailable", last_valid_observation_at: null, basis: "last processed billing event",
                unavailable: ["last_successful_event_at", "stale_count"] },
    last_successful_event_at: null, stale_count: null },
  { slug: "resend", label: "Resend (Transactional Email)", configured: true, status_label: "configured_unobserved",
    observed: { status: "ok", last_valid_observation_at: null, basis: "no delivery record is kept here", unavailable: [] },
    pending_email_count: 0 },
  { slug: "webhooks", label: "Inbound Webhooks", configured: true, status_label: "healthy",
    observed: { status: "ok", last_valid_observation_at: "2026-10-15T01:00:00+00:00", basis: "last processed inbound event", unavailable: [] },
    stale_count: 0, last_successful_event_at: "2026-10-15T01:00:00+00:00" },
  { slug: "jobs", label: "Background Jobs", configured: null, status_label: "unavailable",
    observed: { status: "unavailable", last_valid_observation_at: null, basis: "status computation failed", unavailable: ["status"] } },
];

test("unavailable and configured-unobserved render as themselves, with the observed row", async () => {
  api.get.mockResolvedValue({ data: { items: ITEMS, total: 4 } });
  render(<MemoryRouter><AdminIntegrations /></MemoryRouter>);
  await waitFor(() => expect(screen.getByTestId("admin-integration-card-stripe")).toBeInTheDocument());
  expect(screen.getAllByTestId("integration-status-unavailable")).toHaveLength(2);
  expect(screen.getByTestId("integration-status-configured_unobserved")).toHaveTextContent("Configured, unobserved");
  expect(screen.getByTestId("integration-status-healthy")).toBeInTheDocument();
  expect(screen.queryByTestId("integration-status-attention")).toBeNull();
  expect(screen.getByTestId("integration-stripe-configured")).toHaveTextContent("Yes");
  expect(screen.getByTestId("integration-stripe-observed")).toHaveTextContent("unavailable (last_successful_event_at, stale_count)");
  expect(screen.getByTestId("integration-resend-observed")).toHaveTextContent("none recorded");
  expect(screen.getByTestId("integration-webhooks-observed")).toHaveTextContent("last valid");
  expect(screen.getByTestId("integration-jobs-configured")).toHaveTextContent("unknown");
  // R-417-02: a null counter reads unavailable on the list; a genuine zero is 0
  expect(screen.getByTestId("integration-stripe-stale-count")).toHaveTextContent("unavailable");
  expect(screen.getByTestId("integration-stripe-stale-count")).toHaveAttribute("data-unavailable", "true");
  expect(screen.getByTestId("integration-webhooks-stale-count")).toHaveTextContent("0");
  expect(screen.getByTestId("integration-webhooks-stale-count")).not.toHaveAttribute("data-unavailable");
  expect(screen.getByTestId("integration-resend-pending-emails")).toHaveTextContent("0");
});
