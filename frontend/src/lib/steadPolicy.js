// EquineSync Stead policy (FD-2026-09-20-09, answers FD-2026-09-20-29).
//
// The only place the Stead flag is read, and the only function that may say
// whether the decorative badge is allowed on a surface. Default deny: the
// caller must name an approved surface and assert a successfully loaded,
// non-error state; any denied route or any pending warning, loading, offline,
// permission-denied, failed-write or degraded state refuses it. Stead is
// never readiness evidence and never carries product meaning.

export const STEAD_FLAG = "REACT_APP_ENABLE_STEAD";

export const STEAD_SURFACES = Object.freeze(["onboarding_completion", "dashboard_empty_state"]);

// Route prefixes Stead may never render on (the hard constraints: medication,
// injury or incident, safeguarding or minor or guardian, payment approval,
// security, legal or document signature, outage or degraded).
export const DENIED_ROUTE_PREFIXES = Object.freeze([
  "/medication", "/injur", "/incident", "/safeguarding", "/minor", "/guardian", "/students",
  "/billing", "/payment", "/invoice", "/checkout", "/payout",
  "/security", "/legal", "/privacy", "/terms", "/document", "/sign", "/waiver",
  "/admin", "/status", "/outage", "/login", "/reset", "/verify",
]);

// State keys that refuse Stead when truthy, a positive number, or a non-empty list.
export const DENIED_STATE_KEYS = Object.freeze([
  "loading", "error", "offline", "permissionDenied", "apiFailure", "failedWrite",
  "unsentWrites", "pending", "warning", "warnings", "degraded", "outage",
]);

export function steadEnabled(env = process.env) {
  return String((env && env[STEAD_FLAG]) || "").trim().toLowerCase() === "true";
}

function truthyState(value) {
  if (value === true) return true;
  if (typeof value === "number") return value > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "string") return value.trim() !== "";
  return false;
}

export function routeDenied(route) {
  const path = String(route || "").toLowerCase();
  return DENIED_ROUTE_PREFIXES.some((prefix) => path === prefix || path.startsWith(prefix));
}

export function steadAllowed({ surface, route, state } = {}, env = process.env) {
  if (!steadEnabled(env)) return false;
  if (!STEAD_SURFACES.includes(surface)) return false;
  if (routeDenied(route)) return false;
  const s = state || {};
  if (s.loaded !== true) return false;
  return !DENIED_STATE_KEYS.some((key) => truthyState(s[key]));
}
