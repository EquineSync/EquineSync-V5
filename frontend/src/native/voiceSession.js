// Siri voice actions (docs/SIRI_VOICE_ACTIONS.md): keep the iOS Keychain copy
// of the current session in step with the web app, so App Intents can call the
// API as this person in the barn they chose. Sign-out, a switched person or a
// failed identity check clears it at once. Only the short-lived access token
// is shared; the refresh token never leaves the web app.
//
// Never resolve a promise with the plugin object itself: it is a Proxy whose
// catch-all getter would be called as a thenable (see pushRegistration.js).
import { registerPlugin } from "@capacitor/core";
import { API, activeBarn, sessionIdentity, subscribeAuthorityChanges, tokens } from "../lib/api";
import { nativePlatform } from "../lib/nativeShell";

let plugin = null;
const session = () => { plugin = plugin || registerPlugin("EquineSyncSession"); return plugin; };

export const currentVoiceSession = () => {
  const identity = sessionIdentity.get();
  const token = tokens.getAccess();
  if (!identity?.userId || !token || !sessionIdentity.credentialsCurrent()) return null;
  return { apiBase: API, token, barnId: activeBarn.get() || identity.barnId || null, userId: identity.userId };
};

export const startVoiceSessionSync = () => {
  if (nativePlatform() !== "ios") return () => {};
  let last;
  const sync = () => {
    const next = currentVoiceSession();
    const key = next ? JSON.stringify(next) : null;
    if (key === last) return;
    last = key;
    try {
      const call = next ? session().setSession(next) : session().clearSession();
      Promise.resolve(call).catch(() => { last = undefined; }); // retried on the next signal
    } catch { last = undefined; }
  };
  sync();
  const stop = subscribeAuthorityChanges(sync);
  return () => { stop(); };
};
