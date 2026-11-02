// FD-2026-09-11-02 — push registration for the Capacitor shell through
// Firebase Cloud Messaging on both platforms.
//
// The plugin returns an FCM registration token on iOS and Android once the
// Firebase configuration files are in the native projects (mobile build
// runbook section 9). The token is posted to the backend with provider
// "fcm"; the backend stores a hash beside it and never echoes it. Nothing here
// runs in a plain browser, and a shell without the plugin degrades to a
// no-op so the web build never depends on native availability at runtime.

import { api } from "../lib/api";
import { isNativeShell, nativePlatform } from "../lib/nativeShell";

const DEVICE_ID_KEY = "equinesync.push.device_id";
const PROVIDER = "fcm";

const deviceId = () => {
  try {
    const existing = localStorage.getItem(DEVICE_ID_KEY);
    if (existing) return existing;
    const fresh = (typeof crypto !== "undefined" && crypto.randomUUID)
      ? crypto.randomUUID()
      : `dev-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    localStorage.setItem(DEVICE_ID_KEY, fresh);
    return fresh;
  } catch {
    return null;
  }
};

// Resolve with the module namespace, never with the plugin object itself: a
// Capacitor plugin is a Proxy whose catch-all getter answers every property,
// so resolving a promise with it makes the promise machinery treat it as a
// thenable and call a native method literally named "then". Native answers
// "not implemented", the callbacks never fire, and every caller hangs.
const loadMessaging = async () => {
  if (!isNativeShell()) return null;
  try {
    const mod = await import("@capacitor-firebase/messaging");
    return mod.FirebaseMessaging ? mod : null;
  } catch (err) {
    console.warn("[push] Firebase messaging plugin unavailable in this shell", err);
    return null;
  }
};

// Set from the moment a sign-out starts disabling push until the next
// registration: a token the plugin hands over meanwhile (deleteToken can
// prompt a fresh one) must not re-enable push for the person signing out.
let signedOutOfPush = false;

export const registerNativePush = async () => {
  signedOutOfPush = false;
  const messagingModule = await loadMessaging();
  const messaging = messagingModule ? messagingModule.FirebaseMessaging : null;
  if (!messaging) return { registered: false, reason: "not_native" };
  try {
    let { receive } = await messaging.checkPermissions();
    if (receive !== "granted") {
      ({ receive } = await messaging.requestPermissions());
    }
    if (receive !== "granted") {
      return { registered: false, reason: `permission_${receive}` };
    }
    // On a real iPhone the FCM token exists only after Apple has delivered the
    // APNs token, which happens asynchronously after the permission is granted,
    // so the first getToken can fail. Subscribe to the plugin's tokenReceived
    // event first: whenever a token arrives (or rotates), it is posted; the
    // direct getToken below is the fast path when the token is already there.
    await ensureTokenListener(messaging);
    let token = null;
    try {
      ({ token } = await messaging.getToken());
    } catch (err) {
      console.warn("[push] token not available yet; waiting for tokenReceived", err?.message || err);
    }
    if (!token) return { registered: false, reason: "awaiting_token" };
    const tokenHash = await postPushToken(token, receive);
    return { registered: true, tokenHash };
  } catch (err) {
    console.warn("[push] registration failed", err?.response?.status || err?.message || err);
    return { registered: false, reason: "failed" };
  }
};

const postPushToken = async (token, permissionStatus) => {
  const { data } = await api.post("/notifications/push-token", {
    provider: PROVIDER,
    push_token: token,
    platform: nativePlatform(),
    device_id: deviceId(),
    permission_status: permissionStatus,
    enabled: true,
  });
  return data?.token_hash || null;
};

let tokenListenerHandle = null;
let lastPostedToken = null;
const ensureTokenListener = async (messaging) => {
  if (tokenListenerHandle) return;
  tokenListenerHandle = await messaging.addListener("tokenReceived", async (event) => {
    const token = event?.token;
    if (signedOutOfPush || !token || token === lastPostedToken) return;
    try {
      await postPushToken(token, "granted");
      lastPostedToken = token;
    } catch (err) {
      console.warn("[push] posting received token failed", err?.response?.status || err?.message || err);
    }
  });
};

const DISABLE_TIMEOUT_MS = 10000;
const withTimeout = (promise, ms) => {
  let timer;
  const limit = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("push disable timed out")), ms); });
  return Promise.race([promise, limit]).finally(() => clearTimeout(timer));
};

export const disableNativePush = async () => {
  if (!isNativeShell()) return { disabled: false, reason: "not_native" };
  signedOutOfPush = true;
  lastPostedToken = null;
  try {
    // F-37-1: name this device so the other phones keep their tokens.
    // A stalled connection must not hold sign-out open: give up after 10 s.
    const { data } = await withTimeout(api.post("/notifications/push-token/disable", { device_id: deviceId() }), DISABLE_TIMEOUT_MS);
    const messaging = await loadMessaging();
    if (messaging && typeof messaging.deleteToken === "function") {
      try { await messaging.deleteToken(); } catch { /* token already gone */ }
    }
    return { disabled: true, count: data?.disabled_count ?? 0 };
  } catch (err) {
    console.warn("[push] disable failed", err?.response?.status || err?.message || err);
    return { disabled: false, reason: "failed" };
  }
};
