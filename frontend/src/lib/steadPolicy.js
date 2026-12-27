// EquineSync Stead policy (FD-2026-09-20-09, answers FD-2026-09-20-29).
//
// The only place the Stead flag is read, and the only function that may say
// whether the decorative badge is allowed on a surface. Default deny: the
// caller must name an approved surface and assert a successfully loaded,
// non-error state; any denied route or any pending warning, loading, offline,
// permission-denied, failed-write or degraded state refuses it. Stead is
// never readiness evidence and never carries product meaning.

export const STEAD_FLAG = "REACT_APP_ENABLE_STEAD";

// "chat_button": the face on the in-app AI assistant's chat button (components/assistant/ChatButton.jsx), where
// the button carries the label and the action and the face stays decorative; refused, the button shows its label.
export const STEAD_SURFACES = Object.freeze(["onboarding_completion", "dashboard_empty_state", "chat_button"]);

// Route prefixes Stead may never render on (the hard constraints: medication,
// injury or incident, safeguarding or minor or guardian, payment approval,
// security, legal or document signature, outage or degraded).
export const DENIED_ROUTE_PREFIXES = Object.freeze([
  "/medication", "/injur", "/incident", "/safeguarding", "/minor", "/guardian", "/students",
  "/billing", "/payment", "/invoice", "/checkout", "/payout",
  "/security", "/legal", "/privacy", "/terms", "/document", "/sign", "/waiver",
  "/admin", "/status", "/outage", "/login", "/reset", "/verify",
]);

// State keys that refuse Stead when truthy, any number other than zero, a
// non-empty list, or any other value that is not plainly empty. The serious
// contexts are named as state too (FF-47-R005), so a page that embeds an
// approved surface cannot show Stead beside them even when its route is
// allowed: stale or conflicting data, held writes, an open incident or
// injury, medication, safeguarding, payment approval, signature or security.
export const DENIED_STATE_KEYS = Object.freeze([
  "loading", "error", "offline", "permissionDenied", "apiFailure", "failedWrite",
  "unsentWrites", "pending", "warning", "warnings", "degraded", "outage",
  "stale", "conflict", "conflicts", "heldWrites", "incident", "injury", "medication",
  "safeguarding", "paymentApproval", "signature", "security",
]);

export function steadEnabled(env = process.env) {
  return String((env && env[STEAD_FLAG]) || "").trim().toLowerCase() === "true";
}

// Unknown is not zero (FF-47-R001): NaN, a negative or infinite count, or an
// unexpected object refuses Stead like a positive count does.
function truthyState(value) {
  if (value === true) return true;
  if (typeof value === "number") return value !== 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "string") return value.trim() !== "";
  if (value !== null && typeof value === "object") return true;
  return false;
}

export function routeDenied(route) {
  const path = String(route || "").toLowerCase();
  return DENIED_ROUTE_PREFIXES.some((prefix) => path === prefix || path.startsWith(prefix));
}

// The launch wave (founder answer, 8 Nov 2026: "Yes, once a day"): the
// four-pose wave plays once as the app's first screen after the still launch
// screen. It has its own switch, off by default, on top of the Stead switch.
// It is never a route surface: it plays over the app while the app loads, only
// inside the native shell, and only when the web view starts at the shell's
// start path. Any other first path is a link into the app or a reload
// somewhere in it, and gets no wave. The once-a-day cap lives in the component.
// The denied routes and denied state keys do not apply: the wave plays before
// any screen or data has loaded, so there is nothing to classify yet. That is
// an exception to NAV-REQ-017 (unknown classification means suppression)
// for this one surface, approved by the founder on 9 Nov 2026 (item 14e); it
// covers the app for at most about 1.3 s and ends at once on a tap or a
// notification open.
export const STEAD_LAUNCH_WAVE_FLAG = "REACT_APP_ENABLE_STEAD_LAUNCH_WAVE";
export const LAUNCH_WAVE_START_PATHS = Object.freeze(["/"]);

export function steadLaunchWaveAllowed({ native, initialPath } = {}, env = process.env) {
  if (!steadEnabled(env)) return false;
  if (String((env && env[STEAD_LAUNCH_WAVE_FLAG]) || "").trim().toLowerCase() !== "true") return false;
  if (native !== true) return false;
  return LAUNCH_WAVE_START_PATHS.includes(String(initialPath || ""));
}

export function steadAllowed({ surface, route, state } = {}, env = process.env) {
  if (!steadEnabled(env)) return false;
  if (!STEAD_SURFACES.includes(surface)) return false;
  if (routeDenied(route)) return false;
  const s = state || {};
  if (s.loaded !== true) return false;
  return !DENIED_STATE_KEYS.some((key) => truthyState(s[key]));
}
