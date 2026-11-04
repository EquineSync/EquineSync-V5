import { timingLabel } from "./providerVisits";

test("a day-only visit reads as that calendar day wherever the reader is", () => {
  expect(timingLabel({ mode: "day", day: "2026-11-10" })).toBe("Nov 10, 2026");
  expect(timingLabel({ mode: "day", day: "2026-01-01" })).toBe("Jan 1, 2026");
});

test("an exact time and a window read as times", () => {
  expect(timingLabel({ mode: "exact", at: "2026-11-10T15:00:00+00:00" })).toMatch(/^Nov 10, /);
  expect(timingLabel({ mode: "window", window_start: "2026-11-10T15:00:00+00:00", window_end: "2026-11-10T19:00:00+00:00" })).toMatch(/^Nov 10, .* to Nov 10, /);
});

test("no timing, or a day that can't be read, never breaks the page", () => {
  expect(timingLabel(null)).toBe("No time set");
  expect(timingLabel({ mode: "day", day: "soon" })).toBe("soon");
});
