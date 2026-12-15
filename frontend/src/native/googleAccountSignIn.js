import { registerPlugin } from "@capacitor/core";
import { isNativeShell, nativePlatform } from "../lib/nativeShell";

let googleAccount;

export async function signInWithGoogleOnIOS({ clientId, nonce }) {
  if (!isNativeShell() || nativePlatform() !== "ios") {
    throw new Error("Google account sign-in requires the iOS app.");
  }
  if (typeof clientId !== "string" || !clientId.trim() || typeof nonce !== "string" || !nonce.trim()) {
    throw new Error("Google account sign-in needs a fresh challenge.");
  }
  googleAccount ??= registerPlugin("EquineSyncGoogleAccount");
  const { idToken } = await googleAccount.signIn({ clientId, nonce });
  if (typeof idToken !== "string" || !idToken.trim()) {
    throw new Error("Google account sign-in did not complete.");
  }
  return idToken;
}
