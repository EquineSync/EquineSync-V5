// FD-2026-09-11-03 — store subscriptions inside the Capacitor shell through
// RevenueCat (Apple In-App Purchase on iOS, Google Play Billing on Android).
//
// Contract with the backend (docs/MOBILE_BUILD_RUNBOOK.md section 11):
// - the SDK is configured once per app run with the platform's public SDK
//   key, baked into the bundle at build time from the vault (never a secret
//   key, never committed);
// - the RevenueCat app user id is the EquineSync user id: logIn(user.id)
//   runs whenever a session is live and before any purchase, so the webhook
//   receiver (routes/store_subscriptions_webhook.py) can resolve the account;
// - one RevenueCat offering per priced tier, identifier = plan code, with one
//   package per cycle the stores sell for it ($rc_monthly and $rc_annual;
//   $rc_monthly and $rc_six_month for Advanced Barn and Trainer + Lesson
//   Program 50, $rc_monthly only for Elite Barn, whose annual prices exceed
//   Apple's price ceiling, D-14); the paywall for that offering is the
//   purchase step, Customer Center is the manage step, restorePurchases the
//   restore step the stores require;
// - the backend learns every purchase, renewal, and change through the
//   RevenueCat webhook, so after a purchase the shell polls /subscriptions/me
//   until the store row is there instead of trusting the SDK's answer.
//
// Nothing here runs in a plain browser: the plugin's web implementation
// rejects every call, so every entry point returns a neutral result when the
// bridge is absent, and the web build never depends on native availability.

import { api } from "../lib/api";
import { isNativeShell, nativePlatform } from "../lib/nativeShell";

export const STORE_PROVIDERS = new Set(["apple", "google"]);
export const STORE_ACTIVE_STATUSES = new Set(["active", "trialing"]);

// Public SDK keys per platform, from the vault at build time. The Test Store
// key drives RevenueCat's store-free sandbox on simulators and devices before
// the store agreements clear (FD-2026-09-11-04: sandbox during the pilot).
const PLATFORM_KEYS = {
  ios: process.env.REACT_APP_REVENUECAT_KEY_IOS,
  android: process.env.REACT_APP_REVENUECAT_KEY_ANDROID,
};
const TEST_STORE_KEY = process.env.REACT_APP_REVENUECAT_KEY_TEST_STORE;
const USE_TEST_STORE = process.env.REACT_APP_REVENUECAT_USE_TEST_STORE === "true";

const state = { configured: false, appUserId: null };

export const storeBillingKey = () => {
  if (USE_TEST_STORE && TEST_STORE_KEY) return TEST_STORE_KEY;
  return PLATFORM_KEYS[nativePlatform()] || null;
};

export const storeBillingAvailable = () => isNativeShell() && Boolean(storeBillingKey());

// Both loaders resolve with the module namespace, never with the plugin object:
// a Capacitor plugin is a Proxy whose catch-all getter answers every property,
// so resolving a promise with it makes the promise machinery call a native
// method literally named "then", which never answers, and the caller hangs.
const loadPurchases = async () => {
  if (!isNativeShell()) return null;
  try {
    const mod = await import("@revenuecat/purchases-capacitor");
    return mod.Purchases ? mod : null;
  } catch (err) {
    console.warn("[store-billing] RevenueCat plugin unavailable in this shell", err);
    return null;
  }
};

const loadUI = async () => {
  if (!isNativeShell()) return null;
  try {
    const mod = await import("@revenuecat/purchases-capacitor-ui");
    return mod.RevenueCatUI ? mod : null;
  } catch (err) {
    console.warn("[store-billing] RevenueCat UI plugin unavailable in this shell", err);
    return null;
  }
};

// Configure once, then identify the signed-in user. Safe to call on every
// session start: a repeated call with the same user is a no-op.
export const configureStoreBilling = async (userId) => {
  if (!storeBillingAvailable()) return { configured: false, reason: "not_native_or_no_key" };
  const purchasesModule = await loadPurchases();
  const purchases = purchasesModule ? purchasesModule.Purchases : null;
  if (!purchases) return { configured: false, reason: "plugin_unavailable" };
  try {
    if (!state.configured) {
      await purchases.configure({ apiKey: storeBillingKey(), appUserID: userId || undefined });
      state.configured = true;
      state.appUserId = userId || null;
    } else if (userId && state.appUserId !== userId) {
      await purchases.logIn({ appUserID: userId });
      state.appUserId = userId;
    }
    return { configured: true, appUserId: state.appUserId };
  } catch (err) {
    console.warn("[store-billing] configure failed", err?.message || err);
    return { configured: false, reason: "failed" };
  }
};

// Before the session ends: RevenueCat forgets the user and the next purchase
// starts anonymous until the next logIn.
export const logOutStoreBilling = async () => {
  if (!state.configured || !state.appUserId) return { loggedOut: false };
  const purchasesModule = await loadPurchases();
  const purchases = purchasesModule ? purchasesModule.Purchases : null;
  if (!purchases) return { loggedOut: false };
  try {
    await purchases.logOut();
  } catch (err) {
    console.warn("[store-billing] logOut failed", err?.message || err);
  }
  state.appUserId = null;
  return { loggedOut: true };
};

// The offering for a priced tier: identifier = plan code (directive 4).
export const offeringForPlan = async (planCode) => {
  const purchasesModule = await loadPurchases();
  const purchases = purchasesModule ? purchasesModule.Purchases : null;
  if (!purchases || !state.configured) return null;
  try {
    const offerings = await purchases.getOfferings();
    return (offerings && offerings.all && offerings.all[planCode]) || null;
  } catch (err) {
    console.warn("[store-billing] getOfferings failed", err?.message || err);
    return null;
  }
};

// Normalise the paywall's PAYWALL_RESULT enum to a lower-case outcome the UI
// can switch on: purchased, restored, cancelled, error, not_presented,
// unavailable (no offering or no plugin).
export const paywallOutcome = (result) => {
  const text = String(result || "").trim().toLowerCase();
  if (!text) return "error";
  return text;
};

// The purchase step: RevenueCat's paywall for the tier's offering, which
// shows the packages the store sells for it at the store's own price and runs
// the native purchase sheet. The plan is chosen in EquineSync; the store
// takes it from there.
export const presentStorePaywall = async (planCode) => {
  if (!storeBillingAvailable()) return { outcome: "unavailable", reason: "not_native_or_no_key" };
  const offering = await offeringForPlan(planCode);
  if (!offering) return { outcome: "unavailable", reason: "no_offering" };
  const uiModule = await loadUI();
  const ui = uiModule ? uiModule.RevenueCatUI : null;
  if (!ui) return { outcome: "unavailable", reason: "plugin_unavailable" };
  try {
    const { result } = await ui.presentPaywall({ offering, displayCloseButton: true });
    return { outcome: paywallOutcome(result) };
  } catch (err) {
    console.warn("[store-billing] paywall failed", err?.message || err);
    return { outcome: "error" };
  }
};

// The restore step the stores require: re-links purchases made under this
// Apple ID or Google account to the signed-in EquineSync user. The backend
// hears the result through the webhook (TRANSFER or the next event).
export const restoreStorePurchases = async () => {
  if (!storeBillingAvailable()) return { restored: false, reason: "not_native_or_no_key" };
  const purchasesModule = await loadPurchases();
  const purchases = purchasesModule ? purchasesModule.Purchases : null;
  if (!purchases || !state.configured) return { restored: false, reason: "plugin_unavailable" };
  try {
    const { customerInfo } = await purchases.restorePurchases();
    const active = (customerInfo && customerInfo.activeSubscriptions) || [];
    return { restored: active.length > 0, activeSubscriptions: active };
  } catch (err) {
    console.warn("[store-billing] restore failed", err?.message || err);
    return { restored: false, reason: "failed" };
  }
};

// The manage step: RevenueCat's Customer Center, which opens the store's own
// subscription management (change, cancel, refund request) on each platform.
// The source that sold the subscription manages it (FD-2026-09-11-03).
export const openStoreCustomerCenter = async () => {
  if (!storeBillingAvailable()) return { opened: false, reason: "not_native_or_no_key" };
  const uiModule = await loadUI();
  const ui = uiModule ? uiModule.RevenueCatUI : null;
  if (!ui) return { opened: false, reason: "plugin_unavailable" };
  try {
    await ui.presentCustomerCenter();
    return { opened: true };
  } catch (err) {
    console.warn("[store-billing] customer center failed", err?.message || err);
    return { opened: false, reason: "failed" };
  }
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// After a purchase or restore: the backend is the source of truth and learns
// the purchase through the RevenueCat webhook, usually within seconds. Poll
// /subscriptions/me until it shows an active store row for the tier.
export const waitForStoreSubscription = async ({ planCode = null, attempts = 8, delayMs = 1500, isCurrent = () => true, requestConfig } = {}) => {
  for (let i = 0; i < attempts; i += 1) {
    if (!isCurrent()) return null;
    try {
      const { data } = await api.get("/subscriptions/me", requestConfig);
      if (!isCurrent()) return null;
      const sub = data && data.subscription;
      if (
        sub &&
        STORE_PROVIDERS.has(sub.billing_provider) &&
        STORE_ACTIVE_STATUSES.has(sub.status) &&
        (!planCode || sub.plan_tier_code === planCode)
      ) {
        return sub;
      }
    } catch {
      // transient; keep polling
    }
    await sleep(delayMs);
  }
  return null;
};
