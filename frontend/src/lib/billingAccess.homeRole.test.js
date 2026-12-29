// FF-02-R005 (a): "a rider account with no age" is judged on the person's own role, as the server judges it
// (routes/adulthood.rider_age_missing), not on the role they hold in the barn they stand in. /auth/me names that own
// role on the home entry of `barns`, which it serves when the person has more than one barn.
import { riderAgeUnknown } from "./billingAccess";
import { getRoleNavigation } from "./roleNavigation";

const standing = (home, here, extra = {}) => ({
  role: here, barn_id: "b2",
  barns: [{ barn_id: "b1", role: home, home: true, active: false }, { barn_id: "b2", role: here, home: false, active: true }],
  ...extra,
});
const membership = (user) => getRoleNavigation(user).flatMap((g) => g.items).filter((i) => i.to === "/billing/subscription");

test("a rider with no age, standing where they own a horse, is a rider with no age", () => {
  expect(riderAgeUnknown(standing("rider", "horse_owner"))).toBe(true);
});

test("an owner with no age, standing where they ride, is not", () => {
  expect(riderAgeUnknown(standing("horse_owner", "rider"))).toBe(false);
});

test("with one barn, its role is the person's own", () => {
  expect(riderAgeUnknown({ role: "rider" })).toBe(true);
  expect(riderAgeUnknown({ role: "horse_owner" })).toBe(false);
});

test("an age on record settles it wherever they stand", () => {
  expect(riderAgeUnknown(standing("rider", "horse_owner", { birthdate: "1990-01-02" }))).toBe(false);
  expect(riderAgeUnknown(standing("rider", "horse_owner", { minor_status: "adult" }))).toBe(false);
});

test("My Membership follows the same rule: a trainer who rides elsewhere keeps it there, a rider who trains does not", () => {
  expect(membership(standing("trainer", "rider"))).toHaveLength(1);
  expect(membership(standing("rider", "trainer"))).toHaveLength(0);
});
