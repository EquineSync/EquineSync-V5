// P01-G (Codex R-417-02): the drawer renders a counter the server could not read as "unavailable"; a zero is 0.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
import { api } from "../../lib/api";
import AdminIntegrationDrawer from "./AdminIntegrationDrawer";

test("null stale/retry counts read unavailable; a genuine zero reads 0", async () => {
  api.get.mockResolvedValue({ data: {
    slug: "stripe", label: "Stripe (Payments)", configured: true, status_label: "unavailable",
    observed: { status: "unavailable", last_valid_observation_at: null, basis: "processed_at of the latest billing event", unavailable: ["stale_count"] },
    last_successful_event_at: null, stale_count: null, retry_count: null, recent_summaries: null,
  } });
  render(<AdminIntegrationDrawer slug="stripe" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByTestId("integration-detail-stale-count")).toBeInTheDocument());
  expect(screen.getByTestId("integration-detail-stale-count")).toHaveTextContent("unavailable");
  expect(screen.getByTestId("integration-detail-stale-count")).toHaveAttribute("data-unavailable", "true");
  expect(screen.getByTestId("integration-detail-retry-count")).toHaveTextContent("unavailable");
  expect(screen.getByTestId("integration-detail-observed")).toHaveTextContent("unavailable");
});

test("pending emails: null is unavailable, zero is 0", async () => {
  api.get.mockResolvedValueOnce({ data: {
    slug: "resend", label: "Resend (Transactional Email)", configured: true, status_label: "unavailable",
    observed: { status: "unavailable", last_valid_observation_at: null, basis: "no delivery record", unavailable: ["pending_email_count"] },
    pending_email_count: null,
  } });
  const { unmount } = render(<AdminIntegrationDrawer slug="resend" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByTestId("integration-detail-pending-emails")).toHaveTextContent("unavailable"));
  unmount();
  api.get.mockResolvedValueOnce({ data: {
    slug: "resend", label: "Resend (Transactional Email)", configured: true, status_label: "configured_unobserved",
    observed: { status: "ok", last_valid_observation_at: null, basis: "no delivery record", unavailable: [] },
    pending_email_count: 0,
  } });
  render(<AdminIntegrationDrawer slug="resend" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByTestId("integration-detail-pending-emails")).toHaveTextContent("0"));
  expect(screen.getByTestId("integration-detail-pending-emails")).not.toHaveAttribute("data-unavailable");
});
