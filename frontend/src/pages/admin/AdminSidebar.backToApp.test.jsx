// 13 Oct 2026: "Back to EquineSync" from the portal must land in a barn, not
// bounce back to the portal through the platform-admin landing precedence.
import { activeBarn } from "../../lib/api";
import { chooseBarnBeforeLeaving } from "./AdminSidebar";

afterEach(() => activeBarn.clear());

test("leaving the portal records the home barn as the chosen barn", () => {
  const founder = { id: "u", barn_id: "barn-home", barns: [
    { barn_id: "barn-home", home: true, active: true, role: "admin" },
    { barn_id: "acct_owner_x", home: false, active: false, role: "horse_owner" },
  ] };
  chooseBarnBeforeLeaving(founder);
  expect(activeBarn.get()).toBe("barn-home");
});

test("an earlier choice from the switcher is kept", () => {
  activeBarn.set("acct_owner_x");
  chooseBarnBeforeLeaving({ id: "u", barn_id: "barn-home", barns: [] });
  expect(activeBarn.get()).toBe("acct_owner_x");
});

test("a platform admin with no barn at all records nothing", () => {
  chooseBarnBeforeLeaving({ id: "u", platform_role: "platform_admin" });
  expect(activeBarn.get()).toBeNull();
});
