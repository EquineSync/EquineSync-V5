// Read this before analytics or error reporting initializes. Keep the one-time
// values only until AuthProvider confirms which signed-in workspace is present.
export const CALLBACK_PATH = "/lessons/calendar-sync/google/callback";
export const STAGING_ORIGIN = "https://equine-sync-v5-git-main-equine-sync.vercel.app";

export function captureGoogleCalendarReturn(location, history) {
  if (location.pathname !== CALLBACK_PATH) return null;
  const params = new URLSearchParams(location.search);
  history.replaceState(history.state, "", CALLBACK_PATH);
  if (location.origin !== STAGING_ORIGIN) return null;
  if (params.has("error")) return { denied: true };
  const codes = params.getAll("code");
  const states = params.getAll("state");
  if (codes.length !== 1 || !codes[0] || codes[0].length > 2048 ||
      states.length !== 1 || states[0].length < 16 || states[0].length > 256) return null;
  return { code: codes[0], state: states[0] };
}

let pending = typeof window === "undefined" ? null : captureGoogleCalendarReturn(window.location, window.history);
export function takeGoogleCalendarReturn() {
  const value = pending;
  pending = null;
  return value;
}
