// P01-G (Codex N-417-01): the subscription-health card shows a count it could not read as "unavailable".
import React from "react";
import { render, screen } from "@testing-library/react";
import AdminSubscriptionHealth from "./AdminSubscriptionHealth";

const DATA = {
  status_counts: { active: 3, trialing: 1, past_due: 0, canceled: 2, incomplete: 0 },
  provider_counts: { stripe: 3, apple: 0, google: 0, manual: 0, comped: 0 },
  webhook_health: { failed_last_24h: null, stuck_in_retry: null },
  _partial: true, _unavailable: ["webhook.failed_last_24h", "webhook.stuck_in_retry"],
  _coverage: { observed: 10, expected: 12 }, _data_through: "2026-10-15T01:00:00+00:00", _generated_at: "2026-10-15T01:00:00+00:00",
};

test("null webhook counts read unavailable, zeros stay zero, and the notice names the gap", () => {
  render(<AdminSubscriptionHealth data={DATA} loading={false} error={null} />);
  const failed = screen.getByTestId("admin-sub-health-failed-24-h-");
  expect(failed).toHaveTextContent("unavailable");
  expect(failed.querySelector("[data-unavailable]")).not.toBeNull();
  expect(screen.getByTestId("admin-sub-health-past-due")).toHaveTextContent("0");
  expect(screen.getByTestId("admin-subscription-health-partial")).toHaveTextContent("webhook.failed_last_24h, webhook.stuck_in_retry unavailable");
  expect(screen.getByTestId("admin-subscription-health-partial")).toHaveTextContent("Coverage 10/12");
});

test("a complete result shows no notice", () => {
  render(<AdminSubscriptionHealth data={{ ...DATA, webhook_health: { failed_last_24h: 0, stuck_in_retry: 0 }, _partial: false, _unavailable: [], _coverage: { observed: 12, expected: 12 } }} loading={false} error={null} />);
  expect(screen.queryByTestId("admin-subscription-health-partial")).toBeNull();
  expect(screen.getByTestId("admin-sub-health-failed-24-h-")).toHaveTextContent("0");
});
