import { registerPlugin } from "@capacitor/core";
import { isNativeShell, nativePlatform } from "../lib/nativeShell";
import { signInWithGoogleOnIOS } from "./googleAccountSignIn";

jest.mock("@capacitor/core", () => ({ registerPlugin: jest.fn() }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: jest.fn(), nativePlatform: jest.fn() }));

const signIn = jest.fn();
const challenge = { clientId: "web-client.apps.googleusercontent.com", nonce: "fresh-from-server" };

beforeEach(() => {
  isNativeShell.mockReturnValue(true);
  nativePlatform.mockReturnValue("ios");
  registerPlugin.mockReturnValue({ signIn });
  localStorage.clear();
  sessionStorage.clear();
});

test("passes the current server audience and nonce, returning only the ID token", async () => {
  signIn.mockResolvedValue({ idToken: "synthetic-id", accessToken: "unused", serverAuthCode: "unused" });
  await expect(signInWithGoogleOnIOS(challenge)).resolves.toBe("synthetic-id");
  expect(registerPlugin).toHaveBeenCalledWith("EquineSyncGoogleAccount");
  expect(signIn).toHaveBeenCalledWith(challenge);
  expect(localStorage.length).toBe(0);
  expect(sessionStorage.length).toBe(0);
});

test.each([[false, "ios"], [true, "android"], [false, "web"]])(
  "does not invoke a native provider on shell=%p platform=%s", async (shell, platform) => {
    isNativeShell.mockReturnValue(shell);
    nativePlatform.mockReturnValue(platform);
    await expect(signInWithGoogleOnIOS(challenge)).rejects.toThrow();
    expect(signIn).not.toHaveBeenCalled();
  }
);

test.each([{ ...challenge, clientId: "" }, { ...challenge, nonce: " " }])(
  "requires both server challenge fields", async (input) => {
    await expect(signInWithGoogleOnIOS(input)).rejects.toThrow();
    expect(signIn).not.toHaveBeenCalled();
  }
);

test("preserves an ordinary user cancellation", async () => {
  signIn.mockRejectedValue(Object.assign(new Error("Canceled"), { code: "canceled" }));
  await expect(signInWithGoogleOnIOS(challenge)).rejects.toMatchObject({ code: "canceled" });
});

test("refuses a provider response without an ID token", async () => {
  signIn.mockResolvedValue({ accessToken: "different-token" });
  await expect(signInWithGoogleOnIOS(challenge)).rejects.toThrow();
});

test("the installed app configures its Google account client with the registered return scheme", () => {
  const { readFileSync } = require("fs");
  const { join } = require("path");
  const plist = readFileSync(join(__dirname, "../../ios/App/App/Info.plist"), "utf8");
  const { IOS_RETURN_SCHEME } = require("./gmailSignIn");
  const client = plist.match(/<key>GIDClientID<\/key>\s*<string>([^<]+)<\/string>/)?.[1];
  expect(client?.split(".").reverse().join(".")).toBe(IOS_RETURN_SCHEME);
});

test("Gmail ignores the installed SDK's account callback and still accepts its own return", () => {
  const { IOS_RETURN_SCHEME, parseGmailReturn } = require("./gmailSignIn");
  const query = "?state=synthetic-state&code=synthetic-code";
  expect(parseGmailReturn(IOS_RETURN_SCHEME + ":/oauth2callback" + query)).toBeNull();
  expect(parseGmailReturn(IOS_RETURN_SCHEME + ":/oauth2redirect" + query)).toEqual({
    code: "synthetic-code", state: "synthetic-state", error: null,
  });
});
