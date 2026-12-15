// FF-01-R006 (R006-1c-3): the "Synced / Updated" badge tells its time on the barn's clock, or says it is the viewer's.
// Lead's record (23 Nov 2026): "LastSyncedBadge barn clock goes to R006-1c."
// The lead's R006-1c rulings (28 Nov 2026): "PROVIDER: the viewer's own zone, as barnTime does, and the badge says which clock it
// is ("your time"), never a bare HH:MM that could be read as the barn's."
// The clock is pinned (modern fake timers and setSystemTime); the real clock is never read. This repo's jest setup does
// not fix the zone, so the barn zones and the instant are chosen so the barn's reading is the same on any machine, and
// the viewer's own reading is made here the way the badge makes it, on whatever machine runs the test.
import React from "react";
import { act, render, screen } from "@testing-library/react";
import LastSyncedBadge from "./LastSyncedBadge";

const AT = "2026-11-09T17:00:00.000Z";
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const after = (ms) => new Date(Date.parse(AT) + ms);
// Text as a person reads it: the browser puts a narrow no-break space before AM and PM.
const words = (text) => text.replace(/\s+/g, " ").trim();
const label = (testid = "today-last-synced") => words(screen.getByTestId(testid).textContent);
const viewers = () => words(new Date(AT).toLocaleString([], { hour: "numeric", minute: "2-digit" }));
// What main showed after an hour: the browser's 24-hour HH:MM, with no clock named.
const BARE = /\b\d{2}:\d{2}$/;

beforeEach(() => {
  jest.useFakeTimers();
  jest.setSystemTime(after(2 * HOUR));
});
afterEach(() => { jest.useRealTimers(); });

test.each([
  ["America/Denver", "Synced 10:00 AM MT"],
  ["America/Chicago", "Synced 11:00 AM CT"],
  ["America/New_York", "Synced 12:00 PM ET"],
])("over an hour old, with the barn's zone %s, it tells the barn's time and names the zone", (zone, expected) => {
  render(<LastSyncedBadge at={AT} timezone={zone} />);
  expect(label()).toBe(expected);
});

test("over an hour old it follows the barn's zone, not the viewer's clock: two barns, one instant, two times", () => {
  const { rerender } = render(<LastSyncedBadge at={AT} timezone="America/Denver" verb="Updated" tone="secondary" />);
  expect(label("dashboard-last-synced")).toBe("Updated 10:00 AM MT");
  rerender(<LastSyncedBadge at={AT} timezone="Asia/Tokyo" verb="Updated" tone="secondary" />);
  // The viewer's clock did not move between the two; only the barn did.
  expect(label("dashboard-last-synced")).toBe("Updated 2:00 AM Japan Time");
  expect(label("dashboard-last-synced")).not.toMatch(BARE);
});

test.each([["absent", undefined], ["null", null], ["empty", ""]])(
  "over an hour old with no barn zone (%s), it tells the viewer's time and says so, never a bare HH:MM", (_name, zone) => {
    render(<LastSyncedBadge at={AT} timezone={zone} verb="Updated" tone="secondary" />);
    expect(label("dashboard-last-synced")).toBe(`Updated ${viewers()}, your time`);
    expect(label("dashboard-last-synced")).not.toMatch(BARE);
  });

test("the badge's own 30-second tick moves it from minutes ago to the barn's clock once the hour has passed", () => {
  jest.setSystemTime(after(HOUR - 20_000));
  render(<LastSyncedBadge at={AT} timezone="America/Denver" />);
  expect(label()).toBe("Synced 60m ago");
  act(() => { jest.advanceTimersByTime(30_000); });
  expect(label()).toBe("Synced 10:00 AM MT");
});

// Under an hour nothing changes, with or without a zone (a pin: main shows the same words).
test.each([
  ["seconds", 10_000, "just now"],
  ["one_minute", MINUTE, "1 min ago"],
  ["five_minutes", 5 * MINUTE, "5m ago"],
  ["fifty_nine_minutes", 59 * MINUTE, "59m ago"],
])("under an hour (%s) the relative words are unchanged, with or without a zone", (_name, age, relative) => {
  jest.setSystemTime(after(age));
  const { rerender } = render(<LastSyncedBadge at={AT} timezone="America/Denver" />);
  expect(label()).toBe(`Synced ${relative}`);
  rerender(<LastSyncedBadge at={AT} />);
  expect(label()).toBe(`Synced ${relative}`);
  rerender(<LastSyncedBadge at={AT} timezone="America/Denver" verb="Overview · Updated" tone="secondary" />);
  expect(label("dashboard-last-synced")).toBe(`Overview · Updated ${relative}`);
});
