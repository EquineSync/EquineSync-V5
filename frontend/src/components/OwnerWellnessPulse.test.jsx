// FF-11-R006: recorded observations only, with the window, refresh time, dates and coverage;
// "not enough recorded information" when nothing was recorded; a failed refresh keeps what was
// loaded and says when; absent when the server does not offer it.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
import { api } from "../lib/api";
import OwnerWellnessPulse from "./OwnerWellnessPulse";

const empty = (key, label) => ({ key, label, state: "not_enough_information", message: "Not enough recorded information.",
  last_recorded_at: null, dates: [], coverage: { days_with_records: 0, days_in_window: 7 }, observations: [] });
const pulse = (over = {}) => ({
  horse_id: "h1", horse_name: "Bella", refreshed_at: "2026-11-10T15:00:00+00:00", load: "complete", state: "recorded",
  message: null, note: "Observations from recorded entries only. This is not a health assessment.",
  window: { first_day: "2026-11-04", last_day: "2026-11-10", days: 7, timezone: "America/New_York" },
  sources: [
    { key: "recorded_care", label: "Recorded care", state: "recorded", message: "Recorded on 2 of 7 days.",
      dates: ["2026-11-09", "2026-11-10"], coverage: { days_with_records: 2, days_in_window: 7 },
      observations: [{ kind: "feed", label: "Feeding", count: 3, last_day: "2026-11-10" }] },
    { key: "daily_checks", label: "Daily checks", state: "recorded", message: "Recorded on 1 of 7 days.", dates: ["2026-11-10"],
      coverage: { days_with_records: 1, days_in_window: 7 },
      observations: [{ kind: "water", label: "Water check", count: 3, by_status: { ok: 2, needs_attention: 1 }, last_day: "2026-11-10" }] },
    empty("provider_visits", "Provider visits"),
  ],
  ...over,
});

beforeEach(() => jest.clearAllMocks());

test("shows the window, refresh time, coverage and counts, with the observation-only note", async () => {
  api.get.mockResolvedValue({ data: pulse() });
  render(<OwnerWellnessPulse horseId="h1" />);
  expect(await screen.findByTestId("wellness-pulse-window")).toHaveTextContent("Nov 4, 2026 to Nov 10, 2026 (7 barn days, America/New_York)");
  const care = screen.getByTestId("wellness-pulse-source-recorded_care");
  expect(care).toHaveTextContent("Recorded on 2 of 7 days.");
  expect(care).toHaveTextContent("Feeding: 3 recorded, last Nov 10, 2026");
  expect(care).toHaveTextContent("Dates with records: Nov 9, 2026, Nov 10, 2026");
  expect(screen.getByTestId("wellness-pulse-message-provider_visits")).toHaveTextContent("Not enough recorded information.");
  expect(screen.getByTestId("wellness-pulse-source-daily_checks")).toHaveTextContent("Water check: 3 recorded (2 OK, 1 needs attention), last Nov 10, 2026");
  expect(screen.getByTestId("wellness-pulse-note")).toHaveTextContent("This is not a health assessment.");
  expect(api.get).toHaveBeenCalledWith("/horses/h1/wellness-pulse", { params: { days: 7 } });
  expect(screen.queryByText(/score|healthy|all clear/i)).toBeNull();
});

test("says so when nothing was recorded at all", async () => {
  api.get.mockResolvedValue({ data: pulse({ state: "not_enough_information", message: "Not enough recorded information.",
    sources: [empty("recorded_care", "Recorded care"), empty("daily_checks", "Daily checks"), empty("provider_visits", "Provider visits")] }) });
  render(<OwnerWellnessPulse horseId="h1" />);
  expect(await screen.findByTestId("wellness-pulse-overall")).toHaveTextContent("Not enough recorded information.");
});

test("a partial load is labelled", async () => {
  api.get.mockResolvedValue({ data: pulse({ load: "partial", state: "partial" }) });
  render(<OwnerWellnessPulse horseId="h1" />);
  expect(await screen.findByTestId("wellness-pulse-partial")).toHaveTextContent("incomplete");
});

test("a failed refresh keeps what was loaded and says when it was loaded", async () => {
  api.get.mockResolvedValueOnce({ data: pulse() }).mockRejectedValueOnce({ response: { status: 500 } });
  render(<OwnerWellnessPulse horseId="h1" />);
  await screen.findByTestId("wellness-pulse-window");
  fireEvent.click(screen.getByRole("button", { name: "Refresh observations" }));
  expect(await screen.findByTestId("wellness-pulse-refresh-failed")).toHaveTextContent("Showing what was loaded Nov 10");
  expect(screen.getByTestId("wellness-pulse-source-recorded_care")).toHaveTextContent("Feeding: 3 recorded");
});

test("choosing a wider window reads it", async () => {
  api.get.mockResolvedValue({ data: pulse() });
  render(<OwnerWellnessPulse horseId="h1" />);
  await screen.findByTestId("wellness-pulse-window");
  fireEvent.change(screen.getByTestId("wellness-pulse-days"), { target: { value: "30" } });
  expect(screen.getByTestId("wellness-pulse-days")).toBeInTheDocument();  // the panel stays while the window loads
  await screen.findByTestId("wellness-pulse-window");
  expect(api.get).toHaveBeenLastCalledWith("/horses/h1/wellness-pulse", { params: { days: 30 } });
});

test("absent when the server does not offer it, or answers for another horse", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container, unmount } = render(<OwnerWellnessPulse horseId="h1" />);
  await new Promise((r) => setTimeout(r, 0));
  expect(container).toBeEmptyDOMElement();
  unmount();
  api.get.mockResolvedValue({ data: pulse({ horse_id: "other" }) });
  const second = render(<OwnerWellnessPulse horseId="h1" />);
  await new Promise((r) => setTimeout(r, 0));
  expect(second.container).toBeEmptyDOMElement();
});

test("a stale source shows its last recorded day", async () => {
  api.get.mockResolvedValue({ data: pulse({ sources: [{ key: "recorded_care", label: "Recorded care", state: "stale",
    message: "Nothing recorded in this window.", last_recorded_day: "2026-10-20", dates: [], coverage: { days_with_records: 0, days_in_window: 7 },
    observations: [] }] }) });
  render(<OwnerWellnessPulse horseId="h1" />);
  expect(await screen.findByTestId("wellness-pulse-message-recorded_care")).toHaveTextContent("Nothing recorded in this window. Last recorded Oct 20, 2026.");
});

test("a 404 after a successful load hides the panel", async () => {
  api.get.mockResolvedValueOnce({ data: pulse() }).mockRejectedValueOnce({ response: { status: 404 } });
  const { container } = render(<OwnerWellnessPulse horseId="h1" />);
  await screen.findByTestId("wellness-pulse-window");
  fireEvent.click(screen.getByRole("button", { name: "Refresh observations" }));
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});
