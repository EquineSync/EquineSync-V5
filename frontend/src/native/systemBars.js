// 9 Nov 2026 (lead, decision (b) from launch screen B): two system bar states in
// the Capacitor shell, no per-route logic.
//
// - Light icons (style "DARK") over Midnight Graphite: the launch screen, the
//   boot screen, and on Android the window background of AppTheme.NoActionBar
//   wherever Capacitor's SystemBars pads the WebView by the bar insets.
//   capacitor.config.json sets "DARK", which Capacitor applies natively when
//   the plugin loads, before any page script, on a cold start. A reload or a
//   full navigation inside the app (a barn switch, a sign-out) keeps the
//   plugin and its last style, so when this module starts with the boot screen
//   showing it sets "DARK" again.
// - Dark icons (style "LIGHT") over our pages, which are always light: one
//   switch after the boot screen clears (public/index.html removes the
//   es-native-boot class from <html>), and only where the page draws under the
//   bars. "LIGHT", not "DEFAULT": DEFAULT follows the phone's dark mode, and
//   the app has no dark theme.
//   - iOS: the page always draws under the status bar (viewport-fit=cover), so
//     it switches when the boot screen clears.
//   - Android: Capacitor injects the inset as --safe-area-inset-top, the real
//     value once the page draws under the bars (WebView 140+ with
//     viewport-fit=cover, learnt only after DOMContentLoaded and two native
//     round trips), 0 while it pads the WebView. If it reads 0 when the boot
//     screen clears, the style attribute is watched for up to 5 seconds and the
//     switch is made on the first non-zero value. Padded devices only ever get
//     0, so they keep light icons on the graphite window.
//
// At most one switch. Known limits: the few dark screens (admin login, reset
// password) get dark icons on dark where the switch is made; a WebView that
// updates past 140 during a session keeps light icons until the app restarts;
// on Android 14 and earlier the inset is always 0, so the icons stay light on
// the theme's status bar colour. A failed or missing plugin leaves the bars as
// they are. Nothing here runs in a plain browser.
import { isNativeShell, nativePlatform } from "../lib/nativeShell";

export const BOOT_CLASS = "es-native-boot";
export const INSET_WATCH_MS = 5000;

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

const setStyle = async (name) => {
  const mod = await loadCore();
  if (!mod) return false;
  try {
    const styles = mod.SystemBarsStyle || {};
    await mod.SystemBars.setStyle({ style: styles[name] || name.toUpperCase() });
    return true;
  } catch (err) {
    console.warn(`[system bars] could not set the ${name} style`, err);
    return false;
  }
};

// The injected top inset in CSS px, or 0 when it is missing or cannot be read (read as padded).
export const injectedInsetTop = (doc) => {
  try {
    const raw = doc.defaultView.getComputedStyle(doc.documentElement).getPropertyValue("--safe-area-inset-top");
    const top = parseFloat(String(raw).trim());
    return Number.isFinite(top) && top > 0 ? top : 0;
  } catch {
    return 0;
  }
};

// After the boot screen clears: switch once, where the page draws under the bars.
const afterBootScreen = (doc) => {
  if (nativePlatform() === "ios" || injectedInsetTop(doc) > 0) return setStyle("Light");
  const view = doc.defaultView;
  return new Promise((resolve) => {
    let timer = null;
    let observer = null;
    const finish = () => {
      if (observer) observer.disconnect();
      view.clearTimeout(timer);
      view.removeEventListener("pagehide", onHide);
    };
    const onHide = () => { finish(); resolve(false); };
    observer = new view.MutationObserver(() => {
      if (injectedInsetTop(doc) <= 0) return;
      finish();
      setStyle("Light").then(resolve);
    });
    observer.observe(doc.documentElement, { attributes: true, attributeFilter: ["style"] });
    timer = view.setTimeout(() => { finish(); resolve(false); }, INSET_WATCH_MS);
    view.addEventListener("pagehide", onHide);
  });
};

// Returns a promise for whether the switch to dark icons was made; resolves false on the web and where the
// page does not draw under the bars.
export const followBootScreenForSystemBars = (doc = typeof document !== "undefined" ? document : null) => {
  if (!doc || !isNativeShell()) return Promise.resolve(false);
  const html = doc.documentElement;
  if (!html.classList.contains(BOOT_CLASS)) return afterBootScreen(doc);
  setStyle("Dark");                                   // a reload keeps the plugin's last style
  return new Promise((resolve) => {
    const observer = new MutationObserver(() => {
      if (html.classList.contains(BOOT_CLASS)) return;
      observer.disconnect();
      afterBootScreen(doc).then(resolve);
    });
    observer.observe(html, { attributes: true, attributeFilter: ["class"] });
  });
};
