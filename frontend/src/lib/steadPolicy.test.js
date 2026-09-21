// Denylist tests before any surface (FD-2026-09-20-09 / -29): the policy
// helper is default-deny and refuses every denied surface and state.
import { steadAllowed, steadEnabled, routeDenied, DENIED_ROUTE_PREFIXES, DENIED_STATE_KEYS, STEAD_SURFACES } from "./steadPolicy";

const ON = { REACT_APP_ENABLE_STEAD: "true" };
const OFF = { REACT_APP_ENABLE_STEAD: "false" };
const ok = (surface, extra = {}) => ({ surface, route: surface === "dashboard_empty_state" ? "/" : "/onboarding", state: { loaded: true, ...extra } });

test("the flag is the only switch and it is off unless exactly true", () => {
  expect(steadEnabled({})).toBe(false);
  expect(steadEnabled(OFF)).toBe(false);
  expect(steadEnabled({ REACT_APP_ENABLE_STEAD: "1" })).toBe(false);
  expect(steadEnabled(ON)).toBe(true);
  expect(steadAllowed(ok("dashboard_empty_state"), OFF)).toBe(false);
});

test("only the two approved surfaces, and only in a successfully loaded state", () => {
  expect(STEAD_SURFACES).toEqual(["onboarding_completion", "dashboard_empty_state"]);
  expect(steadAllowed(ok("onboarding_completion"), ON)).toBe(true);
  expect(steadAllowed(ok("dashboard_empty_state"), ON)).toBe(true);
  expect(steadAllowed({ ...ok("dashboard_empty_state"), surface: "help_moment" }, ON)).toBe(false);
  expect(steadAllowed({ ...ok("dashboard_empty_state"), surface: "preference_confirmation" }, ON)).toBe(false);
  expect(steadAllowed({ surface: "dashboard_empty_state", route: "/", state: {} }, ON)).toBe(false); // loaded not asserted
  expect(steadAllowed({ surface: "dashboard_empty_state", route: "/" }, ON)).toBe(false);
});

test.each([
  "/medications", "/medication/123", "/injuries", "/injury/9", "/incidents", "/safeguarding", "/minors", "/guardian-dashboard",
  "/students/sp-1", "/billing", "/payments/approve", "/invoices/1", "/checkout", "/payouts",
  "/security", "/legal", "/privacy", "/terms", "/documents/sign", "/signatures", "/waivers",
  "/admin", "/admin/users", "/status", "/outage", "/login", "/reset-password", "/verify-email",
])("denied route %s never shows Stead", (route) => {
  expect(routeDenied(route)).toBe(true);
  expect(steadAllowed({ surface: "dashboard_empty_state", route, state: { loaded: true } }, ON)).toBe(false);
});

test.each(DENIED_STATE_KEYS)("a pending %s state refuses Stead", (key) => {
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: true }), ON)).toBe(false);
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: 1 }), ON)).toBe(false);
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: ["x"] }), ON)).toBe(false);
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: "yes" }), ON)).toBe(false);
  // the falsy forms of the same key do not
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: 0 }), ON)).toBe(true);
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: [] }), ON)).toBe(true);
  expect(steadAllowed(ok("dashboard_empty_state", { [key]: false }), ON)).toBe(true);
});

test("the denylists name every hard constraint", () => {
  for (const must of ["/medication", "/injur", "/incident", "/safeguarding", "/minor", "/guardian", "/payment", "/security", "/legal", "/document", "/sign", "/outage"]) {
    expect(DENIED_ROUTE_PREFIXES).toContain(must);
  }
  for (const must of ["loading", "error", "offline", "permissionDenied", "apiFailure", "failedWrite", "unsentWrites", "warning", "degraded", "outage"]) {
    expect(DENIED_STATE_KEYS).toContain(must);
  }
});
