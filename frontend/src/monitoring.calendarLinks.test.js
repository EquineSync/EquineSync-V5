jest.mock("@sentry/react", () => ({ init: jest.fn(), browserTracingIntegration: jest.fn(), replayIntegration: jest.fn(), setTag: jest.fn(), reactErrorHandler: jest.fn() }));
jest.mock("@sentry/capacitor", () => ({ init: jest.fn() }));
jest.mock("./lib/nativeShell", () => ({ isNativeShell: () => false }));
const endpoint = "/api/calendar-import/connections/fixture";
const credential = "https://calendar.example.test/private/fictional-marker";

test("calendar network breadcrumbs, Axios errors and traced request bodies are excluded before transmission", () => {
  const original = process.env.REACT_APP_SENTRY_DSN;
  try {
    process.env.REACT_APP_SENTRY_DSN = "example-test-dsn";
    jest.isolateModules(() => {
      const sentry = require("@sentry/react");
      require("./monitoring");
      const hooks = sentry.init.mock.calls[0][0];
      const request = { url: endpoint, data: { url: credential } };
      expect(hooks.beforeBreadcrumb({ category: "xhr", data: request })).toBeNull();
      expect(hooks.beforeBreadcrumb({ category: "xhr", data: { url: "/api/calendar-import/commit", data: { ics: "private file" } } })).toBeNull();
      const wrapped = { exception: { values: [{ value: credential }] }, request: { url: "/lessons" } };
      expect(hooks.beforeSend(wrapped, { originalException: { config: request } })).toBeNull();
      expect(hooks.beforeSend({ request, extra: { data: credential } })).toBeNull();
      const transaction = { request: { url: "/lessons" }, spans: [
        { op: "http.client", description: "POST " + endpoint, data: { body: credential } },
        { op: "http.client", description: "GET /api/lessons" },
      ] };
      expect(hooks.beforeSendTransaction(transaction).spans.map(span => span.description)).toEqual(["GET /api/lessons"]);
      expect(hooks.beforeBreadcrumb({ category: "xhr", data: { url: "/api/lessons" } })).toBeTruthy();
    });
  } finally {
    if (original === undefined) delete process.env.REACT_APP_SENTRY_DSN;
    else process.env.REACT_APP_SENTRY_DSN = original;
  }
});
