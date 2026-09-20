// WS-C audit (20 Sep 2026): a date-only value rendered one day early in US
// timezones because it was parsed as UTC midnight. The shared formatter now
// treats "YYYY-MM-DD" as a local calendar day. In a UTC runner the old code
// passed too, so the assertion is written against the local-day construction.
import { fmtDate, parseDate } from "./api";

test("a date-only value is the same calendar day in every timezone", () => {
  const d = parseDate("2026-09-17");
  expect([d.getFullYear(), d.getMonth(), d.getDate()]).toEqual([2026, 8, 17]);
  expect(fmtDate("2026-09-17")).toBe(new Date(2026, 8, 17).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }));
  expect(fmtDate("2026-09-17")).toContain("17");
});

test("a value with a time part keeps its instant, and junk is returned as given", () => {
  expect(parseDate("2026-09-17T06:44:13+00:00").toISOString()).toBe("2026-09-17T06:44:13.000Z");
  expect(fmtDate("not a date")).toBe("not a date");
  expect(fmtDate("")).toBe("—");
});
