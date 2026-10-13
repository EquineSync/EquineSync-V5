// G4 (13 Oct 2026): inside the Capacitor shell, iOS zooms the web view when a
// text field with a font under 16px takes focus and never zooms back out, so
// after signing in the whole app sat ten percent too large with the menu
// button pushed off the left edge. A native app does not pinch-zoom its own
// chrome, so the shell pins the viewport scale. The web build is untouched:
// browser users keep pinch zoom.
import { isNativeShell } from "../lib/nativeShell";

export const SHELL_VIEWPORT = "width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover";

export const pinShellViewport = (doc = typeof document !== "undefined" ? document : null) => {
  if (!doc || !isNativeShell()) return false;
  const meta = doc.querySelector('meta[name="viewport"]');
  if (!meta) return false;
  meta.setAttribute("content", SHELL_VIEWPORT);
  return true;
};
