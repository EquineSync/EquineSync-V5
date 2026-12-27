import { guardianAccessNoticeFor } from "./guardianAccessNotice";

// The words approved on 27 December 2026 (#2367, 8113098092), with the start date of the item being accepted. The
// oversight sentence holds for a parent/guardian who pays nothing here, at this barn, as rider_billing.guardian_stops
// decides there. Without a start date (both request models require one), the first sentence ends without one.
test("the line carries the start date of what is being accepted", () => {
  expect(guardianAccessNoticeFor("2027-01-01")).toBe(
    "If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself as of 2027-01-01. A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.");
});

test("with no start date the line ends without one", () => {
  expect(guardianAccessNoticeFor("")).toBe(
    "If you accept, you affirm financial independence from your parent/guardian, and you will be responsible for paying this yourself. A parent/guardian who pays nothing for you here will no longer oversee your account at this barn.");
  expect(guardianAccessNoticeFor(undefined)).toBe(guardianAccessNoticeFor(""));
});
