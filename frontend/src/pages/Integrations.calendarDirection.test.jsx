// FF-40-R003: the calendar export is one-way, and the page says so before and after an export.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => {
  const actual = jest.requireActual("../lib/api");
  return { ...actual, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() } };
});
jest.mock("../components/QuickAddSheet", () => () => null);
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
import { api } from "../lib/api";
import { toast } from "sonner";
import Integrations from "./Integrations";

const DIRECTION = "One-way export: import this .ics file into your calendar. Changes made in your calendar do not come back to EquineSync, and later changes here need a new export.";

afterEach(() => jest.restoreAllMocks());

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(async (url) => ({
    data: url === "/integrations/placeholders"
      ? [{ provider: "google_calendar", status: "credentials_required", ready_for: ["one_way_ics_export"] }]
      : { records: [] },
  }));
  api.post.mockResolvedValue({ data: {
    status: "calendar_export_ready", provider: "google_calendar", filename: "equinesync-google-calendar-2026-11-01.ics",
    content_type: "text/calendar", sources: ["competitions"], event_count: 2, events: [], ics: "BEGIN:VCALENDAR", message: DIRECTION,
  } });
  global.URL.createObjectURL = jest.fn(() => "blob:calendar");
  global.URL.revokeObjectURL = jest.fn();
  jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});  // jsdom has no navigation
});

test("the calendar card says the export is one-way before anything is exported", async () => {
  render(<Integrations />);
  const note = await screen.findByTestId("integrations-google-calendar-direction");
  expect(note).toHaveTextContent(/^One-way:/);
  expect(note).toHaveTextContent("don't come back to EquineSync");
  expect(screen.getByTestId("integrations-google-calendar-export")).toHaveTextContent("Export calendar file");
  expect(screen.queryByText(/two-way|lesson sync|calendar sync/i)).not.toBeInTheDocument();
});

test("after an export the page shows the server's one-way wording", async () => {
  render(<Integrations />);
  fireEvent.click(await screen.findByTestId("integrations-google-calendar-export"));
  await waitFor(() => expect(screen.getByTestId("google-calendar-export-direction")).toHaveTextContent(DIRECTION));
  expect(toast.success).toHaveBeenCalledWith("Calendar file downloaded. Import it into your calendar.");
});
