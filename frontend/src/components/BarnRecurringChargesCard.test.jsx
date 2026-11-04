import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BarnRecurringChargesCard from "./BarnRecurringChargesCard";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "manager", barn_id: "barn", role: "barn_manager" } }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: (action) => action() }) }));

test.each([[true, 1], [false, 0]])("generated invoices fix their overdue basis, so a barn with no zone is told first (missing: %s)", async (missing, shown) => {
  api.get.mockImplementation(async (path) => ({ data: path === "/billing/settings" ? { auto_generate_monthly: false, zone_missing: missing } : [] }));
  render(<MemoryRouter><BarnRecurringChargesCard /></MemoryRouter>);
  await screen.findByTestId("recurring-auto");
  expect(screen.queryAllByTestId("barn-zone-missing")).toHaveLength(shown);
});
