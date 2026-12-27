// FF-39-R004 and FF-03-R008: only routine field work waits on this device for a connection (lib/writeQueue.js: task
// completions, daily checks and incident reports). Anything else a person presses without one is not sent, and the
// connection banner (components/ConnectionBanner.jsx) says so in words. lib/api.js reports each press here:
//  unsent: the browser reported no connection as the request was about to leave, and no answer came back;
//  unconfirmed: it left while the browser reported a connection and no answer came back, and the browser now reports
//    none, so it may have arrived (as a care editor's "Check saved action" says);
//  answered: the server answered a later press, so what the banner said about an earlier one no longer applies.
// A lost answer while the browser still reports a connection is left to the page, as before.
// The app's own writes say nothing: queued work (it waits, and its screens say so), private copies of what is typed,
// page events, and read or viewed marks. A caller may mark another such write with _background.
export const SAVE_OUTCOME_EVENT = "equine:save-outcome";
const PRESSES = new Set(["post", "put", "patch", "delete"]);
const OWN_WRITES = [/^\/?recovery-drafts(\/|$)/, /^\/?events\/?$/, /\/(read|viewed)\/?$/];

export const browserOffline = () => typeof navigator !== "undefined" && navigator.onLine === false;
const pressed = (config) => PRESSES.has(String(config?.method || "").toLowerCase()) && !config._queued && !config._background
  && !OWN_WRITES.some((own) => own.test(String(config.url || "").split("?")[0]));

// Called as the request leaves (the request interceptor), and again for a retry.
export const noteDeparture = (config) => { if (config) config._leftOffline = browserOffline(); return config; };

export const outcomeOf = (config, error) => {
  if (!pressed(config)) return null;
  if (!error || error.response) return "answered";
  if (error.code === "ERR_CANCELED") return null;   // the page cancelled it
  if (config._leftOffline) return "unsent";
  return browserOffline() ? "unconfirmed" : null;
};

export const reportOutcome = (config, error) => {
  const outcome = outcomeOf(config, error);
  if (outcome && typeof window !== "undefined") window.dispatchEvent(new CustomEvent(SAVE_OUTCOME_EVENT, { detail: outcome }));
};
