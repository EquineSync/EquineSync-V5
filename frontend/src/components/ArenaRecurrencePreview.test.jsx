// FF-19-R007: a weekly booking is checked date by date before anyone books it; nothing is saved.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
jest.mock("../lib/api", () => ({ api: { post: jest.fn() } }));
import { api } from "../lib/api";
import ArenaRecurrencePreview, { occurrenceStatus } from "./ArenaRecurrencePreview";
import ArenaResourcesCard from "./ArenaResourcesCard";

const ok = { start: "ok", end: "ok" };
const clear = { state: "clear", overlaps: [], requires_review: false };
const PRIVATE = { id: "b9", title: "Private lesson for Dana", status: "booked" };

beforeEach(() => api.post.mockReset());

const fill = () => {
  const field = (name) => screen.getByLabelText(name);
  fireEvent.change(field("Arena to check"), { target: { value: " Indoor " } });
  fireEvent.change(field("Starts"), { target: { value: "09:00" } });
  fireEvent.change(field("Ends"), { target: { value: "10:00" } });
  fireEvent.change(field("From"), { target: { value: "2026-11-02" } });
  fireEvent.change(field("Until"), { target: { value: "2026-11-16" } });
  fireEvent.click(screen.getByLabelText("Monday"));
};
const submit = () => fireEvent.click(screen.getByRole("button", { name: "Check these dates" }));

test.each([
  [{ local_time: { start: "nonexistent", end: "ok" }, would_save: false, conflict: clear }, "critical", "Time doesn't exist"],
  [{ local_time: { start: "ok", end: "ambiguous" }, would_save: false, conflict: clear }, "critical", "Time happens twice"],
  [{ local_time: { start: "unreadable", end: "ok" }, would_save: false, conflict: clear }, "critical", "Time unreadable"],
  [{ local_time: { ...ok, order: "local_time_order" }, would_save: false, conflict: clear }, "critical", "Ends before it starts"],
  [{ local_time: ok, would_save: true, conflict: clear }, "success", "Would save"],
  [{ local_time: ok, would_save: false, conflict: { state: "review_required", reason: "exclusive_or_capacity_conflict", overlaps: [PRIVATE] } }, "warning", "Needs review"],
])("each date says in words what it would meet (%#)", (row, tone, label) => {
  expect(occurrenceStatus(row)).toEqual(expect.objectContaining({ tone, label }));
});

test("the reason for a review is said without naming any other booking", () => {
  const review = (conflict, riders = 3) => occurrenceStatus({ local_time: ok, would_save: false, conflict: { state: "review_required", ...conflict } }, riders).text;
  expect(review({ reason: "exclusive_or_capacity_conflict", overlaps: [PRIVATE, { ...PRIVATE, id: "b8" }] })).toBe("Overlaps 2 bookings in this arena.");
  expect(review({ reason: "times_unknown", overlaps: [PRIVATE] })).toMatch(/times that can't be read/);
  expect(review({ reason: "capacity_not_configured", overlaps: [PRIVATE] })).toBe("Shares the arena with 1 booking, but this arena has no limit set.");
  expect(review({ reason: "exclusive_or_capacity_conflict", overlaps: [PRIVATE], capacity: { limit: 4, peak_count: 5, unknown_count: 0, requires_review: true } }))
    .toBe("5 at once would be over this arena's limit of 4.");
  expect(review({ reason: "exclusive_or_capacity_conflict", overlaps: [PRIVATE], capacity: { limit: 4, peak_count: 3, unknown_count: 1, requires_review: true } }))
    .toMatch(/don't say how many riders/);
  // The server's would_save decides: an allowed overlap that would save says so.
  expect(occurrenceStatus({ local_time: ok, would_save: true, conflict: { state: "allowed_overlap", overlaps: [PRIVATE] } }).text)
    .toBe("Shares the arena with 1 booking, which this arena allows.");
});

test("checking sends the pattern as entered, shows every date with its result, and never a booking's title", async () => {
  api.post.mockResolvedValue({ data: {
    occurrences: [
      { date: "2026-11-02", local_time: ok, conflict: clear, would_save: true },
      { date: "2026-11-09", local_time: ok, conflict: { state: "review_required", reason: "exclusive_or_capacity_conflict", overlaps: [PRIVATE], requires_review: true }, would_save: false },
      { date: "2026-11-16", local_time: { start: "ambiguous", end: "ok" }, conflict: clear, would_save: false },
    ],
    count: 3, truncated: false, preview_limit: 60, timezone: "America/New_York", timezone_configured: true,
  } });
  render(<ArenaRecurrencePreview arenas={["Indoor"]} />);
  fill();
  fireEvent.change(screen.getByLabelText("If a time happens twice"), { target: { value: "later" } });
  submit();
  await screen.findByTestId("arena-recurrence-result");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith("/arena-resources/recurrence-preview", {
    arena_name: "Indoor", start_time: "09:00", end_time: "10:00", capacity_count: null, weekdays: [0],
    start_date: "2026-11-02", until_date: "2026-11-16", start_fold: "later", end_fold: "later",
  });
  expect(screen.getByTestId("arena-recurrence-summary")).toHaveTextContent("3 dates: 1 would save, 2 need attention. Times are America/New_York.");
  expect(screen.getByTestId("arena-recurrence-2026-11-02")).toHaveTextContent("Monday 2026-11-02Would save");
  expect(screen.getByTestId("arena-recurrence-2026-11-09")).toHaveTextContent("Needs reviewOverlaps 1 booking in this arena.");
  expect(screen.getByTestId("arena-recurrence-2026-11-16")).toHaveTextContent("Time happens twice");
  expect(screen.queryByText(/Dana/)).toBeNull();
  expect(screen.getByText(/Nothing was saved/)).toBeInTheDocument();
});

test("no fold chosen sends none, so a repeated time is flagged rather than guessed", async () => {
  api.post.mockResolvedValue({ data: { occurrences: [], count: 0, truncated: false, preview_limit: 60, timezone: "UTC", timezone_configured: false } });
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  submit();
  await screen.findByTestId("arena-recurrence-result");
  expect(api.post.mock.calls[0][1]).toEqual(expect.objectContaining({ start_fold: null, end_fold: null }));
  expect(screen.getByTestId("arena-recurrence-summary")).toHaveTextContent("No dates in that range fall on the days chosen. Times are UTC (barn timezone not set; using the default).");
});

test("with no day of the week chosen, nothing is sent", () => {
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  fireEvent.click(screen.getByLabelText("Monday"));  // unchecked again
  submit();
  expect(screen.getByRole("alert")).toHaveTextContent("Choose at least one day of the week.");
  expect(api.post).not.toHaveBeenCalled();
});

test("more dates than the preview shows says so; a refusal shows the server's reason", async () => {
  api.post.mockResolvedValueOnce({ data: { occurrences: [{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true }],
    count: 1, truncated: true, preview_limit: 60, timezone: "UTC", timezone_configured: true } });
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  submit();
  expect(await screen.findByTestId("arena-recurrence-truncated")).toHaveTextContent("Only the first 60 dates are shown.");
  api.post.mockRejectedValueOnce({ response: { status: 409, data: { detail: "Arena inventory requires a bounded review before a preview" } } });
  fireEvent.change(screen.getByLabelText("Until"), { target: { value: "2026-11-30" } });
  expect(screen.queryByTestId("arena-recurrence-result")).toBeNull();  // the old result answered other fields
  submit();
  // The server's bare strings name its own fields: plain words reach the person instead.
  expect(await screen.findByRole("alert")).toHaveTextContent("Too many bookings fall on these dates to check here.");
  expect(screen.queryByText(/inventory|bounded/)).toBeNull();
});

test("dates in the wrong order are caught before sending, in plain words; one date needing attention reads as one", async () => {
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  fireEvent.change(screen.getByLabelText("Until"), { target: { value: "2026-10-01" } });
  submit();
  expect(screen.getByRole("alert")).toHaveTextContent("The last date is before the first.");
  expect(api.post).not.toHaveBeenCalled();
  api.post.mockResolvedValue({ data: { occurrences: [{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true },
    { date: "2026-11-09", local_time: { start: "nonexistent", end: "ok" }, conflict: clear, would_save: false }],
    count: 2, truncated: false, preview_limit: 60, timezone: "UTC", timezone_configured: true } });
  fireEvent.change(screen.getByLabelText("Until"), { target: { value: "2026-11-09" } });
  submit();
  expect(await screen.findByTestId("arena-recurrence-summary")).toHaveTextContent("2 dates: 1 would save, 1 needs attention.");
});

test("an answer for fields changed since is dropped", async () => {
  let answer;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  submit();
  expect(screen.getByRole("button", { name: "Checking..." })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "11:00" } });
  expect(screen.getByRole("button", { name: "Check these dates" })).toBeEnabled();
  await act(async () => { answer({ data: { occurrences: [{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true }],
    count: 1, truncated: false, preview_limit: 60, timezone: "UTC", timezone_configured: true } }); });
  expect(screen.queryByTestId("arena-recurrence-result")).toBeNull();
});

test("the arena card offers the check to managers only", () => {
  const board = { resources: [{ name: "Indoor", booking_mode: "exclusive", capacity_limit: null }], unconfigured_arenas: [], timezone: "UTC", timezone_configured: true };
  const { rerender } = render(<ArenaResourcesCard board={board} canManage={false} />);
  expect(screen.queryByTestId("arena-recurrence-preview")).toBeNull();
  rerender(<ArenaResourcesCard board={board} canManage />);
  expect(screen.getByTestId("arena-recurrence-preview")).toBeInTheDocument();
  expect(document.querySelector("#arena-recurrence-arenas option").value).toBe("Indoor");
});

const answer = (occurrences) => ({ data: { occurrences, count: occurrences.length, truncated: false, preview_limit: 60, timezone: "UTC", timezone_configured: true } });
const unknownCount = { state: "review_required", reason: "exclusive_or_capacity_conflict", overlaps: [], requires_review: true,
  capacity: { limit: 4, peak_count: 0, unknown_count: true, requires_review: true } };

test("an arena with a limit asks for the riders, sends them, and then says what the limit means", async () => {
  api.post.mockResolvedValueOnce(answer([{ date: "2026-11-02", local_time: ok, conflict: unknownCount, would_save: false }]));
  render(<ArenaRecurrencePreview arenas={["Indoor"]} />);
  fill();
  submit();
  expect(await screen.findByTestId("arena-recurrence-2026-11-02")).toHaveTextContent("This arena allows 4 at once. Enter how many riders to check against it.");
  api.post.mockResolvedValueOnce(answer([{ date: "2026-11-02", local_time: ok, would_save: false,
    conflict: { ...unknownCount, overlaps: [PRIVATE], capacity: { limit: 4, peak_count: 6, unknown_count: false, requires_review: true } } }]));
  fireEvent.change(screen.getByLabelText("Riders"), { target: { value: "3" } });
  submit();
  expect(await screen.findByTestId("arena-recurrence-2026-11-02")).toHaveTextContent("6 at once would be over this arena's limit of 4.");
  expect(api.post.mock.calls[1][1].capacity_count).toBe(3);
});

test("a booking that ends before it starts, or a date not entered in full, is caught before sending", () => {
  render(<ArenaRecurrencePreview arenas={["Indoor"]} />);
  fill();
  fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "08:00" } });
  submit();
  expect(screen.getByRole("alert")).toHaveTextContent("The booking ends before it starts.");
  fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "09:00" } });
  submit();
  expect(screen.getByRole("alert")).toHaveTextContent("The booking ends before it starts.");  // the same minute is no booking
  fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "10:00" } });
  fireEvent.change(screen.getByLabelText("Until"), { target: { value: "20261-01-01" } });
  submit();
  expect(screen.getByRole("alert")).toHaveTextContent("Enter the From and Until dates in full.");
  expect(api.post).not.toHaveBeenCalled();
});

test("an arena the server says isn't set up is named as such; one it says is set up isn't, whatever the page loaded", async () => {
  // The server answers from the arena records now; the list the page loaded earlier is not the judge.
  api.post.mockResolvedValueOnce(answer([{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true, resource_configured: false }]));
  render(<ArenaRecurrencePreview arenas={["Indor"]} />);
  fill();
  fireEvent.change(screen.getByLabelText("Arena to check"), { target: { value: "Indor" } });
  submit();
  expect(await screen.findByTestId("arena-recurrence-unconfigured")).toHaveTextContent("Indor isn't set up as an arena here");
  api.post.mockResolvedValueOnce(answer([{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true, resource_configured: true }]));
  fireEvent.change(screen.getByLabelText("Arena to check"), { target: { value: "Outdoor" } });  // not in the loaded list
  submit();
  await screen.findByTestId("arena-recurrence-result");
  expect(screen.queryByTestId("arena-recurrence-unconfigured")).toBeNull();
});

test("with another booking there and no riders entered, it is named as present, not as the problem", () => {
  // True in a shared arena (the overlap is allowed) and in an exclusive one; the result doesn't say which.
  const text = (overlaps) => occurrenceStatus({ local_time: ok, would_save: false, conflict: { ...unknownCount, overlaps } }).text;
  expect(text([PRIVATE])).toBe("Another booking is here at this time. Enter how many riders to check against this arena's limit of 4.");
  expect(text([PRIVATE, { ...PRIVATE, id: "b8" }])).toBe("2 other bookings are here at this time. Enter how many riders to check against this arena's limit of 4.");
});

test.each([
  [{ response: { status: 404, data: { detail: "Not found" } } }, "This check isn't available right now."],
  [{ response: { status: 422, data: { detail: "start_date and until_date are required (YYYY-MM-DD)" } } }, "Check the times, the dates and the days"],
  [{ response: { status: 409, data: { detail: { code: "x", message: "Arena held for review." } } } }, "Arena held for review."],
  [{ response: { status: 409, data: { detail: "Arena inventory requires a bounded review before a preview" } } }, "Too many bookings fall on these dates"],
  [new Error("Network Error"), "The dates could not be checked. Try again."],
])("a refusal shows words written for people (%#)", async (failure, words) => {
  api.post.mockRejectedValueOnce(failure);
  render(<ArenaRecurrencePreview arenas={[]} />);
  fill();
  submit();
  expect(await screen.findByRole("alert")).toHaveTextContent(words);
  expect(screen.queryByText(/start_date|until_date|Not found|inventory/)).toBeNull();
});

test("the result is announced to a screen reader", async () => {
  api.post.mockResolvedValue(answer([{ date: "2026-11-02", local_time: ok, conflict: clear, would_save: true }]));
  render(<ArenaRecurrencePreview arenas={["Indoor"]} />);
  fill();
  submit();
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("1 date: 1 would save, 0 need attention."));
  fireEvent.change(screen.getByLabelText("Ends"), { target: { value: "10:30" } });  // the answer no longer fits the form
  expect(screen.getByRole("status").textContent).toBe("");
});
