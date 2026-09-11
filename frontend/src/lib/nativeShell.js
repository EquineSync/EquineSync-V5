// FD-2026-09-11-02 — the Capacitor shell is the single shipping app.
// These helpers let the web app know when it is running inside that shell
// so it can register push, report native crashes, and keep the store-review
// posture (FD-2026-09-09-13: web Stripe only, no purchase call to action in
// the shell). They read the Capacitor bridge the shell injects and are safe
// in a plain browser.

export const isNativeShell = () => {
  try {
    const cap = typeof window !== "undefined" ? window.Capacitor : null;
    return Boolean(cap && typeof cap.isNativePlatform === "function" && cap.isNativePlatform());
  } catch {
    return false;
  }
};

export const nativePlatform = () => {
  try {
    const cap = typeof window !== "undefined" ? window.Capacitor : null;
    const platform = cap && typeof cap.getPlatform === "function" ? cap.getPlatform() : "web";
    return platform === "ios" || platform === "android" ? platform : "web";
  } catch {
    return "web";
  }
};

// Copy shown where the web app offers a purchase, upgrade, or Stripe portal
// action. Neutral by design: no link, no instruction to buy elsewhere.
export const NATIVE_BILLING_NOTE = "Subscription changes are not available in the app.";
