// FF-05-R009 Gmail inbox import (docs/INBOX_GMAIL_IMPORT.md). The server decides
// whether the feature is on; these helpers only shape what the page sends.
import { api } from "./api";
import { IOS_RETURN_SCHEME, gmailSignInClient, openGoogleSignIn } from "../native/gmailSignIn";

export const INBOX_HOME = "/settings/inbox/gmail";
export const INBOX_CALLBACK = "/settings/inbox/gmail/callback";

// FF-05-R005: a sign-in started outside the Gmail import page returns to where it started. Only the NAME of a
// place in this table is ever stored or followed, never an address, so a stored value can't send anyone elsewhere.
const RETURN_KEY = "equinesync.inbox_gmail.return";
const RETURN_PLACES = { migration: "/setup/facility" };
const knownPlace = (place) => typeof place === "string" && Object.prototype.hasOwnProperty.call(RETURN_PLACES, place);

// Remembers where this sign-in started. Anything that isn't a known place (the Gmail import page passes none)
// forgets an earlier one, so a return always goes where the latest sign-in began.
export function rememberGmailReturn(place) {
  try {
    if (knownPlace(place)) window.sessionStorage.setItem(RETURN_KEY, place);
    else window.sessionStorage.removeItem(RETURN_KEY);
  } catch (_) { /* no session storage here: the return goes to the Gmail import page */ }
}

// The path to return to, or null. Reading it forgets it, so it is followed once.
export function takeGmailReturn() {
  try {
    const place = window.sessionStorage.getItem(RETURN_KEY);
    window.sessionStorage.removeItem(RETURN_KEY);
    return knownPlace(place) ? RETURN_PLACES[place] : null;
  } catch (_) {
    return null;
  }
}

// The AI source types an imported email part may become (owning-workspace types are refused server-side too).
export const IMPORT_TYPES = [
  ["invoice", "Supplier invoice or receipt"],
  ["service_invoice", "Service provider invoice"],
  ["care_evidence", "Care record"],
  ["photo_inventory", "Room or shelf photo"],
  ["training_note", "Training note"],
  ["lesson_schedule", "Lesson schedule"],
];

export const PAUSE_REASONS = {
  principal_not_current: "your account is not active",
  role_not_allowed: "your role in that barn can't create AI drafts",
  barn_membership_ended: "you're no longer a member of the barn you turned it on in",
  needs_reconnect: "Google no longer accepts the connection",
  repeated_failure: "it failed seven runs in a row",
};

export function parseSenders(text) {
  return (text || "").split(/[\s,;]+/).map((s) => s.trim()).filter(Boolean);
}

// FF-05-R005: in the iOS app the page that started the sign-in is still on screen when Google returns (Google
// opened in a sheet over it), so that page finishes the sign-in where it is. A route change to the callback page
// would be stopped by the unsaved-input guard on a page with editors, and "Stay" there would drop Google's
// single-use code. A page registers a finisher under its place name; the native return listener takes it.
const finishers = new Map();
export function finishGmailReturnAt(place, finish) {
  if (!knownPlace(place)) return () => {};
  finishers.set(place, finish);
  return () => { finishers.delete(place); };
}

// For the native return listener: the finisher of the place this sign-in started from, while that page is still
// on screen. Taking it forgets the place. null leaves the place for the callback page to follow.
export function takeGmailFinisher() {
  try {
    const place = window.sessionStorage.getItem(RETURN_KEY);
    const finish = knownPlace(place) ? finishers.get(place) : null;
    if (!finish) return null;
    window.sessionStorage.removeItem(RETURN_KEY);
    return finish;
  } catch (_) {
    return null;
  }
}

// What a person reads when a sign-in didn't finish, on the callback page and in guided migration alike.
export const gmailReturnProblem = (denied) => (denied === "access_denied"
  ? "You didn't allow access, so nothing was connected." : "Gmail sign-in didn't finish, so nothing was connected.");
export const GMAIL_NOT_CONFIRMED = "Gmail sign-in could not be confirmed, so nothing was connected.";
// What a refused search or import says about the connection itself (core/inbox_gmail.py): it has to be made
// again ("reconnect": Google refused it, or its stored token can't be read here), or there is none any more
// ("gone": it was disconnected elsewhere). null for every other failure.
export const connectionProblem = (error) => {
  const code = error?.response?.data?.detail?.code;
  return code === "inbox_reconnect_required" ? "reconnect" : code === "inbox_not_connected" ? "gone" : null;
};

// Never throws: an unknown answer means the feature is not offered.
export async function inboxCapabilities() {
  try {
    const { data } = await api.get("/inbox/gmail/capabilities");
    return data && typeof data === "object" && typeof data.available === "boolean" ? data : null;
  } catch (_) {
    return null;
  }
}

// Stable per part and per source, so a retried request is recognised by the server as the same attempt.
export const importRequestId = (messageId, partId) => `imp-${messageId}-${partId || "body"}`.slice(0, 128);
// A new attempt number gives a new key, so a draft that failed can be tried again.
export const draftKey = (sourceId, attempt = 0) => `inbox-${attempt}-${sourceId}`.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 100);
export const FAILED_DRAFT = new Set(["extraction_failed", "extraction_outcome_unknown"]);
export const typeLabel = (value) => (IMPORT_TYPES.find(([v]) => v === value) || [value, value])[1];

export function errorText(error, fallback) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  return fallback;
}

export const formatSize = (bytes) => (bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB`
  : bytes >= 1024 ? `${Math.round(bytes / 1024)} KB` : `${bytes || 0} bytes`);

// Starts Google's sign-in for this device, for the Gmail import page and for guided migration alike. Google
// refuses sign-in inside an app's embedded web view: the iOS app signs in through the system browser sheet with
// its own client; the Android app can't sign in here yet. This is the one place that checks the address is
// Google's before anything is opened or remembered.
// Resolves { error } when sign-in could not start, otherwise { leaving }: true when this page is being left for
// Google (the website), false when the page stays (the iOS sheet).
export async function startGmailConnect(caps, returnTo = null) {
  const client = gmailSignInClient();
  if (!client) return { error: "On Android, connect Gmail from the EquineSync website for now." };
  if (client === "ios" && !caps?.clients?.ios) {
    return { error: "Gmail sign-in from the iOS app isn't set up here yet. Connect from the EquineSync website instead." };
  }
  if (client === "ios" && caps?.ios_return_scheme !== IOS_RETURN_SCHEME) {
    return { error: "This version of the app can't sign in to Gmail with this server. Update the app, or connect from the EquineSync website." };
  }
  try {
    const { data } = await api.post("/inbox/gmail/connect/start", { client });
    const target = String(data?.authorization_url || "");
    if (!target.startsWith("https://accounts.google.com/")) throw new Error("unexpected sign-in address");
    if (client === "ios") {
      if (!(await openGoogleSignIn(target))) throw new Error("system browser unavailable");
      rememberGmailReturn(returnTo);
      return { leaving: false };
    }
    rememberGmailReturn(returnTo);
    window.location.assign(target);
    return { leaving: true };
  } catch (e) {
    return { error: errorText(e, "Gmail sign-in could not be started.") };
  }
}
