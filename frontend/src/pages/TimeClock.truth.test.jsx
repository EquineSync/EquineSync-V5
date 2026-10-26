import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TimeClock, { hoursFor, withZone } from "./TimeClock";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() } }));

test("open and unreadable entries have no hours rather than zero", () => {
  expect(hoursFor({ clock_in: "2026-10-01T08:00:00Z", clock_out: "" })).toEqual({ hours: null, state: "open" });
  expect(hoursFor({ clock_in: "2026-10-01T08:00:00Z", clock_out: "2026-10-01T07:00:00Z" })).toEqual({ hours: null, state: "invalid" });
  expect(hoursFor({ clock_in: "2026-10-01T08:00:00Z", clock_out: "2026-10-01T16:30:00Z", break_minutes: 30 })).toEqual({ hours: 8, state: "complete" });
});

test("a typed local time is stored as an instant; a time with a zone is kept", () => {
  expect(withZone("2026-10-01T08:00:00Z")).toBe("2026-10-01T08:00:00Z");
  expect(withZone("2026-10-01T08:00:00-05:00")).toBe("2026-10-01T08:00:00-05:00");
  expect(withZone("2026-10-01T08:00")).toBe(new Date("2026-10-01T08:00").toISOString());
  expect(withZone("")).toBe("");
});

test("the page counts only complete entries and flags the rest", async () => {
  api.get.mockImplementation((url) => Promise.resolve({ data: url.includes("staff-directory") ? { items: [] } : { records: [
    { id: "a", data: { staff_name: "A", clock_in: "2026-10-01T08:00:00Z", clock_out: "2026-10-01T10:00:00Z" } },
    { id: "b", data: { staff_name: "B", clock_in: "2026-10-01T08:00:00Z", clock_out: "2026-10-01T07:00:00Z" } },
    { id: "c", data: { staff_name: "C", clock_in: "2026-10-01T08:00:00Z", clock_out: "" } },
  ] } }));
  render(<MemoryRouter><TimeClock /></MemoryRouter>);
  await screen.findByTestId("time-clock-state-a");
  expect(screen.getByTestId("time-clock-hours")).toHaveTextContent("2.00");
  expect(screen.getByTestId("time-clock-review")).toHaveTextContent("1 entry has times that need review");
  expect(screen.getByTestId("time-clock-state-b")).toHaveTextContent("times need review");
  expect(screen.getByTestId("time-clock-state-c")).toHaveTextContent("clocked in");
});
