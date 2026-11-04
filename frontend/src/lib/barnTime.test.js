import { barnTime, LESSON_TIME } from "./barnTime";

const instant = "2026-11-09T17:00:00+00:00";
const viewers = (timeZoneName) => new Date(instant).toLocaleString([], { ...LESSON_TIME, timeZoneName });

afterEach(() => jest.restoreAllMocks());

test.each([["America/Denver", /10:00\sAM MT$/], ["America/New_York", /12:00\sPM ET$/], ["America/Chicago", /11:00\sAM CT$/]])(
  "the same instant reads on the barn's clock and names the zone in %s", (zone, expected) => {
    expect(barnTime(instant, zone)).toMatch(expected);
  });

test("the date is the barn's, not the viewer's, when the two differ", () => {
  expect(barnTime(instant.replace("17:00", "20:00"), "Asia/Tokyo")).toMatch(/^Nov 10, 2026/);
});

test("with no zone the viewer's clock is used, and still named", () => {
  expect(barnTime(instant, null)).toBe(viewers("shortGeneric"));
});

test("a zone the browser cannot read falls back to the viewer's clock, still named", () => {
  expect(barnTime(instant, "Not/AZone")).toBe(viewers("short"));
});

test("a browser without shortGeneric keeps the barn's clock and names the zone another way", () => {
  const real = Date.prototype.toLocaleString;
  jest.spyOn(Date.prototype, "toLocaleString").mockImplementation(function format(locale, options) {
    if (options.timeZoneName === "shortGeneric") throw new RangeError("Value shortGeneric out of range");
    return real.call(this, locale, options);
  });
  expect(barnTime(instant, "America/New_York")).toMatch(/12:00\sPM EST$/);
});

test.each([[null], [""], ["not a time"], ["2026-11-09"], [" 2026-11-09 "]])("%p is not a time", (value) => {
  expect(barnTime(value, "America/Denver")).toBe("Time to be confirmed");
  expect(barnTime(value, "America/Denver", undefined, "Not recorded")).toBe("Not recorded");
});

test("a screen can choose its own date parts and the zone is still named", () => {
  expect(barnTime(instant, "America/Denver", { weekday: "short", hour: "numeric", minute: "2-digit" })).toMatch(/^Mon,? 10:00\sAM MT$/);
});
