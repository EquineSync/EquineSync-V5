// The weight chart's line takes its colour from a class only, so a lost class would leave no line at all.
import React from "react";
import { render, screen, within } from "@testing-library/react";

jest.mock("axios", () => ({
  create: () => ({ interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } } }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
}));
jest.mock("../components/QuickAddSheet", () => ({ __esModule: true, default: () => null }));

import { api } from "../lib/api";
import WeightTrends from "./WeightTrends";

test("two readings draw a line in the look's navy", async () => {
  const reading = (id, recorded_at, weight_lbs) => ({ id, data: { horse_name: "Synthetic horse", recorded_at, weight_lbs } });
  api.get.mockResolvedValue({ data: { records: [reading("w1", "2026-10-01", 1000), reading("w2", "2026-10-15", 1020)] } });
  render(<WeightTrends />);
  const chart = await screen.findByRole("img", { name: "Weight trend" });
  const line = chart.querySelector("polyline");
  expect(line).toHaveAttribute("points", "12,96 288,24");
  expect(line).toHaveClass("stroke-equine-navy");
  expect(line).not.toHaveAttribute("stroke");
  expect(line).toHaveAttribute("fill", "none");
  expect(within(chart.parentElement).getByText("1020 lb")).toBeInTheDocument();
});
