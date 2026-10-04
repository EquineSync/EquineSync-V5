import { isPastDue } from "./invoices";

test("an invoice is past due from the day after its due date, in local time", () => {
  const inv = { status: "open", due_date: "2026-10-03" };
  expect(isPastDue(inv, new Date(2026, 9, 3, 21, 0))).toBe(false);   // the evening of the due date
  expect(isPastDue(inv, new Date(2026, 9, 3, 23, 59))).toBe(false);
  expect(isPastDue(inv, new Date(2026, 9, 4, 0, 1))).toBe(true);
  expect(isPastDue({ ...inv, status: "paid" }, new Date(2026, 9, 10))).toBe(false);
  expect(isPastDue({ status: "open", due_date: "2026-10-03T12:00:00Z" }, new Date(2026, 9, 4, 12))).toBe(true);
});
