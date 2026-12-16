// FD-2026-09-11-02 — the Capacitor shell is the single shipping app.
// These helpers let the web app know when it is running inside that shell
// so it can register push, label its error reports, and sell subscriptions
// through store billing (FD-2026-09-11-03: RevenueCat on both platforms,
// see native/storeBilling.js). They read the Capacitor bridge the shell
// injects and are safe in a plain browser.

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

// FD-2026-09-11-03: one account holds one active subscription from one
// source, and the source that sold it manages it. Inside the shell a
// subscription bought on the web shows this note instead of a purchase or
// portal action. Neutral by design: no link, no instruction to buy elsewhere,
// no mention of web pricing.
export const NATIVE_BILLING_NOTE = "This subscription is managed outside the app.";

// A balance left on a plan that ended: text only inside the shell, with no link,
// price, or route to paying it. Google Play bars leading users to another payment
// method, messaging included, and Apple allows it on the US storefront only (C102
// store-rules check, 4 Nov). Web links go by email.
export const NATIVE_BALANCE_NOTE = "Your account has a balance to settle.";

// Copy shown where a purchase would go but store billing is not available in
// this build (no SDK key, or the tier is not sold in the stores).
export const STORE_BILLING_UNAVAILABLE_NOTE = "In-app subscriptions are not available in this build.";

// On the web, a subscription bought inside the app is managed through the
// store that sold it; the Stripe portal never applies to it.
export const storeManagedNote = (manageThrough) =>
  `This subscription is managed through ${manageThrough || "the app store"}. Change or cancel it in your device's subscription settings.`;
