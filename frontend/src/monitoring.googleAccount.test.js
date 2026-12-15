jest.mock("@sentry/react", () => ({ init: jest.fn(), browserTracingIntegration: jest.fn(), replayIntegration: jest.fn(), setTag: jest.fn(), reactErrorHandler: jest.fn() }));
jest.mock("@sentry/capacitor", () => ({ init: jest.fn() }));
jest.mock("./lib/nativeShell", () => ({ isNativeShell: () => false }));

test("Google sign-in proofs and chooser URLs stay out of client monitoring and replay network events", () => {
  const previous = process.env.REACT_APP_SENTRY_DSN;
  try {
    process.env.REACT_APP_SENTRY_DSN = "synthetic";
    jest.isolateModules(() => {
      const sentry = require("@sentry/react");
      require("./monitoring");
      const config = sentry.init.mock.calls[0][0];
      const replay = sentry.replayIntegration.mock.calls[0][0];
      for (const url of ["/api/auth/google/login", "/auth/google/link", "https://accounts.google.com/gsi/button?nonce=synthetic"]) {
        const request = { url, data: { credential: "synthetic", nonce: "synthetic" } };
        expect(config.beforeBreadcrumb({ category: "xhr", data: request })).toBeNull();
        expect(config.beforeSend({ request })).toBeNull();
        expect(config.beforeSend({}, { originalException: { config: request } })).toBeNull();
        const clean = { description: "GET /api/lessons" };
        expect(config.beforeSendTransaction({ spans: [{ description: url }, clean] }).spans).toEqual([clean]);
        expect(replay.beforeAddRecordingEvent({ data: { tag: "performanceSpan", payload: { description: url } } })).toBeNull();
      }
      const redacted = config.beforeSend({ extra: { credential: "synthetic-proof", nonce: "synthetic-challenge", count: 1 } });
      expect(redacted.extra).toEqual({ credential: "[Filtered]", nonce: "[Filtered]", count: 1 });
      const ordinary = { data: { tag: "performanceSpan", payload: { description: "/api/lessons" } } };
      expect(replay.beforeAddRecordingEvent(ordinary)).toBe(ordinary);
    });
  } finally {
    if (previous === undefined) delete process.env.REACT_APP_SENTRY_DSN;
    else process.env.REACT_APP_SENTRY_DSN = previous;
  }
});
