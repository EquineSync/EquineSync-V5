import * as Sentry from "@sentry/react";
import * as SentryCapacitor from "@sentry/capacitor";
import { isNativeShell, nativePlatform } from "./lib/nativeShell";

const dsn = process.env.REACT_APP_SENTRY_DSN;
const environment = process.env.REACT_APP_SENTRY_ENVIRONMENT || process.env.NODE_ENV || "production";
const release = process.env.REACT_APP_SENTRY_RELEASE;
const apiUrl = process.env.REACT_APP_BACKEND_URL;

export const sentryEnabled = Boolean(dsn);
export const sentryProofEnabled = process.env.REACT_APP_SENTRY_PROOF_ENABLED === "true";

const sensitiveKeyPattern = /(authorization|cookie|password|token|secret|api[_-]?key|stripe|docusign|storage)/i;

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
    beforeSend(event) {
      event.extra = scrub(event.extra || {});
      event.contexts = scrub(event.contexts || {});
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
