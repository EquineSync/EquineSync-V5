import { reactRootErrorHandler } from "@/monitoring";
import { EVENTS, initAnalytics, track } from "@/lib/analytics";
import React from "react";
import ReactDOM from "react-dom/client";
import "@/index.css";
import App from "@/App";
import { pinShellViewport } from "@/native/shellViewport";
import { followBootScreenForSystemBars } from "@/native/systemBars";

initAnalytics();
// Inside the Capacitor shell: no auto-zoom on input focus (G4, 13 Oct 2026).
pinShellViewport();
// Inside the Capacitor shell: light bar icons through the boot screen, then dark icons where the page draws under the bars (9 Nov 2026).
followBootScreenForSystemBars();

// The error's message and stack stay with Sentry; analytics records only that
// an error screen was shown.
const withAnalytics = (errorKind) => (error, info) => {
  track(EVENTS.ERROR_BOUNDARY_SHOWN, { error_kind: errorKind });
  if (reactRootErrorHandler) reactRootErrorHandler(error, info);
  else console.error(error); // React's own default when no handler is given
};

const rootOptions = {
  onUncaughtError: withAnalytics("uncaught"),
  onCaughtError: withAnalytics("caught"),
  ...(reactRootErrorHandler ? { onRecoverableError: reactRootErrorHandler } : {}),
};

const root = ReactDOM.createRoot(document.getElementById("root"), rootOptions);
root.render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
