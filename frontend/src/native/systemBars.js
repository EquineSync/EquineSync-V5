// 9 Nov 2026 (lead, decision (b) from launch screen B): two system bar states in
// the Capacitor shell, no per-route logic.
//
// - From launch through the boot screen the bars carry light icons: SystemBars
//   "style": "DARK" in capacitor.config.json, which Capacitor applies natively
//   when the plugin loads, before any page script. The bars then sit over
//   Midnight Graphite: the launch screen, the boot screen, and on Android the
//   window background of AppTheme.NoActionBar where the WebView is padded by
//   the bar insets (WebView older than 140, or before the page is ready).
// - When the boot screen clears (public/index.html removes the es-native-boot
//   class from <html>), the page's top safe-area inset is read once. Capacitor
//   injects it as --safe-area-inset-top: non-zero when the page draws under
//   the bars (WebView 140+ with viewport-fit=cover), 0 when it pads the WebView
//   instead. Only when it is non-zero does one call switch to "DEFAULT": dark
//   icons over our light pages in light mode. Padded, or unreadable, the bars
//   stay light-on-graphite (lead, 9 Nov).
//
// Known limits: the few dark screens (admin login, reset password) get dark
// icons on dark where the switch is made; a WebView that updates past 140
// during a session keeps light icons until the app restarts. A failed or
// missing plugin leaves the bars as they are. Nothing here runs in a plain
// browser.
import { isNativeShell } from "../lib/nativeShell";

export const BOOT_CLASS = "es-native-boot";

// Resolve with the module namespace, never with the plugin object itself: a
// Capacitor plugin is a Proxy whose catch-all getter answers every property,
// so a promise resolved with it calls a native "then" that never answers
// (see pushRegistration.js).
const loadCore = async () => {
  try {
    const mod = await import("@capacitor/core");
    return mod.SystemBars ? mod : null;
  } catch (err) {
    console.warn("[system bars] plugin unavailable in this shell", err);
    return null;
  }
};

const switchToDefaultStyle = async () => {
  const mod = await loadCore();
  if (!mod) return false;
  try {
    await mod.SystemBars.setStyle({ style: mod.SystemBarsStyle ? mod.SystemBarsStyle.Default : "DEFAULT" });
    return true;
  } catch (err) {
    console.warn("[system bars] could not switch to the default style", err);
    return false;
  }
};

// True only when the page is known to draw under the bars. Any failure to read reads as padded.
export const pageDrawsUnderBars = (doc) => {
  try {
    const view = doc.defaultView;
    const raw = view.getComputedStyle(doc.documentElement).getPropertyValue("--safe-area-inset-top");
    const top = parseFloat(String(raw).trim());
    return Number.isFinite(top) && top > 0;
  } catch {
    return false;
  }
};

const afterBootScreen = (doc) => (pageDrawsUnderBars(doc) ? switchToDefaultStyle() : Promise.resolve(false));

// Returns a promise for whether the switch was made; resolves false on the web and in the padded case.
export const followBootScreenForSystemBars = (doc = typeof document !== "undefined" ? document : null) => {
  if (!doc || !isNativeShell()) return Promise.resolve(false);
  const html = doc.documentElement;
  if (!html.classList.contains(BOOT_CLASS)) return afterBootScreen(doc);
  return new Promise((resolve) => {
    const observer = new MutationObserver(() => {
      if (html.classList.contains(BOOT_CLASS)) return;
      observer.disconnect();
      afterBootScreen(doc).then(resolve);
    });
    observer.observe(html, { attributes: true, attributeFilter: ["class"] });
  });
};
