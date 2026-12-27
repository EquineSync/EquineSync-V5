/* What leaves the browser, read from the real SDK's own envelopes: only its network transport is replaced. Every
   invented person's word below contains MARK, so one search of the envelope finds any of them. */
const MARK = "Zephyrine";
const HORSE = "0f8fad5bd9cb469fa16570867728950e";
const SITE = "https://www.equine-sync.com";

let mockSent;
const mockTransport = () => ({
  send: (envelope) => { mockSent.push(JSON.parse(JSON.stringify(envelope))); return Promise.resolve({ statusCode: 200 }); },
  flush: () => Promise.resolve(true),
});
let mockNative = false;
let mockConfig;
jest.mock("@sentry/react", () => {
  const actual = jest.requireActual("@sentry/react");
  return { ...actual, init: (config) => {
    mockConfig = config;
    return actual.init({ ...config, transport: mockTransport });
  } };
});
jest.mock("@sentry/capacitor", () => ({ init: (config, sibling) => sibling(config) }));
jest.mock("./lib/nativeShell", () => ({ isNativeShell: () => mockNative, nativePlatform: () => "ios" }));

// jsdom's performance object has no entry list; the SDK reads it when it starts.
if (!performance.getEntriesByType) performance.getEntriesByType = () => [];

const ENV = ["REACT_APP_SENTRY_DSN", "REACT_APP_SENTRY_TRACES_SAMPLE_RATE", "REACT_APP_SENTRY_PROOF_ENABLED",
  "REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE", "REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE"];
let saved;
beforeEach(() => {
  saved = ENV.map((key) => [key, process.env[key]]);
  mockSent = [];
  mockNative = false;
  delete globalThis.__SENTRY__;   // the SDK keeps its scopes here, so one test's steps would reach the next
  process.env.REACT_APP_SENTRY_DSN = "https://0123456789abcdef0123456789abcdef@monitoring.test/1";
  process.env.REACT_APP_SENTRY_TRACES_SAMPLE_RATE = "1";
  delete process.env.REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE;
  delete process.env.REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE;
});
afterEach(() => {
  saved.forEach(([key, value]) => { if (value === undefined) delete process.env[key]; else process.env[key] = value; });
  window.history.replaceState({}, "", "/");
  document.body.innerHTML = "";
});

const start = () => {
  let loaded;
  jest.isolateModules(() => { loaded = { sentry: require("@sentry/react"), monitoring: require("./monitoring") }; });
  return loaded;
};
const items = (type) => mockSent.flatMap(([, parts]) => parts).filter(([header]) => header.type === type).map(([, body]) => body);
const everything = () => JSON.stringify(mockSent);

test("an error keeps its type, its stack and its route, and none of its words", async () => {
  window.history.replaceState({}, "", `/horses/${HORSE}?note=${MARK}#${MARK}`);
  const { sentry } = start();
  sentry.setTag("barn", MARK);
  sentry.setUser({ id: MARK, email: `${MARK}@example.test` });
  sentry.setExtra("draft", { note: MARK });
  sentry.setContext("form", { name: MARK });
  const cause = new TypeError(`${MARK} is lame`);
  const error = new RangeError(`Could not save ${MARK}`, { cause });
  for (const raised of [cause, error]) raised.stack = `${raised}\n    at save (${SITE}/static/js/main.3f2c1a90.js:1:2042)`;
  sentry.captureException(error, {
    mechanism: { type: "generic", handled: false, data: { target: MARK } },
  });
  await sentry.flush();
  const [event] = items("event");
  expect(event.exception.values.map((raised) => raised.type).sort()).toEqual(["RangeError", "TypeError"]);
  expect(event.exception.values.every((raised) => !("value" in raised))).toBe(true);
  const frames = event.exception.values.flatMap((raised) => raised.stacktrace.frames);
  expect(frames).toHaveLength(2);
  expect(frames.every((frame) => frame.function === "save" && frame.lineno === 1 && frame.colno === 2042)).toBe(true);
  expect(new URL(event.request.url).pathname).toBe(`/horses/${HORSE}`);
  expect(event.tags.service).toBe("equinesync-web");
  expect(everything()).not.toContain(MARK);
});

test("a line of the message that looks like a stack frame leaves no word but a web address's host", async () => {
  const { sentry } = start();
  const script = `${SITE}/static/js/main.3f2c1a90.js`;
  const error = new Error("x");
  error.stack = [`Error: Could not save`, `${MARK} Smith /paddock/${MARK.toLowerCase()}`, `    at ${MARK} (lame on left fore)`,
    `Owner ${MARK} https://files.example.test/${MARK}`, `    at saveNote (${script}:1:2042)`].join("\n");
  sentry.captureException(error);
  await sentry.flush();
  const { frames } = items("event")[0].exception.values[0].stacktrace;
  expect(frames[0]).toMatchObject({ filename: script, function: "saveNote", lineno: 1, colno: 2042 });
  expect(frames.slice(1)).toEqual([expect.objectContaining({ filename: "https://files.example.test", function: "?" })]);
  expect(everything()).not.toMatch(new RegExp(MARK, "i"));
});

test("a logged message leaves as [Filtered], and the proof's own text stays", async () => {
  process.env.REACT_APP_SENTRY_PROOF_ENABLED = "true";
  const { sentry, monitoring } = start();
  sentry.captureMessage(`${MARK} was not fed`);
  expect(monitoring.captureWebMonitoringProof({ proofHash: "abc123" }).sent).toBe(true);
  await sentry.flush();
  expect(items("event").map((event) => event.message)).toEqual(["[Filtered]", "EquineSync web Sentry proof event"]);
  expect(items("event")[1].tags.proof_hash).toBe("abc123");
  expect(everything()).not.toContain(MARK);
});

test("the steps before an error say what kind and which route, never a label, a console line or a search", async () => {
  const { sentry } = start();
  document.body.innerHTML = `<button aria-label="Edit ${MARK}" title="${MARK}" id="edit">x</button>`;
  // The SDK holds a click back to join it with the next one, so the step is added the way its own handler adds it.
  document.getElementById("edit").click();
  sentry.addBreadcrumb({ category: "ui.click", message: `button[aria-label="Edit ${MARK}"]`, data: { "ui.component_name": MARK } });
  sentry.addBreadcrumb({ category: "console", level: "error", message: MARK, data: { arguments: [MARK], logger: "console" } });
  sentry.addBreadcrumb({ category: "xhr", type: "http", data: {
    method: "GET", url: `/api/riders/${HORSE}?search=${MARK}`, status_code: 500, body: MARK } });
  window.history.pushState({}, "", `/reset-password?token=${MARK}`);
  sentry.captureException(new Error("x"));
  await sentry.flush();
  const steps = items("event")[0].breadcrumbs;
  expect(steps.map((step) => step.category)).toEqual(expect.arrayContaining(["ui.click", "console", "xhr", "navigation"]));
  expect(steps.find((step) => step.category === "xhr").data)
    .toEqual({ method: "GET", url: `/api/riders/${HORSE}`, status_code: 500 });
  expect(steps.find((step) => step.category === "navigation").data.to).toBe("/reset-password");
  expect(steps.every((step) => !("message" in step))).toBe(true);
  expect(everything()).not.toContain(MARK);
});

test("a step is cleaned when it is recorded, not only when it is sent", () => {
  start();
  const crumb = mockConfig.beforeBreadcrumb({ category: "ui.click", timestamp: 5, message: MARK, data: { note: MARK } });
  expect(crumb).toEqual({ category: "ui.click", timestamp: 5, data: {} });
});

test("a page's timings keep routes and numbers, and no element, query or file name", async () => {
  const { sentry } = start();
  sentry.startNewTrace(() => sentry.startSpan({ name: `/horses/${HORSE}`, op: "pageload", forceTransaction: true, attributes: {
    "url.full": `${SITE}/horses/${HORSE}?note=${MARK}`, "lcp.element": `img[alt="${MARK}"]`, "sentry.source": "url",
  } }, () => {
    sentry.startSpan({ name: `GET ${SITE}/api/horses/${HORSE}`, op: "http.client", attributes: {
      "http.url": `${SITE}/api/horses?q=${MARK}`, "http.query": `?q=${MARK}`, "http.method": "GET" } }, () => {});
    sentry.startSpan({ name: `button[aria-label="${MARK}"]`, op: "ui.interaction.click" }, () => {});
    sentry.startSpan({ name: `https://files.example.test/barn/${MARK}.jpg?signature=${MARK}`, op: "resource.img" }, () => {});
  }));
  await sentry.flush();
  const page = items("transaction").find((sent) => sent.transaction === `/horses/${HORSE}`);
  expect(page.contexts.trace.op).toBe("pageload");
  expect(page.contexts.trace.data["url.full"]).toBe(`${SITE}/horses/${HORSE}`);
  expect(page.spans.map((span) => [span.op, span.description])).toEqual([
    ["http.client", `GET ${SITE}/api/horses/${HORSE}`],
    ["ui.interaction.click", undefined],
    ["resource.img", "https://files.example.test"],
  ]);
  expect(page.spans[0].data["http.url"]).toBe(`${SITE}/api/horses`);
  expect(page.spans.every((span) => span.timestamp >= span.start_timestamp)).toBe(true);
  expect(everything()).not.toContain(MARK);
});

test("Google sign-in requests are dropped from a page's timings, though their address is cleaned first", async () => {
  const { sentry } = start();
  sentry.startNewTrace(() => sentry.startSpan({ name: "/login", op: "pageload", forceTransaction: true }, () => {
    sentry.startSpan({ name: "https://accounts.google.com/gsi/client", op: "resource.script" }, () => {});
    sentry.startSpan({ name: "POST https://accounts.google.com/gsi/log", op: "http.client" }, () => {});
    sentry.startSpan({ name: "GET /api/lessons", op: "http.client" }, () => {});
  }));
  await sentry.flush();
  const page = items("transaction").find((sent) => sent.transaction === "/login");
  expect(page.spans.map((span) => span.description)).toEqual(["GET /api/lessons"]);
  expect(everything()).not.toContain("google");
});

test("a timing with no page around it does not put its name in the trace header", async () => {
  const { sentry } = start();
  sentry.startNewTrace(() => {
    sentry.startInactiveSpan({ name: `button[aria-label="${MARK}"]`, op: "ui.interaction.click",
      attributes: { "sentry.source": "custom", release: "r1", environment: "test", "user_agent.original": "Browser/1" },
      experimental: { standalone: true }, parentSpan: null }).end();
  });
  await sentry.flush();
  const [alone] = items("span");
  expect(alone.data).toMatchObject({ release: "r1", environment: "test", "user_agent.original": "Browser/1" });
  expect(mockSent.some(([header]) => header.trace?.trace_id === alone.trace_id)).toBe(true);
  expect(everything()).not.toContain(MARK);
});

test("a timing record sent on its own is cleaned too", async () => {
  const { sentry } = start();
  const span = sentry.startInactiveSpan({ name: `button[aria-label="${MARK}"]`, op: "ui.interaction.click",
    attributes: { transaction: `/horses/${HORSE}?note=${MARK}`, "user.email": MARK }, experimental: { standalone: true } });
  span.end();
  await sentry.flush();
  const [alone] = items("span");
  expect(alone.op).toBe("ui.interaction.click");
  expect(alone.data.transaction).toBe(`/horses/${HORSE}`);
  expect(everything()).not.toContain(MARK);
});

test("a report the SDK makes about its own failure is cleaned, though it skips beforeSend", async () => {
  const { sentry } = start();
  sentry.setExtra("draft", MARK);
  sentry.captureException(new Error(MARK), { data: { __sentry__: true } });
  await sentry.flush();
  const [event] = items("event");
  expect(event.exception.values[0].type).toBe("Error");
  expect(everything()).not.toContain(MARK);
});

test("a script file still finds its source map after the cleaning", async () => {
  const { sentry } = start();
  const error = new Error("x");
  error.stack = `Error: x\n    at save (${SITE}/static/js/main.3f2c1a90.js:1:2042)`;
  const debugId = "11111111-2222-4333-8444-555555555555";
  globalThis._sentryDebugIds = { [error.stack]: debugId };
  try {
    sentry.captureException(error);
    await sentry.flush();
  } finally { delete globalThis._sentryDebugIds; }
  const [event] = items("event");
  const [image] = event.debug_meta.images;
  expect(image.debug_id).toBe(debugId);
  expect(event.exception.values[0].stacktrace.frames.some((frame) => frame.filename === image.code_file)).toBe(true);
});

test("when a report cannot be cleaned nothing of it is sent, and a timing keeps only its ids and times", async () => {
  const { sentry } = start();
  const late = { event_id: "1", message: MARK, get exception() { throw new Error(MARK); } };
  sentry.getClient().emit("beforeSendEvent", late, {});
  expect(Object.keys(late)).toEqual(["event_id"]);
  const broken = { get exception() { throw new Error(MARK); } };
  expect(mockConfig.beforeSend(broken, {})).toBeNull();
  expect(mockConfig.beforeSendTransaction(broken, {})).toBeNull();
  expect(mockConfig.beforeBreadcrumb({ get data() { throw new Error(MARK); } })).toBeNull();
  const span = { span_id: "b", trace_id: "a", start_timestamp: 1, timestamp: 2, description: MARK, get data() { throw new Error(MARK); } };
  expect(mockConfig.beforeSendSpan(span)).toEqual({ span_id: "b", trace_id: "a", start_timestamp: 1, timestamp: 2, data: {} });
  await sentry.flush();
  expect(items("event")).toHaveLength(0);
});

test("recordings are off for sessions and for errors, and the recorder is not loaded", () => {
  start();
  expect(mockConfig.replaysSessionSampleRate).toBe(0);
  expect(mockConfig.replaysOnErrorSampleRate).toBe(0);
  expect(mockConfig.integrations.map((integration) => integration.name)).toEqual(["BrowserTracing", "RecordContent"]);
  expect(mockConfig.sendDefaultPii).toBe(false);
});

test.each(["REACT_APP_SENTRY_REPLAY_SESSION_SAMPLE_RATE", "REACT_APP_SENTRY_REPLAY_ON_ERROR_SAMPLE_RATE"])(
  "a build that sets %s gets the recorder, with text masked and pictures blocked", (key) => {
    process.env[key] = "0.5";
    let recorder;
    jest.isolateModules(() => {
      const sentry = require("@sentry/react");
      recorder = jest.spyOn(sentry, "replayIntegration").mockReturnValue({ name: "Replay" });
      require("./monitoring");
    });
    expect(recorder).toHaveBeenCalledWith(expect.objectContaining({ maskAllText: true, blockAllMedia: true }));
    expect(mockConfig.integrations.map((integration) => integration.name)).toEqual(["BrowserTracing", "Replay", "RecordContent"]);
  });

test("a device record keeps the model, the system and the app version, not the phone's own name", () => {
  mockNative = true;
  start();
  const event = mockConfig.beforeSend({
    contexts: {
      device: { name: `${MARK}'s iPhone`, model: "iPhone17,1", family: "iOS", device_app_hash: MARK },
      os: { name: "iOS", version: "27.1", kernel_version: MARK }, app: { app_version: "1.4.0", app_build: "88", view_names: [MARK] },
      culture: { locale: MARK },
    },
    user: { id: MARK },
    breadcrumbs: [{ category: "http", message: MARK, data: { url: `https://api.example.test/${MARK}`, "http.query": MARK } }],
  }, {});
  expect(event.contexts).toEqual({ device: { model: "iPhone17,1", family: "iOS" }, os: { name: "iOS", version: "27.1" },
    app: { app_version: "1.4.0", app_build: "88" } });
  expect(event.breadcrumbs).toEqual([{ category: "http", data: { url: "https://api.example.test" } }]);
  expect(JSON.stringify(event)).not.toContain(MARK);
});
