import { guardianAccessNoticeFor } from "./guardianAccessNotice";

// The product owner's wording of 26 December 2026, with the start date of the item being accepted.
test("the line carries the start date of what is being accepted", () => {
  expect(guardianAccessNoticeFor("2027-01-01")).toBe(
    "If you accept, you affirm financial independence from your parent/guardian, and you will be solely responsible for all billing matters as of 2027-01-01.");
});

test("with no start date the line ends without one", () => {
  expect(guardianAccessNoticeFor("")).toBe(
    "If you accept, you affirm financial independence from your parent/guardian, and you will be solely responsible for all billing matters.");
  expect(guardianAccessNoticeFor(undefined)).toBe(guardianAccessNoticeFor(""));
});
