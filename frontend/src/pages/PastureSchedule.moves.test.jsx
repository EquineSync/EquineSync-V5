import React from "react";
import { render, screen } from "@testing-library/react";
import PastureSchedule from "./PastureSchedule";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
const plan = { pasture: "North", horse_names: "Star", start_time: "09:00", end_time: "11:00", status: "planned" };
function open(history, status = "planned") {
  api.get.mockResolvedValue({ data: { records: [{ id: "block", data: { ...plan, status }, move_history: history }] } });
  render(<PastureSchedule />);
}

test("a planned, held or undated entry supplies no recorded start or finish", async () => {
  open([{ to: "planned", at: "2026-12-08T09:00:00Z" }, { to: "weather_hold", at: "2026-12-08T09:01:00Z" },
    { to: "active", at: "09:12" }], "weather_hold");
  expect(await screen.findByText("09:00")).toBeInTheDocument();
  expect(screen.getByText("No dated turnout start or finish recorded.")).toBeInTheDocument();
});

test("recorded start and finish use the saved actor, pasture and instant", async () => {
  open([{ from: "planned", to: "active", at: "2026-12-08T09:12:00+00:00", by_name: "Synthetic Groom", pasture: "East" },
    { from: "active", to: "complete", at: "2026-12-08T10:47:00+00:00", by_name: "Synthetic Manager", pasture: "East" }], "complete");
  const start = await screen.findByText(/Turnout started.*East.*Synthetic Groom/);
  const end = screen.getByText(/Turnout finished.*East.*Synthetic Manager/);
  expect(start.querySelector("time")).toHaveAttribute("datetime", "2026-12-08T09:12:00+00:00");
  expect(end.querySelector("time")).toHaveAttribute("datetime", "2026-12-08T10:47:00+00:00");
  expect(screen.getByText("09:00")).toBeInTheDocument();
});

test("malformed historical labels preserve the dated movement and the rest of the schedule", async () => {
  open([{to: "active", at: "2026-12-08T09:12:00Z", pasture: {old: "East"}, by_name: ["Recorder"]}]);
  const entry = await screen.findByText(/Turnout started.*Pasture unrecorded.*Recorder unrecorded/);
  expect(entry.querySelector("time")).toHaveAttribute("datetime", "2026-12-08T09:12:00Z");
  expect(screen.getByText("09:00")).toBeInTheDocument();
});
