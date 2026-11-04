import { EMPTY_TIMING, newOperationId, timingBody, timingComplete, timingForm, timingHasPassed, timingLabel, timingProblem } from "./providerVisits";

test("a day-only visit reads as that calendar day wherever the reader is", () => {
  expect(timingLabel({ mode: "day", day: "2026-11-10" })).toBe("Nov 10, 2026");
  expect(timingLabel({ mode: "day", day: "2026-01-01" })).toBe("Jan 1, 2026");
});

test("an exact time and a window read as times", () => {
  expect(timingLabel({ mode: "exact", at: "2026-11-10T15:00:00+00:00" })).toMatch(/^Nov \d+, \d+:\d\d [AP]M$/);
  expect(timingLabel({ mode: "window", window_start: "2026-11-10T15:00:00+00:00", window_end: "2026-11-10T19:00:00+00:00" })).toMatch(/^Nov \d+, .* to Nov \d+, /);
});

test("no timing, or a day that can't be read, never breaks the page", () => {
  expect(timingLabel(null)).toBe("No time set");
  expect(timingLabel({ mode: "day", day: "soon" })).toBe("soon");
  expect(timingLabel({ mode: "day", day: "2026-13-01" })).toBe("2026-13-01");
});

test("a time has passed only once it is fully over", () => {
  const now = Date.parse("2026-11-10T12:00:00Z");
  expect(timingHasPassed({ mode: "exact", at: "2026-11-10T11:00:00Z" }, now)).toBe(true);
  expect(timingHasPassed({ mode: "exact", at: "2026-11-10T13:00:00Z" }, now)).toBe(false);
  expect(timingHasPassed({ mode: "window", window_start: "2026-11-10T10:00:00Z", window_end: "2026-11-10T11:00:00Z" }, now)).toBe(true);
  expect(timingHasPassed({ mode: "window", window_start: "2026-11-10T10:00:00Z", window_end: "2026-11-10T14:00:00Z" }, now)).toBe(false);
  expect(timingHasPassed({ mode: "day", day: "2026-11-08" }, now)).toBe(true);
  expect(timingHasPassed({ mode: "day", day: "2026-11-12" }, now)).toBe(false);
  expect(timingHasPassed(null, now)).toBe(false);
});

test("a stored time comes back to the form and goes out again unchanged", () => {
  for (const timing of [{ mode: "day", day: "2026-11-10" }, { mode: "exact", at: "2026-11-10T15:30:00.000Z" }, { mode: "window", window_start: "2026-11-10T15:00:00.000Z", window_end: "2026-11-10T19:00:00.000Z" }]) {
    expect(timingBody(timingForm(timing))).toEqual(timing);
  }
  // Just after the clocks change, west of UTC: only a machine in such a zone can see these fail.
  for (const at of ["2026-03-08T08:30:00.000Z", "2027-03-14T12:00:00.000Z"]) {
    expect(timingBody(timingForm({ mode: "exact", at }))).toEqual({ mode: "exact", at });
  }
});

test("a form is complete only with its own mode's fields", () => {
  expect(timingComplete(EMPTY_TIMING)).toBe(false);
  expect(timingComplete({ ...EMPTY_TIMING, day: "2026-11-10" })).toBe(true);
  expect(timingComplete({ ...EMPTY_TIMING, mode: "exact", day: "2026-11-10" })).toBe(false);
  expect(timingComplete({ ...EMPTY_TIMING, mode: "exact", at: "2026-11-10T15:30" })).toBe(true);
  expect(timingComplete({ ...EMPTY_TIMING, mode: "window", window_start: "2026-11-10T15:30" })).toBe(false);
  const backwards = { ...EMPTY_TIMING, mode: "window", window_start: "2026-11-10T15:30", window_end: "2026-11-10T15:30" };
  expect(timingProblem(backwards)).toMatch("after the start");
  expect(timingComplete(backwards)).toBe(false);
});

test("a mistyped year is stopped here, rather than throwing when it is sent", () => {
  const exact = { ...EMPTY_TIMING, mode: "exact", at: "20266-12-01T10:00" };
  expect(timingProblem(exact)).toBe("Check the date and time.");
  expect(timingComplete(exact)).toBe(false);
  const window = { ...EMPTY_TIMING, mode: "window", window_start: "2026-12-01T10:00", window_end: "20266-12-01T12:00" };
  expect(timingProblem(window)).toBe("Check the date and time.");
  expect(timingComplete(window)).toBe(false);
});

test("a year outside what the server takes is stopped, in every mode", () => {
  for (const [form, words] of [
    [{ ...EMPTY_TIMING, day: "20266-12-01" }, "Check the date."], [{ ...EMPTY_TIMING, day: "0202-12-01" }, "Check the date."],
    [{ ...EMPTY_TIMING, mode: "exact", at: "0202-12-01T10:00" }, "Check the date and time."], [{ ...EMPTY_TIMING, mode: "exact", at: "2100-01-01T10:00" }, "Check the date and time."],
  ]) {
    expect(timingProblem(form)).toBe(words);
    expect(timingComplete(form)).toBe(false);
  }
  expect(timingProblem({ ...EMPTY_TIMING, day: "2099-12-31" })).toBeNull();
  expect(timingProblem({ ...EMPTY_TIMING, mode: "exact", at: "2000-01-01T00:00", day: "20266-12-01" })).toBeNull();   // only this mode's fields count
});

test("an operation id fits what the server takes", () => {
  expect(newOperationId()).toMatch(/^[A-Za-z0-9_-]{8,80}$/);
});
