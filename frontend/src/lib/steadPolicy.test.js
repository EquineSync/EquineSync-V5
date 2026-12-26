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

test("only the three approved surfaces, and only in a successfully loaded state", () => {
  expect(STEAD_SURFACES).toEqual(["onboarding_completion", "dashboard_empty_state", "chat_button"]);
  expect(steadAllowed(ok("onboarding_completion"), ON)).toBe(true);
  expect(steadAllowed(ok("dashboard_empty_state"), ON)).toBe(true);
  expect(steadAllowed({ surface: "chat_button", route: "/horses", state: { loaded: true } }, ON)).toBe(true);
  expect(steadAllowed({ surface: "chat_button", route: "/horses", state: {} }, ON)).toBe(false);
  expect(steadAllowed({ surface: "chat_button", route: "/medications", state: { loaded: true } }, ON)).toBe(false);
  expect(steadAllowed({ surface: "chat_button", route: "/horses", state: { loaded: true, unsentWrites: 1 } }, ON)).toBe(false);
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

// FF-47-R001: unknown is not zero. Only a plain empty value allows Stead.
test.each([
  ["NaN", NaN], ["negative", -1], ["infinity", Infinity], ["object", {}], ["object count", { count: 0 }],
])("an unknown %s value for a denied key refuses Stead", (_name, value) => {
  expect(steadAllowed(ok("dashboard_empty_state", { warning: value }), ON)).toBe(false);
  expect(steadAllowed(ok("onboarding_completion", { unsentWrites: value }), ON)).toBe(false);
});

test("null and undefined stay empty, as before", () => {
  expect(steadAllowed(ok("dashboard_empty_state", { warning: null, heldWrites: undefined }), ON)).toBe(true);
});

// FF-47-R005: serious and conflicting contexts are named state, so an
// embedding page on an allowed route can still refuse Stead.
test("the state denylist names stale, conflict, held writes and every serious context", () => {
  for (const must of ["stale", "conflict", "conflicts", "heldWrites", "incident", "injury", "medication",
    "safeguarding", "paymentApproval", "signature", "security", "outage", "degraded", "failedWrite"]) {
    expect(DENIED_STATE_KEYS).toContain(must);
    expect(steadAllowed(ok("dashboard_empty_state", { [must]: true }), ON)).toBe(false);
  }
});

test("the launch wave needs both switches, the native shell and the start path", () => {
  const { steadLaunchWaveAllowed, STEAD_LAUNCH_WAVE_FLAG, LAUNCH_WAVE_START_PATHS } = require("./steadPolicy");
  const both = { ...ON, [STEAD_LAUNCH_WAVE_FLAG]: "true" };
  expect(STEAD_LAUNCH_WAVE_FLAG).toBe("REACT_APP_ENABLE_STEAD_LAUNCH_WAVE");
  expect(LAUNCH_WAVE_START_PATHS).toEqual(["/"]);
  expect(steadLaunchWaveAllowed({ native: true, initialPath: "/" }, both)).toBe(true);
  expect(steadLaunchWaveAllowed({ native: true, initialPath: "/" }, ON)).toBe(false);
  expect(steadLaunchWaveAllowed({ native: true, initialPath: "/" }, { [STEAD_LAUNCH_WAVE_FLAG]: "true" })).toBe(false);
  expect(steadLaunchWaveAllowed({ native: true, initialPath: "/" }, { ...both, [STEAD_LAUNCH_WAVE_FLAG]: "1" })).toBe(false);
  expect(steadLaunchWaveAllowed({ native: false, initialPath: "/" }, both)).toBe(false);
  expect(steadLaunchWaveAllowed({ initialPath: "/" }, both)).toBe(false);
  for (const path of ["/login", "/medications", "/dashboard", "", undefined]) {
    expect(steadLaunchWaveAllowed({ native: true, initialPath: path }, both)).toBe(false);
  }
  expect(steadLaunchWaveAllowed(undefined, both)).toBe(false);
});
