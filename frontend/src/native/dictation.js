// iOS on-device dictation (FF-48-R002; founder decision A21). The native
// plugin (ios/App/App/Voice/DictationPlugin.swift) turns speech into text on
// the phone with Apple's SpeechAnalyzer; no audio reaches the web view, the
// server or any provider. Offered only when the server switch says so
// (GET /ai/voice-capture, 404 while off) and only in the iOS shell; web and
// Android keep their keyboards' own dictation.
//
// Never resolve a promise with the plugin object itself: it is a Proxy whose
// catch-all getter would be called as a thenable (see pushRegistration.js).
import { registerPlugin } from "@capacitor/core";
import { api } from "../lib/api";
import { nativePlatform } from "../lib/nativeShell";

export const CAPTURE_ORIGIN = "ios_on_device_dictation";
let plugin = null;
const dictation = () => { plugin = plugin || registerPlugin("EquineSyncDictation"); return plugin; };

export const newCaptureId = () => `dict-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

/** { available, reason?, maxSeconds? } for this person on this device now. */
export async function dictationOffer() {
  if (nativePlatform() !== "ios") return { available: false, reason: "not_ios" };
  // A capture left running by an earlier page (a reload) has no one listening to
  // it: cancel it first, before anything that could fail.
  await dictation().cancel({}).catch(() => {});
  try {
    await api.get("/ai/voice-capture");
  } catch {
    return { available: false, reason: "off" };
  }
  try {
    const status = await dictation().availability();
    return { available: Boolean(status?.available), reason: status?.reason, maxSeconds: status?.maxSeconds,
      modelInstalled: status?.modelInstalled };
  } catch {
    return { available: false, reason: "plugin_unavailable" };
  }
}

/** Starts listening; `onEvent` receives partial, segment, preparing and interrupted events for this capture. */
export async function startDictation(captureId, onEvent) {
  const handle = await dictation().addListener("dictation", (event) => {
    if (event?.captureId === captureId) onEvent(event);
  });
  try {
    await dictation().start({ captureId });
  } catch (error) {
    await handle.remove();
    throw error;
  }
  return { remove: () => handle.remove() };
}

export async function stopDictation() {
  const result = await dictation().stop();
  return { text: String(result?.text || ""), segments: result?.segments || [], interrupted: Boolean(result?.interrupted) };
}

/** Cancels this capture only, so a late cancel never stops a newer one. */
export async function cancelDictation(captureId) {
  await dictation().cancel(captureId ? { captureId } : {});
}
