// FF-02-R005 (a), the page's mirror: when /auth/me's own read of the memberships answers none, a request in another
// barn still lists the home barn and the barn stood in (routes/auth.py _with_standing_barns), so the page judges
// "a rider account with no age" on the person's own role, as the server does. Before, `barns` was left out and the
// page read the role of the barn they stand in. This is that response's shape: the home barn's name may be missing.
import { riderAgeUnknown } from "./billingAccess";
import { getRoleNavigation } from "./roleNavigation";
import { eligibleBarnContexts } from "../components/BarnSwitcher";

const listedAfterAFailedRead = (home, here, extra = {}) => ({
  role: here, barn_id: "b2", barn_name: "Other Barn",
  barns: [{ barn_id: "b1", role: home, home: true, name: null, active: false },
          { barn_id: "b2", role: here, home: false, name: "Other Barn", active: true }],
  ...extra,
});
const membership = (user) => getRoleNavigation(user).flatMap((g) => g.items).filter((i) => i.to === "/billing/subscription");

test("a rider with no age, standing where they own a horse, is a rider with no age after a failed read", () => {
  expect(riderAgeUnknown(listedAfterAFailedRead("rider", "horse_owner"))).toBe(true);
  expect(riderAgeUnknown(listedAfterAFailedRead("horse_owner", "rider"))).toBe(false);
});

test("My Membership follows the home role after a failed read", () => {
  expect(membership(listedAfterAFailedRead("trainer", "rider"))).toHaveLength(1);
  expect(membership(listedAfterAFailedRead("rider", "trainer"))).toHaveLength(0);
});

test("the barn switcher still offers the way home", () => {
  expect(eligibleBarnContexts(listedAfterAFailedRead("rider", "horse_owner")).map((b) => [b.barn_id, b.home]))
    .toEqual([["b1", true], ["b2", false]]);
});
