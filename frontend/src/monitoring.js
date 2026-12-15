import { CALLBACK_PATH } from "./lib/googleCalendarReturn";
import * as Sentry from "@sentry/react";
import * as SentryCapacitor from "@sentry/capacitor";
import { isNativeShell, nativePlatform } from "./lib/nativeShell";
import { PROOF_MESSAGES, cleanBreadcrumb, cleanEvent, cleanSpan, emptyEvent, safely } from "./lib/monitoringContent";

const dsn = process.env.REACT_APP_SENTRY_DSN;
const environment = process.env.REACT_APP_SENTRY_ENVIRONMENT || process.env.NODE_ENV || "production";
const release = process.env.REACT_APP_SENTRY_RELEASE;
const apiUrl = process.env.REACT_APP_BACKEND_URL;

// The browser performance entry still holds the original navigation URL after history.replaceState.
export const sentryEnabled = Boolean(dsn) && globalThis.location?.pathname !== CALLBACK_PATH;
export const sentryProofEnabled = process.env.REACT_APP_SENTRY_PROOF_ENABLED === "true";

// Calendar import requests and errors can contain a provider credential or a private calendar file.
const googleSignInRequest = value => typeof value === "string" && (
  value.includes("/auth/google/") || value.includes("accounts.google.com")
);
const privateRequest = value => googleSignInRequest(value) || (typeof value === "string" && (value.includes("/calendar-import/") || value.includes("/calendar-sync/google/")));

// Every report passes lib/monitoringContent.js, which keeps what failed and where and nothing a person wrote. The
// requests above are dropped whole.
const nothing = () => null;
// A page's timings reach keepEvent already cleaned by keepSpan, so an address on another host is only its host there.
const keepEvent = safely((event, hint) => {
  if ([event.request?.url, event.transaction, hint?.originalException?.config?.url].some(privateRequest)) return null;
  if (event.spans) event.spans = event.spans.filter(span =>
    ![span.description, span.data?.url, span.data?.["url.full"]].some(privateRequest));
  return cleanEvent(event);
}, nothing);
const keepBreadcrumb = safely((crumb) => (privateRequest(crumb?.data?.url) ? null : cleanBreadcrumb(crumb)), nothing);
// The SDK sends the span it was given when this hook answers null, so a failure keeps only the span's ids and times.
const keepSpan = safely(cleanSpan, (span) => ({
  trace_id: span?.trace_id, span_id: span?.span_id, parent_span_id: span?.parent_span_id,
  start_timestamp: span?.start_timestamp, timestamp: span?.timestamp, data: {},
}));
// The report the SDK makes about its own failure skips beforeSend and every event processor. This is the last point
// every event passes before it is packed; nothing can be stopped here, so a failure leaves only the event's id.
const recordContentIntegration = () => ({
  name: "RecordContent",
  setup: (client) => {
    client.on("beforeSendEvent", safely(cleanEvent, emptyEvent));
    // The trace header, which our API also gets, can carry a timing's name, and some are named after an element's label.
    client.on("createDsc", (header) => { delete header.transaction; });
  },
});

// A recording shows the screen and lists the page addresses, and none of the rules above reach it. So recordings are
// off for every session and every error unless a build asks for a rate, which needs its own privacy review first.
// Without a rate the recorder is not loaded at all.
const replayRates = {
  replaysSessionSampleRate: Number(process.env.REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE || 0),
  replaysOnErrorSampleRate: Number(process.env.REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE || 0),
};
const replayIntegrations = () => (Object.values(replayRates).some((rate) => rate > 0) ? [
  Sentry.replayIntegration({
    maskAllText: true,
    blockAllMedia: true,
    // Replay network and resource entries are independent of tracing and breadcrumbs.
    beforeAddRecordingEvent: event => googleSignInRequest(event.data?.payload?.description) ? null : event,
  }),
] : []);

const sampleTrace = (context) => {
  const name = context?.name || "";
  if (name.includes("/health")) return 0;
  if (name.includes("/billing") || name.includes("/subscription") || name.includes("/checkout")) return 1.0;
  return Number(process.env.REACT_APP_SENTRY_TRACES_SAMPLE_RATE || 0.2);
};

// FD-2026-09-11-02: inside the Capacitor shell the Sentry Capacitor SDK wraps the React SDK; in a plain browser the
// React SDK starts alone. The phone's own reporter stays off: it sends crash text, native button and screen titles and
// native requests itself, and no rule in this file reaches it. The plugin turns it on when enableNative is missing.
const initSentry = (config) => (isNativeShell()
  ? SentryCapacitor.init({ ...config, enableNative: false }, Sentry.init) : Sentry.init(config));

if (sentryEnabled) {
  initSentry({
    dsn,
    environment,
    release,
    sendDefaultPii: false,
    integrations: [
      Sentry.browserTracingIntegration(),
      ...replayIntegrations(),
      recordContentIntegration(),
    ],
    tracesSampler: sampleTrace,
    tracePropagationTargets: [
      "localhost",
      /^https:\/\/api\.equine-sync\.com\/api/,
      ...(apiUrl ? [apiUrl] : []),
    ],
    ...replayRates,
    beforeSend: keepEvent,
    beforeSendTransaction: keepEvent,
    beforeBreadcrumb: keepBreadcrumb,
    beforeSendSpan: keepSpan,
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
    Sentry.captureMessage(native ? PROOF_MESSAGES.native : PROOF_MESSAGES.web);
  });

  return { sent: true, proofHash: safeProofHash };
};
