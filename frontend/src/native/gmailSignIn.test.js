// FF-05-R009 iOS Gmail sign-in: the loaders resolve with the module, never the
// plugin proxy (which would hang the caller), Google opens only at
// accounts.google.com, and only Google's reversed-id return address is accepted.

let mockPlatform = "ios";
let mockNative = true;
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => mockNative, nativePlatform: () => mockPlatform }));

const capacitorPluginProxy = (methods) =>
  new Proxy({}, {
    get(_target, prop) {
      if (prop in methods) return methods[prop];
      return () => new Promise((_resolve, reject) => reject(new Error(`"${String(prop)}()" is not implemented`)));
    },
  });

const mockOpen = jest.fn(async () => undefined);
const mockClose = jest.fn(async () => undefined);
let mockListener = null;
const mockRemove = jest.fn();
jest.mock("@capacitor/browser", () => ({ Browser: capacitorPluginProxy({ open: (...a) => mockOpen(...a), close: (...a) => mockClose(...a) }) }), { virtual: true });
jest.mock("@capacitor/app", () => ({
  App: capacitorPluginProxy({ addListener: async (name, fn) => { mockListener = { name, fn }; return { remove: mockRemove }; } }),
}), { virtual: true });

const RETURN = "com.googleusercontent.apps.488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b:/oauth2redirect";

beforeEach(() => { jest.clearAllMocks(); mockPlatform = "ios"; mockNative = true; mockListener = null; });

test("the client follows the platform: web in a browser, ios in the iOS app, none on Android", () => {
  const { gmailSignInClient } = require("./gmailSignIn");
  expect(gmailSignInClient()).toBe("ios");
  mockPlatform = "android";
  expect(gmailSignInClient()).toBeNull();
  mockNative = false;
  expect(gmailSignInClient()).toBe("web");
});

test("sign-in opens Google in the system browser sheet, and only Google", async () => {
  const { openGoogleSignIn } = require("./gmailSignIn");
  await expect(openGoogleSignIn("https://accounts.google.com/o/oauth2/v2/auth?x=1")).resolves.toBe(true);
  expect(mockOpen).toHaveBeenCalledWith({ url: "https://accounts.google.com/o/oauth2/v2/auth?x=1", presentationStyle: "popover" });
  await expect(openGoogleSignIn("https://evil.example/auth")).resolves.toBe(false);
  expect(mockOpen).toHaveBeenCalledTimes(1);
  mockNative = false;
  await expect(openGoogleSignIn("https://accounts.google.com/o/oauth2/v2/auth")).resolves.toBe(false);
});

test("only Google's return address is parsed", () => {
  const { parseGmailReturn } = require("./gmailSignIn");
  expect(parseGmailReturn(`${RETURN}?state=s1&code=c1&scope=x`)).toEqual({ code: "c1", state: "s1", error: null });
  expect(parseGmailReturn(`${RETURN}?error=access_denied&state=s1`)).toEqual({ code: null, state: "s1", error: "access_denied" });
  expect(parseGmailReturn("equinesync://other?code=c1")).toBeNull();
  expect(parseGmailReturn("https://accounts.google.com/oauth2redirect?code=c1")).toBeNull();
  expect(parseGmailReturn(undefined)).toBeNull();
});

test("the return listener closes the sheet, hands over code and state, and can be removed", async () => {
  const { listenForGmailReturn } = require("./gmailSignIn");
  const onReturn = jest.fn();
  const stop = await listenForGmailReturn(onReturn);
  expect(mockListener.name).toBe("appUrlOpen");
  await mockListener.fn({ url: "https://www.equine-sync.com/somewhere" });
  expect(onReturn).not.toHaveBeenCalled();
  await mockListener.fn({ url: `${RETURN}?state=s1&code=c1` });
  expect(mockClose).toHaveBeenCalledTimes(1);
  expect(onReturn).toHaveBeenCalledWith({ code: "c1", state: "s1", error: null });
  stop();
  expect(mockRemove).toHaveBeenCalled();
});

test("outside the app nothing listens", async () => {
  mockNative = false;
  const { listenForGmailReturn } = require("./gmailSignIn");
  const stop = await listenForGmailReturn(jest.fn());
  expect(mockListener).toBeNull();
  expect(typeof stop).toBe("function");
});

test("the return scheme matches the one Info.plist registers", () => {
  const fs = require("fs");
  const path = require("path");
  const plist = fs.readFileSync(path.join(__dirname, "../../ios/App/App/Info.plist"), "utf8");
  const schemes = [...plist.matchAll(/<string>(com\.googleusercontent\.apps\.[^<]+)<\/string>/g)].map((m) => m[1]);
  const { IOS_RETURN_SCHEME } = require("./gmailSignIn");
  expect(schemes).toEqual([IOS_RETURN_SCHEME]);
});
