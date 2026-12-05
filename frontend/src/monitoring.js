import { CALLBACK_PATH } from "./lib/googleCalendarReturn";
import * as Sentry from "@sentry/react";
import * as SentryCapacitor from "@sentry/capacitor";
import { isNativeShell, nativePlatform } from "./lib/nativeShell";

const dsn = process.env.REACT_APP_SENTRY_DSN;
const environment = process.env.REACT_APP_SENTRY_ENVIRONMENT || process.env.NODE_ENV || "production";
const release = process.env.REACT_APP_SENTRY_RELEASE;
const apiUrl = process.env.REACT_APP_BACKEND_URL;

// The browser performance entry still holds the original navigation URL after history.replaceState.
export const sentryEnabled = Boolean(dsn) && globalThis.location?.pathname !== CALLBACK_PATH;
export const sentryProofEnabled = process.env.REACT_APP_SENTRY_PROOF_ENABLED === "true";

const sensitiveKeyPattern = /(authorization|cookie|credential|nonce|password|token|secret|api[_-]?key|stripe|docusign|storage)/i;

const scrub = (value) => {
  if (Array.isArray(value)) return value.map(scrub);
  if (!value || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value).map(([key, inner]) => [
      key,
      sensitiveKeyPattern.test(key) ? "[Filtered]" : scrub(inner),
    ]),
  );
};

// FF-05-R009: the Gmail sign-in callback carries a one-time code and state in its
// address; they never leave in events, breadcrumbs or transactions.
export const redactOAuthUrl = (value) => (typeof value === "string" && (value.includes("/inbox/gmail/callback") || value.includes("/calendar-sync/google/callback") || value.startsWith("https://accounts.google.com/o/oauth2/"))
  ? value.split("?")[0] : value);
// Calendar import requests and errors can contain a provider credential or a private calendar file.
const googleSignInRequest = value => typeof value === "string" && (
  value.includes("/auth/google/") || value.includes("accounts.google.com/gsi/")
);
const privateRequest = value => googleSignInRequest(value) || (typeof value === "string" && (value.includes("/calendar-import/") || value.includes("/calendar-sync/google/")));
const redactCrumb = (crumb) => {
  if (privateRequest(crumb?.data?.url)) return null;
  if (crumb?.data) {
    ["from", "to", "url"].forEach((key) => { if (key in crumb.data) crumb.data[key] = redactOAuthUrl(crumb.data[key]); });
  }
  return crumb;
};

const sampleTrace = (context) => {
  const name = context?.name || "";
  if (name.includes("/health")) return 0;
  if (name.includes("/billing") || name.includes("/subscription") || name.includes("/checkout")) return 1.0;
  return Number(process.env.REACT_APP_SENTRY_TRACES_SAMPLE_RATE || 0.2);
};

// FD-2026-09-11-02: inside the Capacitor shell the Sentry Capacitor SDK wraps
// the React SDK so native crashes (iOS and Android) reach the same project
// as the web errors; in a plain browser the React SDK initialises alone.
const initSentry = (config) => (isNativeShell() ? SentryCapacitor.init(config, Sentry.init) : Sentry.init(config));

if (sentryEnabled) {
  initSentry({
    dsn,
    environment,
    release,
    integrations: [
      Sentry.browserTracingIntegration(),
      Sentry.replayIntegration({
        maskAllText: true,
        blockAllMedia: true,
        // Replay network and resource entries are independent of tracing and breadcrumbs.
        beforeAddRecordingEvent: event => googleSignInRequest(event.data?.payload?.description) ? null : event,
      }),
    ],
    tracesSampler: sampleTrace,
    tracePropagationTargets: [
      "localhost",
      /^https:\/\/api\.equine-sync\.com\/api/,
      ...(apiUrl ? [apiUrl] : []),
    ],
    replaysSessionSampleRate: Number(process.env.REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE || 0),
    replaysOnErrorSampleRate: Number(process.env.REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE || 1.0),
    beforeSend(event, hint) {
      if (privateRequest(event.request?.url) || privateRequest(hint?.originalException?.config?.url)) return null;
      event.extra = scrub(event.extra || {});
      event.contexts = scrub(event.contexts || {});
      if (event.request?.url) event.request.url = redactOAuthUrl(event.request.url);
      if (event.breadcrumbs) event.breadcrumbs = event.breadcrumbs.map(redactCrumb).filter(Boolean);
      return event;
    },
    beforeBreadcrumb: redactCrumb,
    beforeSendTransaction(event) {
      if (privateRequest(event.request?.url) || privateRequest(event.transaction)) return null;
      if (event.spans) event.spans = event.spans.filter(span =>
        ![span.description, span.data?.url, span.data?.["url.full"]].some(privateRequest));
      if (event.request?.url) event.request.url = redactOAuthUrl(event.request.url);
      return event;
    },
  });
  Sentry.setTag("service", isNativeShell() ? "equinesync-shell" : "equinesync-web");
  if (isNativeShell()) Sentry.setTag("platform", nativePlatform());
}

export const reactRootErrorHandler = sentryEnabled ? Sentry.reactErrorHandler() : undefined;

export const captureWebMonitoringProof = ({ proofHash, triggeredBy = "platform-admin" } = {}) => {
  if (!sentryEnabled || !sentryProofEnabled) {
    return { sent: false, reason: sentryEnabled ? "proof_disabled" : "sentry_disabled" };
  }

  const safeProofHash = String(proofHash || "missing-proof-hash").slice(0, 64);

  const native = isNativeShell();
  Sentry.withScope((scope) => {
    scope.setTag("service", native ? "equinesync-shell" : "equinesync-web");
    scope.setTag("proof_hash", safeProofHash);
    scope.setTag("triggered_by", triggeredBy);
    if (native) scope.setTag("platform", nativePlatform());
    scope.setLevel("info");
    // The same proof the retired Expo harness sent, now from the shell.
    Sentry.captureMessage(native ? "EquineSync native Sentry proof event" : "EquineSync web Sentry proof event");
  });

  return { sent: true, proofHash: safeProofHash };
};
