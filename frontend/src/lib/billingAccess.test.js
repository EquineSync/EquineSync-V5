import { isBillingPayer, isMinorAccount } from "./billingAccess";
import { getRoleNavigation } from "./roleNavigation";

beforeEach(() => {
  jest.useFakeTimers();
  // It is still October 16 in Chicago: authorization uses the UTC calendar day.
  jest.setSystemTime(new Date("2026-10-17T00:30:00.000Z"));
});
afterEach(() => jest.useRealTimers());

test.each([undefined, null, "", "  ", "adult", " ADULT "])("preserves unrecorded/adult status without a birthdate: %p", (minor_status) => {
  expect(isMinorAccount({ minor_status })).toBe(false);
});

test.each(["minor", "minor_13_to_17", "under_13", "unknown", "unrecognized", 0, false, {}, []])("denies nonadult or malformed status: %p", (minor_status) => {
  expect(isMinorAccount({ minor_status, birthdate: "1980-01-01" })).toBe(true);
});

test.each([undefined, null, "", "  "])("preserves unrecorded birthdate: %p", (birthdate) => {
  expect(isMinorAccount({ minor_status: "adult", birthdate })).toBe(false);
});

test.each([
  ["2008-10-17", false], ["2008-10-18", true], ["2008-10-16", false],
  ["2011-10-01", true], ["2027-01-01", true], [" 1980-01-01 ", false],
  ["2008-02-29", false], ["0001-01-01", false],
])("uses the real UTC birthday for %s", (birthdate, denied) => {
  expect(isMinorAccount({ minor_status: "adult", birthdate })).toBe(denied);
  expect(isMinorAccount({ birthdate })).toBe(denied);
});

test.each([
  "2008-02-30", "2007-02-29", "1900-02-29", "2000-00-01", "2000-13-01",
  "2000-01-00", "2000-04-31", "0000-01-01", "2000-1-01", "20000101",
  "2000-01-01T00:00:00Z", "2000-W01-1", "not a date", false, 0, {}, [],
])("does not normalize invalid or noncalendar birthdate %p", (birthdate) => {
  expect(isMinorAccount({ minor_status: "adult", birthdate })).toBe(true);
});

test("a leap-day birthday reaches adulthood on March 1 in a non-leap year", () => {
  jest.setSystemTime(new Date("2026-02-28T23:59:59Z"));
  expect(isMinorAccount({ birthdate: "2008-02-29" })).toBe(true);
  jest.setSystemTime(new Date("2026-03-01T00:00:00Z"));
  expect(isMinorAccount({ birthdate: "2008-02-29" })).toBe(false);
});

test("age restriction wins over payer capabilities while adult payer rules stay unchanged", () => {
  const payer = { role: "horse_owner", minor_status: "adult", billing_capabilities: { my_bills: true } };
  expect(isBillingPayer(payer)).toBe(true);
  expect(isBillingPayer({ ...payer, minor_status: "minor" })).toBe(false);
  expect(isBillingPayer({ ...payer, birthdate: "2011-10-01" })).toBe(false);
  expect(isBillingPayer({ ...payer, billing_capabilities: { my_bills: false } })).toBe(false);
  expect(isBillingPayer({ role: "parent" })).toBe(true);
  expect(isBillingPayer({ role: "groom" })).toBe(false);
});

test.each([{ minor_status: "minor" }, { minor_status: "adult", birthdate: "2011-10-01" }])("restricted staff navigation exposes no billing lane: %p", (age) => {
  const actor = { role: "barn_manager", barn_id: "synthetic-barn", ...age,
    billing_capabilities: { my_bills: true, manage_invoices: true, draft_invoices: true } };
  const paths = getRoleNavigation(actor).flatMap((group) => group.items).map((item) => item.to);
  expect(paths.filter((path) => path?.startsWith("/billing"))).toEqual([]);
});
