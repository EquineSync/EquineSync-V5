import { ageInYears, selfSignupRefusal, TEEN_REFUSAL, CHILD_REFUSAL } from "./signupBirthdate";

const today = new Date(2026, 10, 9);   // 9 Nov 2026, passed in: never the real clock

test("whole years, counting the birthday itself", () => {
  expect(ageInYears("2008-11-09", today)).toBe(18);
  expect(ageInYears("2008-11-10", today)).toBe(17);
  expect(ageInYears("2013-11-09", today)).toBe(13);
  expect(ageInYears("2013-11-10", today)).toBe(12);
});

test("not a real past date is no age", () => {
  for (const value of ["", "2011-02-30", "2027-01-01", "11/09/2008", null]) expect(ageInYears(value, today)).toBeNull();
});

test("the refusal follows the founder's 6 Sep rule", () => {
  expect(selfSignupRefusal("2008-11-09", today)).toBeNull();
  expect(selfSignupRefusal("2008-11-10", today)).toBe(TEEN_REFUSAL);
  expect(selfSignupRefusal("2013-11-09", today)).toBe(TEEN_REFUSAL);
  expect(selfSignupRefusal("2013-11-10", today)).toBe(CHILD_REFUSAL);
  expect(selfSignupRefusal("", today)).toBeNull();
});
