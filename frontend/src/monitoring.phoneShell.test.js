/* The phone shell's error reports, through the real Sentry Capacitor plugin and the real React SDK. Only the phone is
   pretend: a bridge that says the native reporter is installed and records every call made to it. */
const MARK = "Zephyrine";
const mockCalls = [];
let mockPlatform;
const mockPlugin = new Proxy({}, { get: (_, name) => (name === "then" ? undefined : (...args) => {
  mockCalls.push([name, args]);
  return Promise.resolve({ value: true });
}) });
jest.mock("@capacitor/core", () => ({
  Capacitor: { getPlatform: () => mockPlatform, isPluginAvailable: () => true, isNativePlatform: () => true },
  registerPlugin: () => mockPlugin,
  WebPlugin: class {},
}));
jest.mock("./lib/nativeShell", () => ({ isNativeShell: () => true, nativePlatform: () => mockPlatform }));
if (!performance.getEntriesByType) performance.getEntriesByType = () => [];

const ENV = ["REACT_APP_SENTRY_DSN", "REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE", "REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE"];
let saved;
let savedFetch;
let sent;
beforeEach(() => {
  saved = ENV.map((key) => [key, process.env[key]]);
  savedFetch = globalThis.fetch;
  sent = [];
  mockCalls.length = 0;
  delete globalThis.__SENTRY__;
  ENV.forEach((key) => { delete process.env[key]; });
  process.env.REACT_APP_SENTRY_DSN = "https://0123456789abcdef0123456789abcdef@monitoring.test/1";
  globalThis.fetch = jest.fn((url, options) => {
    sent.push([String(url), typeof options?.body === "string" ? options.body : new TextDecoder().decode(options?.body)]);
    return Promise.resolve({ status: 200, headers: { get: () => null }, text: () => Promise.resolve("") });
  });
});
afterEach(() => {
  saved.forEach(([key, value]) => { if (value === undefined) delete process.env[key]; else process.env[key] = value; });
  globalThis.fetch = savedFetch;
});
// The plugin starts the web reporter one step after it has dealt with the phone's, so loading waits for that.
const load = async () => {
  let loaded;
  jest.isolateModules(() => {
    const sentry = require("@sentry/react");
    const capacitor = require("@sentry/capacitor");
    const init = jest.spyOn(capacitor, "init");
    require("./monitoring");
    loaded = { sentry, config: init.mock.calls[0]?.[0] };
  });
  await new Promise((done) => { setTimeout(done, 0); });
  return loaded;
};

test.each(["ios", "android"])("on %s the phone's own reporter never starts, and an error leaves through the browser, cleaned", async (platform) => {
  mockPlatform = platform;
  const { sentry } = await load();
  sentry.addBreadcrumb({ category: "ui.click", message: MARK });
  sentry.setExtra("draft", MARK);
  sentry.captureException(new TypeError(`${MARK} is lame`));
  await sentry.flush(2000);
  expect(mockCalls.map(([name]) => name)).toEqual([]);
  const errors = sent.filter(([, body]) => body.includes('"exception"'));
  expect(errors).toHaveLength(1);
  expect(errors[0][0]).toContain("https://monitoring.test/api/1/envelope/");
  expect(errors[0][1]).toContain("TypeError");
  expect(errors[0][1]).toContain("equinesync-shell");
  expect(JSON.stringify(sent)).not.toContain(MARK);
});

// Capacitor gives the shell its own address, and the plugin takes it off every script's file.
test.each([
  ["ios", "capacitor://www.equine-sync.com", "app:///static/js/main.3f2c1a90.js"],
  ["android", "https://www.equine-sync.com", "/static/js/main.3f2c1a90.js"],
])("on %s a script of ours keeps its name and finds its source map, and a line of the message does not leave", async (platform, server, file) => {
  mockPlatform = platform;
  const debugId = "11111111-2222-4333-8444-555555555555";
  const error = new Error("x");
  error.stack = ["Error: Could not save", `${MARK} Smith /paddock/${MARK.toLowerCase()}`, `    at saveNote (${server}/static/js/main.3f2c1a90.js:1:2042)`].join("\n");
  window.WEBVIEW_SERVER_URL = server;
  // a build that uploads source maps notes each script's id under a stack of its own
  globalThis._sentryDebugIds = { [`Error\n    at ${server}/static/js/main.3f2c1a90.js:1:1`]: debugId };
  try {
    const { sentry } = await load();
    sentry.captureException(error);
    await sentry.flush(2000);
  } finally { delete window.WEBVIEW_SERVER_URL; delete globalThis._sentryDebugIds; }
  const event = sent.flatMap(([, body]) => body.split("\n")).filter((line) => line.includes('"exception"')).map((line) => JSON.parse(line))[0];
  expect(event.exception.values[0].stacktrace.frames).toEqual([expect.objectContaining({ filename: file, function: "saveNote", lineno: 1, colno: 2042 })]);
  expect(event.debug_meta.images).toEqual([expect.objectContaining({ code_file: file, debug_id: debugId })]);
  expect(JSON.stringify(sent)).not.toMatch(new RegExp(MARK, "i"));
});

test("the shell turns the phone's reporter off by name, sets no transport of its own and keeps every cleaning hook", async () => {
  mockPlatform = "ios";
  const { config } = await load();
  expect(config.enableNative).toBe(false);
  expect(config).not.toHaveProperty("transport");
  for (const hook of ["beforeSend", "beforeSendTransaction", "beforeBreadcrumb", "beforeSendSpan"]) {
    expect(config[hook]).toEqual(expect.any(Function));
  }
  expect(config.beforeSend({ message: MARK }, {}).message).toBe("[Filtered]");
  expect(config.beforeBreadcrumb({ category: "console", message: MARK })).toEqual({ category: "console", data: {} });
});
