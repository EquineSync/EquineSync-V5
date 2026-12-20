import { cleanEvent, cleanSpan, cleanUrl, emptyEvent, safely } from "./monitoringContent";

const ID = "0f8fad5bd9cb469fa16570867728950e";
const UUID = "0f8fad5b-d9cb-469f-a165-70867728950e";

test.each([
  // ids and fixed route words stay
  [`/horses/${ID}/ledger-view`, `/horses/${ID}/ledger-view`],
  [`/training-events/${UUID}/results`, `/training-events/${UUID}/results`],
  [`/api/horse-documents/hdoc_${ID}`, `/api/horse-documents/hdoc_${ID}`],
  ["/api/document-signatures/requests/12", "/api/document-signatures/requests/12"],
  [`/api/ai/sources/ai_src_${UUID}`, `/api/ai/sources/ai_src_${UUID}`],
  ["/api/barns/barn_0f8fad5bd9", "/api/barns/barn_0f8fad5bd9"],
  ["/api/agreements/agr_txt_0f8fad5bd9cb469f", "/api/agreements/agr_txt_0f8fad5bd9cb469f"],
  // nothing after the path, ever
  ["/reset-password?token=abc#frag", "/reset-password"],
  ["/accept-invite#token=abc", "/accept-invite"],
  // what a person typed or named
  ["/api/people/someone@example.test", "/api/people/:value"],
  ["/api/files/Coggins%20test.pdf", "/api/files/:value"],
  ["/api/search/Bella", "/api/search/:value"],
  ["/api/calls/5550142233", "/api/calls/:value"],
  ["/api/calls/call_5550142233", "/api/calls/:value"],
  ["/api/cards/4242424242424242", "/api/cards/:value"],
  // the two parents whose next part is never a fixed word
  ["/api/shared-horse-document/plainword", "/api/shared-horse-document/:value"],
  [`/api/shared-horse-document/${ID}`, "/api/shared-horse-document/:value"],
  [`/api//Shared-Horse-Document//${ID}`, "/api//:value//:value"],
  [`/api/training-events/${ID}/documents/coggins/accept`, `/api/training-events/${ID}/documents/:value/accept`],
  [`/api/horses/${ID}/documents/${ID}`, `/api/horses/${ID}/documents/${ID}`],
  // hosts
  [`https://www.equine-sync.com/horses/${ID}?a=b`, `https://www.equine-sync.com/horses/${ID}`],
  ["https://someone:secret@api.equine-sync.com/api/lessons", "https://api.equine-sync.com/api/lessons"],
  ["https://files.example.test/barn/bella.jpg?signature=x", "https://files.example.test"],
  ["https://equine-sync.com.example.test/bella", "https://equine-sync.com.example.test"],
  ["https://notequine-sync.com/bella", "https://notequine-sync.com"],
  ["//files.example.test/bella", "[Filtered]"],
  ["data:text/plain,Bella", "data:"],
  ["Bella is lame", "[Filtered]"],
  ["Bella: lame", "[Filtered]"],
  ["bella://lame", "[Filtered]"],
  ["capacitor://localhost/horses/Bella", "capacitor://localhost/horses/:value"],
  // built files keep their names, which the source maps need
  ["https://www.equine-sync.com/static/js/main.3f2c1a90.js", "https://www.equine-sync.com/static/js/main.3f2c1a90.js"],
  ["app:///static/js/main.3f2c1a90.js", "app:///static/js/main.3f2c1a90.js"],
  ["app:///Bella.js", "app:///:value"],
])("the address %s leaves as %s", (value, expected) => {
  expect(cleanUrl(value)).toBe(expected);
  expect(cleanUrl(expected)).toBe(expected === "[Filtered]" ? "[Filtered]" : expected);
});

test.each([undefined, null, "", 5, {}])("%p is not an address", (value) => {
  expect(cleanUrl(value)).toBeUndefined();
});

test("this build's own API address counts as ours", () => {
  const saved = process.env.REACT_APP_BACKEND_URL;
  try {
    process.env.REACT_APP_BACKEND_URL = "https://api.staging.example.test";
    expect(cleanUrl("https://api.staging.example.test/api/lessons?q=Bella")).toBe("https://api.staging.example.test/api/lessons");
  } finally {
    if (saved === undefined) delete process.env.REACT_APP_BACKEND_URL; else process.env.REACT_APP_BACKEND_URL = saved;
  }
});

test("a frame named after the page is cleaned, and a placeholder stays", () => {
  const event = cleanEvent({ exception: { values: [{ type: "Error", stacktrace: { frames: [
    { filename: "https://www.equine-sync.com/reset-password?token=abc", function: "?", lineno: 1, vars: { name: "Bella" }, context_line: "Bella" },
    { filename: "<anonymous>", function: "Array.map" },
  ] } }] } });
  expect(event.exception.values[0].stacktrace.frames).toEqual([
    { filename: "https://www.equine-sync.com/reset-password", function: "?", lineno: 1 },
    { filename: "<anonymous>", function: "?" },
  ]);
});

const SCRIPT = "https://www.equine-sync.com/static/js/main.3f2c1a90.js";
const frameOf = (frame) => cleanEvent({ exception: { values: [{ stacktrace: { frames: [frame] } }] } }).exception.values[0].stacktrace.frames[0];
test.each(["save", "new Ledger", "async save", "Object.<anonymous>", "Ledger.save [as onSave]", "a/b<", "$e", "Ledger.#save",
  "get total", "async*save"])(
  "the function name %s in one of our scripts stays", (name) => {
    expect(frameOf({ filename: SCRIPT, function: name })).toEqual({ filename: SCRIPT, function: name });
    // what the phone shell leaves of the same address, on iOS and on Android
    for (const filename of ["app:///static/js/main.1.js", "/static/js/812.1.chunk.js"]) {
      expect(frameOf({ filename, function: name })).toEqual({ filename, function: name });
    }
  });
test.each([
  [SCRIPT, "Bella Smith", SCRIPT],
  [SCRIPT, "SaveFailed: Bella", SCRIPT],
  ["https://files.example.test/static/js/main.1.js", "Bella", "https://files.example.test"],
])("a frame in %s named %s keeps only %s", (filename, name, kept) => {
  expect(frameOf({ filename, function: name, lineno: 3 })).toEqual({ filename: kept, function: "?", lineno: 3 });
});

test.each(["/paddock/bella", "app:///paddock/bella", "app:/paddock/bella", "lame on left fore", "Bella: lame", ""])(
  "a frame whose file is %p is not one of ours and is left out", (filename) => {
    const raised = (frames) => cleanEvent({ exception: { values: [{ type: "Error", stacktrace: { frames } }] } }).exception.values[0];
    expect(raised([{ filename, function: "Bella" }, { filename: SCRIPT, function: "save" }]).stacktrace.frames)
      .toEqual([{ filename: SCRIPT, function: "save" }]);
    expect(raised([{ filename, function: "Bella" }])).toEqual({ type: "Error" });
  });

test("a source map entry keeps the file name its frame has, and is left out when the file is not ours", () => {
  const files = [SCRIPT, "app:///static/js/main.1.js", "/static/js/main.1.js", "app:///paddock/bella", "/paddock/bella", undefined];
  const { images } = cleanEvent({ debug_meta: { images: files.map((code_file) => ({ type: "sourcemap", debug_id: "d", code_file })) } }).debug_meta;
  expect(images.map((image) => image.code_file)).toEqual(files.slice(0, 3));
  expect(files.slice(0, 3).map((filename) => frameOf({ filename }).filename)).toEqual(files.slice(0, 3));
});

test("a page's own address is cleaned when it names the report", () => {
  expect(cleanEvent({ transaction: "/horses/Bella?note=lame" }).transaction).toBe("/horses/:value");
});

test.each([["TypeError", "TypeError"], ["React ErrorBoundary TypeError", "React ErrorBoundary TypeError"],
  ["Bella is lame", "Error"], [undefined, "Error"]])("the error type %p leaves as %p", (type, expected) => {
  expect(cleanEvent({ exception: { values: [{ type }] } }).exception.values[0].type).toBe(expected);
});

test("an error with no message of its own is not given one", () => {
  expect(cleanEvent({ message: undefined, exception: { values: [{ type: "TypeError", value: "Bella is lame" }] } }))
    .toEqual({ exception: { values: [{ type: "TypeError" }] }, contexts: {}, tags: {} });
});

test("a request keeps its address and browser, and loses its referrer, cookies, body and query", () => {
  expect(cleanEvent({ request: { url: "https://www.equine-sync.com/lessons?q=Bella", query_string: "q=Bella", cookies: "a=b", data: "Bella",
    headers: { "User-Agent": "Browser/1", Referer: "https://www.equine-sync.com/reset-password?token=abc" } } }).request)
    .toEqual({ url: "https://www.equine-sync.com/lessons", headers: { "User-Agent": "Browser/1" } });
});

test("fields no rule names are dropped, at every level", () => {
  const event = cleanEvent({ event_id: "1", extra: { a: 1 }, user: { id: "2" }, logentry: { message: "Bella" }, fingerprint: ["Bella"],
    server_name: "Bella", modules: {}, tags: { service: "equinesync-web", "DOMException.code": "Bella" },
    contexts: { state: { name: "Bella" }, trace: { trace_id: "t", span_id: "s", links: ["Bella"], status: "Bella said no", data: { "lcp.url": "Bella" } } },
    debug_meta: { images: [{ type: "sourcemap", debug_id: "d", code_file: "https://www.equine-sync.com/static/js/main.1.js?x=Bella", other: "Bella" }] } });
  expect(event).toEqual({ event_id: "1", tags: { service: "equinesync-web" }, contexts: { trace: { trace_id: "t", span_id: "s", data: {} } },
    debug_meta: { images: [{ type: "sourcemap", debug_id: "d", code_file: "https://www.equine-sync.com/static/js/main.1.js" }] } });
});

test("a kept field holding an object instead of plain text is dropped", () => {
  expect(cleanSpan({ op: "http.client", span_id: "s", data: { method: { note: "Bella" }, status_code: 200 } }))
    .toEqual({ op: "http.client", span_id: "s", data: { status_code: 200 } });
});

test.each([
  [{ op: "http.client", description: "GET /api/lessons?q=Bella" }, "GET /api/lessons"],
  [{ op: "http.client", description: "Bella /api/lessons" }, undefined],
  [{ op: "navigation.redirect", description: "/lessons?q=Bella" }, "/lessons"],
  [{ op: "mark", description: "Bella" }, undefined],
  [{ description: "Bella" }, undefined],
])("the span %j is described as %p", (span, expected) => {
  expect(cleanSpan(span).description).toBe(expected);
});

test("a timing's measurements and plain status stay", () => {
  const measurements = { inp: { value: 120, unit: "millisecond" } };
  expect(cleanSpan({ op: "ui.interaction.click", status: "ok", measurements })).toEqual({ op: "ui.interaction.click", status: "ok", measurements, data: {} });
  expect(cleanSpan({ status: "Bella said no" })).toEqual({ data: {} });
});

test("an event that cannot be stopped keeps only its id and kind", () => {
  expect(emptyEvent({ event_id: "1", type: "transaction", message: "Bella", extra: {} })).toEqual({ event_id: "1", type: "transaction" });
});

test("safely answers the fallback instead of throwing", () => {
  const clean = safely(() => { throw new Error("x"); }, (value) => ({ id: value.id }));
  expect(clean({ id: 1, note: "Bella" })).toEqual({ id: 1 });
  expect(safely((value) => value + 1, () => null)(1)).toBe(2);
});
