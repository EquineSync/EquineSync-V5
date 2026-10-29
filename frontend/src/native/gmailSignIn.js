// FF-05-R009: Gmail sign-in from the iOS app (docs/INBOX_GMAIL_IMPORT.md).
// Google refuses OAuth inside an embedded web view, so the shell opens Google in
// the system browser sheet and Google returns to the app through the iOS
// client's reversed-id URL scheme (com.googleusercontent.apps.<id>:/oauth2redirect,
// registered in ios/App/App/Info.plist). The returned code and state go to the
// same in-app callback page the website uses; the server knows from the state
// which client is finishing the sign-in.
import { isNativeShell, nativePlatform } from "../lib/nativeShell";

const GOOGLE_SCHEME_PREFIX = "com.googleusercontent.apps.";
// The URL scheme this build registers in ios/App/App/Info.plist (CFBundleURLSchemes). The server's
// iOS client id must produce the same scheme, or Google would return to a scheme the app doesn't own.
// A test pins this constant to Info.plist.
export const IOS_RETURN_SCHEME = "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b";

// The sign-in client this device should use: "ios" inside the iOS app, "web" in a
// browser, null where Gmail sign-in is not supported (the Android app for now).
export const gmailSignInClient = () => {
  if (!isNativeShell()) return "web";
  return nativePlatform() === "ios" ? "ios" : null;
};

// Resolve with the module namespace, never with the plugin object itself: a
// Capacitor plugin is a Proxy that answers every property, including "then",
// so resolving a promise with it hangs the caller (see native/pushRegistration.js).
const loadBrowser = async () => {
  if (!isNativeShell()) return null;
  try {
    const mod = await import("@capacitor/browser");
    return mod.Browser ? mod : null;
  } catch {
    return null;
  }
};

const loadApp = async () => {
  if (!isNativeShell()) return null;
  try {
    const mod = await import("@capacitor/app");
    return mod.App ? mod : null;
  } catch {
    return null;
  }
};

// Opens Google's sign-in in the system browser sheet. False when that isn't possible here.
export const openGoogleSignIn = async (url) => {
  if (!String(url || "").startsWith("https://accounts.google.com/")) return false;
  const mod = await loadBrowser();
  if (!mod) return false;
  await mod.Browser.open({ url, presentationStyle: "popover" });
  return true;
};

// {code, state, error} from Google's return address, or null for any other URL.
export const parseGmailReturn = (url) => {
  const value = String(url || "");
  if (!value.startsWith(GOOGLE_SCHEME_PREFIX) || !value.includes(":/oauth2redirect")) return null;
  const query = value.split("?")[1] || "";
  const params = new URLSearchParams(query.split("#")[0]);
  return { code: params.get("code"), state: params.get("state"), error: params.get("error") };
};

// Calls onReturn({code, state, error}) when Google sends the person back to the app.
// Returns a function that stops listening. A no-op outside the native shell.
export const listenForGmailReturn = async (onReturn) => {
  const mod = await loadApp();
  if (!mod) return () => {};
  const handle = await mod.App.addListener("appUrlOpen", async (event) => {
    const parsed = parseGmailReturn(event?.url);
    if (!parsed) return;
    const browser = await loadBrowser();
    try { await browser?.Browser.close(); } catch { /* the sheet may already be closed */ }
    onReturn(parsed);
  });
  return () => { try { handle?.remove?.(); } catch { /* already removed */ } };
};
