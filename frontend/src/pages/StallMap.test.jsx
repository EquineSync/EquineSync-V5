// FF-18-R004: the stall map is where management's menu goes, so that's where turnout designees are named.
import React from "react";
import { render, screen } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/FacilityLocationsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/TurnoutDesigneesCard", () => ({ __esModule: true, default: () => <div data-testid="designees" /> }));
import { api } from "../lib/api";
import StallMap from "./StallMap";

test("the stall map carries the designee card", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("capabilities") ? { enabled: false } : { module: {}, records: [] } }));
  render(<StallMap />);
  expect(await screen.findByTestId("designees")).toBeInTheDocument();
});
