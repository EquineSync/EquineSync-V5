// FF-39-R009: a device its owner reported lost clears what the app keeps on it.
//
// The owner reports it on another device (components/SessionsCard.jsx), which ends every session. When this device
// is next refused (lib/api.js), it asks the server, with the refresh token it still holds, whether it was reported
// lost. Only a yes clears it: local and session storage (signed-in tokens, the queue of unsent work, page state),
// the app's databases (private draft copies and their files) and any cached files. Then it confirms, and only once
// every store is gone, so the owner's screen says "cleared" only when this device has actually cleared.
//
// A device that is never refused, or never connects again, is never cleared: the owner's screen says a copy may
// remain. With no answer from the server (or a store that could not be cleared) the token is kept under PROOF_KEY,
// and the question is asked again at the next start (resumeDeviceClear). So it is when the server answers "not yet,
// ask again": the device was signed out with every other one and can still be reported, so a later report reaches it.
//
// A sign-in on this device ends a kept question (forgetLostDeviceQuestion), so a later yes can't clear the next
// person's work. An answer that comes back after a different session was signed in here (`held`, the refresh token
// stored now, is another one) therefore never keeps the question either. A yes that comes back while the question is
// out still clears: the owner's report outweighs the seconds of a session begun meanwhile.
export const PROOF_KEY = "equine_device_clear_proof";
export const LOST_DEVICE_NOTICE = "This device was reported lost, so EquineSync cleared what it kept here. Sign in to continue.";
// The app's own databases (lib/protectedDraftJournal.js, lib/privateAttachments.js). A browser that can list its
// databases adds any others this site left.
const APP_DATABASES = ["equinesync_protected_recovery_v1", "equinesync_private_attachments_v1"];
const DELETE_WAIT_MS = 5000;

const host = () => (typeof window === "undefined" ? {} : window);

const deleteDatabase = (indexedDB, name) => new Promise((resolve) => {
  // A blocked delete waits for the page's open connection to close (each closes when its transaction ends).
  const giveUp = setTimeout(() => resolve(false), DELETE_WAIT_MS);
  const settle = (ok) => { clearTimeout(giveUp); resolve(ok); };
  try {
    const request = indexedDB.deleteDatabase(name);
    request.onsuccess = () => settle(true);
    request.onerror = () => settle(false);
  } catch { settle(false); }
});

// Clears every store this site keeps in this browser. Answers whether all of it is gone. Its local storage clear is the
// app's only one: another tab reads a whole-store clear as this clearing (context/AuthContext.jsx), so keep it so.
export const clearThisDevice = async (browser = host()) => {
  let complete = true;
  for (const storage of [browser.localStorage, browser.sessionStorage]) {
    try { storage?.clear(); } catch { complete = false; }
  }
  if (browser.indexedDB) {
    let names = APP_DATABASES;
    try {
      const listed = browser.indexedDB.databases ? await browser.indexedDB.databases() : [];
      names = [...new Set([...names, ...listed.map((db) => db?.name).filter(Boolean)])];
    } catch { /* a browser that can't list them: the app's own are still deleted */ }
    const results = await Promise.all(names.map((name) => deleteDatabase(browser.indexedDB, name)));
    if (results.includes(false)) complete = false;
  }
  try {
    if (browser.caches) await Promise.all((await browser.caches.keys()).map((key) => browser.caches.delete(key)));
  } catch { complete = false; }
  return complete;
};

// No answer, a rate limit or a server fault is asked again; any other answer settles the question.
const askAgain = (error) => !error?.response || error.response.status === 429 || error.response.status >= 500;
const keepProof = (browser, raw) => { try { browser.localStorage?.setItem(PROOF_KEY, raw); } catch { /* not kept */ } };
const dropProof = (browser) => { try { browser.localStorage?.removeItem(PROOF_KEY); } catch { /* storage unavailable */ } };

// `post(path, body)` sends without this device's session (it has just been refused). Answers false when this device
// was not reported lost (or the question is still open), "cleared" when every store is gone and the clearing was
// sent to be confirmed, and "incomplete" when it was asked but something could not be cleared.
export const answerLostDevice = async (refreshToken, { post, browser = host(), held = () => null }) => {
  if (!refreshToken || !post) return false;
  const signedInSince = () => { const now = held(); return Boolean(now) && now !== refreshToken; };
  const keepUnlessSignedIn = () => (signedInSince() ? dropProof(browser) : keepProof(browser, refreshToken));
  let asked;
  try {
    ({ data: asked } = await post("/auth/device-clear", { refresh_token: refreshToken }));
  } catch (error) {
    if (askAgain(error)) keepUnlessSignedIn(); else dropProof(browser);
    return false;
  }
  if (!asked?.clear) {
    if (asked?.ask_again) keepUnlessSignedIn(); else dropProof(browser);
    return false;
  }
  const complete = await clearThisDevice(browser);
  // Clearing removed any kept proof with the rest; it is kept again until the confirmation is sent.
  if (!complete) { keepUnlessSignedIn(); return "incomplete"; }
  try {
    await post("/auth/device-clear/done", { refresh_token: refreshToken });
  } catch (error) {
    if (askAgain(error)) keepUnlessSignedIn();
  }
  return "cleared";
};

// A sign-in on this device ends any question it kept: the device is in someone's hands again, and a later yes would
// clear their work. Its report then stays "not cleared yet" on the owner's screen, which is true.
export const forgetLostDeviceQuestion = (browser = host()) => dropProof(browser);

// The token a kept question asks about, or null.
export const keptLostDeviceProof = (browser = host()) => {
  try { return browser.localStorage?.getItem(PROOF_KEY) || null; } catch { return null; }
};

export const resumeDeviceClear = async ({ post, browser = host(), held }) => {
  const proof = keptLostDeviceProof(browser);
  return proof ? answerLostDevice(proof, { post, browser, held }) : false;
};

// The start of the SHA-256 of this device's refresh token, as the server's device list gives it, so the list can
// say which row is this device. Null where the browser has no Web Crypto.
export const tokenHint = async (raw) => {
  const subtle = globalThis.crypto?.subtle;
  if (!raw || !subtle) return null;
  const digest = await subtle.digest("SHA-256", new TextEncoder().encode(raw));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
};

// Reporting a device lost needs a recent sign-in that used the account's second factor (core/lost_device.py). A
// remembered device skips the code, so "Sign In Again" asks for it once: the next sign-in on this tab leaves the
// remembered device out. A sign-in that fails keeps the request for the next try.
const ASK_CODE_KEY = "equine_ask_code_once";
const tab = () => (typeof window !== "undefined" ? window.sessionStorage : null);
export const askForCodeAtNextSignIn = () => { try { tab()?.setItem(ASK_CODE_KEY, "1"); } catch { /* storage unavailable */ } };
export const codeAskedAtSignIn = () => { try { return tab()?.getItem(ASK_CODE_KEY) === "1"; } catch { return false; } };
export const codeAsked = () => { try { tab()?.removeItem(ASK_CODE_KEY); } catch { /* storage unavailable */ } };
