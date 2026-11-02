// Regression: a Capacitor plugin is a Proxy whose catch-all getter answers
// every property, including "then". Resolving a promise with the plugin object
// makes the promise machinery call plugin.then(...), which forwards to a native
// method that does not exist and never answers, so the caller hangs forever.
// These tests fail by timeout if a loader ever resolves with the plugin again.

jest.mock("../lib/api", () => ({ api: { post: jest.fn(async () => ({ data: { token_hash: "h" } })) } }));
jest.mock("../lib/nativeShell", () => ({ isNativeShell: () => true, nativePlatform: () => "ios" }));

const capacitorPluginProxy = (methods) =>
  new Proxy(
    {},
    {
      get(_target, prop) {
        if (prop in methods) return methods[prop];
        // Mirrors Capacitor's proxy: any unknown property is a native call that
        // rejects "not implemented" and never settles the outer promise.
        return () => new Promise((_resolve, reject) => reject(new Error(`"${String(prop)}()" is not implemented`)));
      },
    }
  );

jest.mock(
  "@capacitor-firebase/messaging",
  () => ({
    FirebaseMessaging: capacitorPluginProxy({
      checkPermissions: async () => ({ receive: "prompt" }),
      requestPermissions: async () => ({ receive: "granted" }),
      getToken: async () => ({ token: "fcm-token" }),
      addListener: async () => ({ remove: async () => {} }),
    }),
  }),
  { virtual: true }
);

jest.mock(
  "@revenuecat/purchases-capacitor",
  () => ({
    Purchases: capacitorPluginProxy({
      configure: async () => undefined,
      logIn: async () => ({ customerInfo: {} }),
      getCustomerInfo: async () => ({ customerInfo: { entitlements: { active: {} } } }),
    }),
  }),
  { virtual: true }
);

jest.mock("@revenuecat/purchases-capacitor-ui", () => ({ RevenueCatUI: capacitorPluginProxy({}) }), { virtual: true });

describe("native plugin loaders never resolve with the plugin proxy", () => {
  beforeEach(() => {
    process.env.REACT_APP_REVENUECAT_USE_TEST_STORE = "true";
    process.env.REACT_APP_REVENUECAT_KEY_TEST_STORE = "test_key";
  });

  test("registerNativePush reaches the plugin and posts the token", async () => {
    const { registerNativePush } = require("./pushRegistration");
    const { api } = require("../lib/api");
    const result = await registerNativePush();
    expect(result).toEqual({ registered: true, tokenHash: "h" });
    expect(api.post).toHaveBeenCalledWith("/notifications/push-token", expect.objectContaining({ provider: "fcm", push_token: "fcm-token" }));
  }, 5000);

  test("configureStoreBilling reaches the RevenueCat plugin", async () => {
    const { configureStoreBilling } = require("./storeBilling");
    const result = await configureStoreBilling("user-1");
    expect(result.configured).toBe(true);
  }, 5000);
});

describe("push registration on a device where the FCM token arrives after permission", () => {
  test("posts the token from the tokenReceived event when getToken is not ready yet", async () => {
    jest.resetModules();
    const listeners = {};
    jest.doMock(
      "@capacitor-firebase/messaging",
      () => ({
        FirebaseMessaging: capacitorPluginProxy({
          checkPermissions: async () => ({ receive: "prompt" }),
          requestPermissions: async () => ({ receive: "granted" }),
          getToken: async () => { throw new Error("No APNS token specified before fetching FCM Token"); },
          addListener: async (name, fn) => { listeners[name] = fn; return { remove: async () => {} }; },
        }),
      }),
      { virtual: true }
    );
    const { registerNativePush } = require("./pushRegistration");
    const { api } = require("../lib/api");
    api.post.mockClear();
    const result = await registerNativePush();
    expect(result).toEqual({ registered: false, reason: "awaiting_token" });
    expect(api.post).not.toHaveBeenCalled();
    await listeners.tokenReceived({ token: "late-fcm-token" });
    expect(api.post).toHaveBeenCalledWith("/notifications/push-token", expect.objectContaining({ push_token: "late-fcm-token", permission_status: "granted" }));
  }, 5000);
});

describe("push registration around a sign-out", () => {
  test("a token the plugin hands over once sign-out starts disabling push is not posted, until the next registration", async () => {
    jest.resetModules();
    const listeners = {};
    jest.doMock(
      "@capacitor-firebase/messaging",
      () => ({
        FirebaseMessaging: capacitorPluginProxy({
          checkPermissions: async () => ({ receive: "granted" }),
          requestPermissions: async () => ({ receive: "granted" }),
          getToken: async () => { throw new Error("No APNS token specified before fetching FCM Token"); },
          addListener: async (name, fn) => { listeners[name] = fn; return { remove: async () => {} }; },
          deleteToken: async () => { await listeners.tokenReceived({ token: "fresh-after-delete" }); },
        }),
      }),
      { virtual: true }
    );
    const { registerNativePush, disableNativePush } = require("./pushRegistration");
    const { api } = require("../lib/api");
    api.post.mockClear();
    expect(await registerNativePush()).toEqual({ registered: false, reason: "awaiting_token" });
    // deleteToken prompts a fresh token while the identity is still confirmed.
    await disableNativePush();
    await listeners.tokenReceived({ token: "later-token" });
    const registrations = () => api.post.mock.calls.filter(([url]) => url === "/notifications/push-token");
    expect(registrations()).toEqual([]);
    expect(api.post).toHaveBeenCalledWith("/notifications/push-token/disable", expect.anything());
    // The next sign-in registers again; tokens are posted once more.
    await registerNativePush();
    await listeners.tokenReceived({ token: "next-session-token" });
    expect(registrations()).toEqual([["/notifications/push-token", expect.objectContaining({ push_token: "next-session-token" })]]);
  }, 5000);
});

describe("push registration after a sign-out whose disable failed", () => {
  test("the same device token handed over in the next session is posted again", async () => {
    jest.resetModules();
    const listeners = {};
    jest.doMock(
      "@capacitor-firebase/messaging",
      () => ({
        FirebaseMessaging: capacitorPluginProxy({
          checkPermissions: async () => ({ receive: "granted" }),
          requestPermissions: async () => ({ receive: "granted" }),
          getToken: async () => { throw new Error("No APNS token specified before fetching FCM Token"); },
          addListener: async (name, fn) => { listeners[name] = fn; return { remove: async () => {} }; },
          deleteToken: async () => {},
        }),
      }),
      { virtual: true }
    );
    const { registerNativePush, disableNativePush } = require("./pushRegistration");
    const { api } = require("../lib/api");
    api.post.mockClear();
    await registerNativePush();
    await listeners.tokenReceived({ token: "device-token" });
    // The disable fails (offline), so deleteToken is skipped and the token stays the same.
    api.post.mockImplementationOnce(async () => { throw new Error("Network Error"); });
    expect(await disableNativePush()).toEqual({ disabled: false, reason: "failed" });
    await registerNativePush();
    await listeners.tokenReceived({ token: "device-token" });
    const registrations = api.post.mock.calls.filter(([url]) => url === "/notifications/push-token");
    expect(registrations.map(([, body]) => body.push_token)).toEqual(["device-token", "device-token"]);
  }, 5000);
});

