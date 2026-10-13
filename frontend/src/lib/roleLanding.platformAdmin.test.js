// 13 Oct 2026: a platform admin who picks a barn in the switcher lands in
// that barn's role dashboard, not on the platform dashboard every time.
import { resolveDashboardPath, resolvePostLoginPath, DASHBOARD_PATHS } from "./roleLanding";
import { activeBarn } from "./api";

const founder = { id: "u-founder", role: "horse_owner", platform_role: "super_admin", workspace: "barn", role_intake_complete: true, intake_complete: true };

afterEach(() => activeBarn.clear());

test("with no barn chosen the platform admin lands on the platform dashboard", () => {
  expect(resolveDashboardPath(founder)).toBe(DASHBOARD_PATHS.platformAdmin);
  expect(resolvePostLoginPath(founder)).toBe(DASHBOARD_PATHS.platformAdmin);
});

test("once a barn is chosen the platform admin lands in that barn's role dashboard", () => {
  activeBarn.set("acct_owner_x");
  expect(resolveDashboardPath(founder)).toBe(DASHBOARD_PATHS.owner);
  expect(resolveDashboardPath({ ...founder, role: "admin" })).toBe(DASHBOARD_PATHS.facility);
});

test("a person without a platform role is unaffected either way", () => {
  const owner = { ...founder, platform_role: null };
  expect(resolveDashboardPath(owner)).toBe(DASHBOARD_PATHS.owner);
  activeBarn.set("barn-2");
  expect(resolveDashboardPath(owner)).toBe(DASHBOARD_PATHS.owner);
});
