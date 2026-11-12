import React from "react";
import { render, screen, within } from "@testing-library/react";
import { api } from "../../lib/api";
import AdminAlerts, { mostSevere } from "./AdminAlerts";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (v) => (v ? new Date(v) : null) }));

const row = (ref, severity) => ({
  alert_ref: ref, key: "deleted_owner_payment", severity, facility_id: `barn_${ref}`, count: 1,
  oldest_at: "2026-11-12T10:00:00Z", newest_at: "2026-11-12T10:00:00Z",
});

test("a group's badge is its most severe row, whatever the order", () => {
  expect(mostSevere([row("a", "warning"), row("b", "critical")])).toBe("critical");
  expect(mostSevere([row("a", "info"), row("b", "warning")])).toBe("warning");
  expect(mostSevere([])).toBe("info");
});

test("a deleted account's plan group shows critical, and each row its own severity when they differ", async () => {
  api.get.mockResolvedValue({ data: { items: [row("a", "warning"), row("b", "critical")] } });
  render(<AdminAlerts />);
  const group = await screen.findByTestId("admin-alerts-group-deleted_owner_payment");
  const header = group.querySelector("header");
  expect(within(header).getByText("critical")).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-a")).getByText("warning")).toBeInTheDocument();
  expect(within(screen.getByTestId("admin-alerts-row-b")).getByText("critical")).toBeInTheDocument();
});

test("a group of one severity shows no per-row badge", async () => {
  api.get.mockResolvedValue({ data: { items: [row("a", "warning"), row("c", "warning")] } });
  render(<AdminAlerts />);
  await screen.findByTestId("admin-alerts-group-deleted_owner_payment");
  expect(within(screen.getByTestId("admin-alerts-row-a")).queryByText("warning")).not.toBeInTheDocument();
});
