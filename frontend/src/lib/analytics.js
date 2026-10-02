// PostHog product analytics under the founder's PostHog directive (2 Oct 2026):
// development and staging only, a fixed event allowlist, no autocapture, no
// session replay, no person profiles, no EquineSync content in any property.
//
// Off unless every gate passes: a project key, REACT_APP_POSTHOG_ENVIRONMENT
// of "development" or "staging", a host on the non-production allowlist, and
// not inside the native shell. Production enablement is a separate founder
// approval and needs a code change here, not only an environment value.
// posthog-js is imported lazily, so a build with analytics off never loads it.
import { isNativeShell } from "./nativeShell";

const key = process.env.REACT_APP_POSTHOG_KEY;
const apiHost = process.env.REACT_APP_POSTHOG_HOST || "https://us.i.posthog.com";
const environment = process.env.REACT_APP_POSTHOG_ENVIRONMENT || "";
const release = process.env.REACT_APP_SENTRY_RELEASE || "";

export const ALLOWED_ENVIRONMENTS = ["development", "staging"];

// Hosts that may send. Production (equine-sync.com, www., app., the
// equine-sync-v5.vercel.app production alias) is absent, so a key set on the
// wrong Vercel environment still sends nothing.
const ALLOWED_HOSTS = [
  /^localhost$/,
  /^127\.0\.0\.1$/,
  /^staging\.equine-sync\.com$/,
  /^equine-sync-v5-[a-z0-9-]+-equine-sync\.vercel\.app$/,
];

export const EVENTS = Object.freeze({
  APP_LOADED: "app_loaded",
  PAGE_VIEWED: "page_viewed",
  LOGIN_STARTED: "login_started",
  LOGIN_SUCCEEDED: "login_succeeded",
  LOGIN_FAILED: "login_failed",
  ROLE_LANDING_VIEWED: "role_landing_viewed",
  DASHBOARD_VIEWED: "dashboard_viewed",
  HORSE_LEDGER_VIEWED: "horse_ledger_viewed",
  ERROR_BOUNDARY_SHOWN: "error_boundary_shown",
  API_HEALTH_OBSERVED: "api_health_observed",
  LOGOUT_CLICKED: "logout_clicked",
});

// PostHog's own feature-flag event stands in for "feature flag evaluated".
const ALLOWED_EVENTS = new Set([...Object.values(EVENTS), "$feature_flag_called"]);

// Every property key that may leave the browser. Anything else is dropped.
const ALLOWED_PROPERTIES = new Set([
  // ours
  "environment", "app_version", "release_channel", "build_id", "role_type",
  "account_type", "route", "dashboard", "flag_name", "flag_value",
  "failure_status", "error_kind", "health_state",
  // PostHog plumbing (no content)
  "token", "distinct_id", "$lib", "$lib_version", "$insert_id", "$time",
  "$session_id", "$window_id", "$device_id", "$process_person_profile",
  "$is_identified", "$browser", "$browser_version", "$os", "$os_version",
  "$device_type", "$screen_height", "$screen_width", "$viewport_height",
  "$viewport_width", "$host", "$current_url", "$pathname",
  "$feature_flag", "$feature_flag_response",
  // tells PostHog not to add city, postcode or coordinates server-side
  "$geoip_disable",
]);

// A path segment that names a record becomes ":id". Query string and hash are
// never kept: reset, verify and invite links carry one-time tokens there.
const ID_SEGMENT = /^(?=.*\d)[A-Za-z0-9_-]{6,}$|^\d+$/;

export const routeTemplate = (pathname = "/") => {
  const clean = String(pathname).split(/[?#]/)[0] || "/";
  const segments = clean.split("/").filter(Boolean).map((s) => (ID_SEGMENT.test(s) ? ":id" : s));
  return `/${segments.join("/")}`;
};

export const hostAllowed = (hostname) => ALLOWED_HOSTS.some((pattern) => pattern.test(hostname || ""));

export const analyticsConfigured = () =>
  Boolean(key) &&
  ALLOWED_ENVIRONMENTS.includes(environment) &&
  typeof window !== "undefined" &&
  hostAllowed(window.location?.hostname) &&
  !isNativeShell();

export const sanitizeEvent = (event) => {
  if (!event || !ALLOWED_EVENTS.has(event.event)) return null;
  const properties = {};
  Object.entries(event.properties || {}).forEach(([name, value]) => {
    if (ALLOWED_PROPERTIES.has(name)) properties[name] = value;
  });
  if ("$current_url" in properties || "$pathname" in properties) {
    const template = routeTemplate(event.properties?.$pathname || window.location?.pathname);
    properties.$pathname = template;
    properties.$current_url = `${window.location?.origin || ""}${template}`;
  }
  // No person profile, no referrer, no initial URL.
  const { $set, $set_once, $unset, ...rest } = event;
  return { ...rest, properties };
};

let client = null;
let loading = null;
const pending = [];

const send = (name, properties) => {
  if (!ALLOWED_EVENTS.has(name)) return;
  if (client) client.capture(name, properties);
  else if (loading && pending.length < 50) pending.push([name, properties]);
};

export const initAnalytics = () => {
  if (loading || !analyticsConfigured()) return loading;
  loading = import("posthog-js")
    .then(({ default: posthog }) => {
      posthog.init(key, {
        api_host: apiHost,
        autocapture: false,
        capture_pageview: false,
        capture_pageleave: false,
        capture_dead_clicks: false,
        capture_exceptions: false,
        capture_performance: false,
        rageclick: false,
        enable_heatmaps: false,
        disable_session_recording: true,
        disable_surveys: true,
        disable_product_tours: true,
        disable_web_experiments: true,
        disable_external_dependency_loading: true,
        mask_all_text: true,
        mask_all_element_attributes: true,
        save_referrer: false,
        person_profiles: "identified_only",
        persistence: "localStorage",
        before_send: sanitizeEvent,
      });
      posthog.register({
        environment,
        release_channel: environment,
        app_version: release || "unversioned",
        build_id: release || "unversioned",
        $geoip_disable: true,
      });
      client = posthog;
      pending.splice(0).forEach(([name, properties]) => client.capture(name, properties));
      client.capture(EVENTS.APP_LOADED);
      return client;
    })
    .catch(() => {
      client = null;
      pending.length = 0;
      return null;
    });
  return loading;
};

export const track = (name, properties = {}) => send(name, properties);

export const trackPage = (pathname) => {
  const route = routeTemplate(pathname);
  send(EVENTS.PAGE_VIEWED, { route });
  return route;
};

// Role type only; the account id is never sent and identify() is never called.
export const setRoleContext = (role) => {
  if (!client) return;
  if (role) {
    client.register({ role_type: role });
    client.setPersonPropertiesForFlags({ role_type: role }, false);
  } else {
    client.unregister("role_type");
  }
};

export const resetAnalytics = () => {
  if (client) client.reset();
};

// Feature flags are for pilot-gated behaviour only (directive); a flag outside
// the pilot_ namespace, or any flag while analytics is off, reads as off.
export const pilotFlagEnabled = (name) => {
  if (!client || !/^pilot_[a-z0-9_]+$/.test(name || "")) return false;
  return client.isFeatureEnabled(name) === true;
};
