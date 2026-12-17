// The lesson review screens' time helpers (CodeRabbit, 17 Nov 2026). A stored lesson time with no zone is the barn's
// wall clock: it is read from its digits, never on the viewer's clock. Jest gives each test file a copy of
// process.env, so a test can't move the runner's own zone; these assert exact values instead, which differ from a
// viewer-clock reading wherever the runner isn't on UTC (and from the barn's own zone in the second test).
import { eligibleAt, latestStartAt, lessonTime } from "./lessonReview";

const HOUR = 3600 * 1000;

test("a time with its zone is exact, and one with none may have begun 14 hours before its digits read as UTC", () => {
  expect(eligibleAt("2026-11-20T10:00:00Z")).toBe(Date.UTC(2026, 10, 20, 10, 0));
  expect(eligibleAt("2026-11-20T10:00:00-07:00")).toBe(Date.UTC(2026, 10, 20, 17, 0));
  expect(eligibleAt("2026-11-20T10:00:00")).toBe(Date.UTC(2026, 10, 20, 10, 0) - 14 * HOUR);
  expect(eligibleAt("2026-11-20T10:00")).toBe(Date.UTC(2026, 10, 20, 10, 0) - 14 * HOUR);
  // The lesson API also accepts a space between date and time (operations._lesson_start), stored as sent.
  expect(eligibleAt("2026-11-20 10:00:00")).toBe(Date.UTC(2026, 10, 20, 10, 0) - 14 * HOUR);
  expect(eligibleAt("2026-11-20")).toBeNull();  // a date alone is not a lesson time
  expect(eligibleAt("not a time")).toBeNull();
  expect(eligibleAt(undefined)).toBeNull();
});

test("a time with no zone has surely begun everywhere only 12 hours after its digits read as UTC (CodeRabbit, 17 Nov)", () => {
  expect(latestStartAt("2026-11-20T10:00:00Z")).toBe(Date.UTC(2026, 10, 20, 10, 0));
  expect(latestStartAt("2026-11-20T10:00:00")).toBe(Date.UTC(2026, 10, 20, 10, 0) + 12 * HOUR);  // a UTC-12 barn
  expect(latestStartAt("2026-11-20 10:00:00")).toBe(Date.UTC(2026, 10, 20, 10, 0) + 12 * HOUR);
  expect(latestStartAt("2026-11-20")).toBeNull();
  expect(latestStartAt(null)).toBeNull();
});

test("seconds and fractions of a no-zone time count, so surely-begun is never early (CodeRabbit, 17 Nov)", () => {
  expect(latestStartAt("2026-11-20T10:00:59")).toBe(Date.UTC(2026, 10, 20, 10, 0, 59) + 12 * HOUR);
  expect(latestStartAt("2026-11-20T10:00:59.5")).toBe(Date.UTC(2026, 10, 20, 10, 0, 59, 500) + 12 * HOUR);
  expect(eligibleAt("2026-11-20 10:00:59.123")).toBe(Date.UTC(2026, 10, 20, 10, 0, 59, 123) - 14 * HOUR);
});

test("digits past the millisecond round surely-begun up, zoned or not, so it is never early (CodeRabbit, 17 Nov)", () => {
  expect(latestStartAt("2026-11-20T10:00:45.000999Z")).toBe(Date.UTC(2026, 10, 20, 10, 0, 45, 1));
  expect(latestStartAt("2026-11-20T10:00:45.000999+07:00")).toBe(Date.UTC(2026, 10, 20, 3, 0, 45, 1));
  expect(latestStartAt("2026-11-20T10:00:45.000999")).toBe(Date.UTC(2026, 10, 20, 10, 0, 45, 1) + 12 * HOUR);
  expect(latestStartAt("2026-11-20 10:00:45.999001")).toBe(Date.UTC(2026, 10, 20, 10, 0, 46, 0) + 12 * HOUR);
  // Zeros past the millisecond are exact, so nothing is added.
  expect(latestStartAt("2026-11-20T10:00:45.123000Z")).toBe(Date.UTC(2026, 10, 20, 10, 0, 45, 123));
  expect(latestStartAt("2026-11-20T10:00:45.123000")).toBe(Date.UTC(2026, 10, 20, 10, 0, 45, 123) + 12 * HOUR);
});

test("a stored time with no zone is shown with its own digits and the barn's zone name", () => {
  for (const stored of ["2026-11-20T00:30:00", "2026-11-20 00:30:00"]) {
    const text = lessonTime(stored, "America/Denver");
    expect(text).toContain("Nov 20");
    expect(text).toContain("12:30");
  }
});
