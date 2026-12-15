/* What the website and the phone shell may send to Sentry.

   A report says what failed and where, and nothing a person wrote: the privacy page says crash reports do not carry
   the content of records. A name inside a sentence, a button's label or an address cannot be recognised, so nothing
   here looks for one. Each function keeps the fields named below and drops the rest, so a field a later SDK adds
   stays out until it is named here. The API follows the same rule in backend/core/monitoring.py.

   None of these functions may throw while a report is being prepared: the SDK answers a failed hook by sending a
   second report that skips beforeSend. `safely` is how monitoring.js calls them. */

const MASKED = ":value";
const FILTERED = "[Filtered]";

// The two texts the monitoring proof sends. Any other message may quote a person, so it goes as a whole.
export const PROOF_MESSAGES = Object.freeze({
  web: "EquineSync web Sentry proof event",
  native: "EquineSync native Sentry proof event",
});
const FIXED_MESSAGES = new Set(Object.values(PROOF_MESSAGES));

const EVENT_FIELDS = new Set([
  "event_id", "type", "timestamp", "start_timestamp", "platform", "level", "release", "dist", "environment", "sdk",
  "sdkProcessingMetadata", "measurements", "transaction_info",
  // cleaned below before they are kept
  "message", "exception", "breadcrumbs", "spans", "contexts", "request", "tags", "transaction", "debug_meta",
]);
const TAGS = ["service", "platform", "proof_hash", "triggered_by", "event.origin", "event.environment"];
const CONTEXTS = {
  device: ["model", "model_id", "family", "brand", "manufacturer", "arch", "simulator"],
  os: ["name", "version", "build"],
  app: ["app_identifier", "app_version", "app_build"],
};
const TRACE_FIELDS = ["trace_id", "span_id", "parent_span_id", "op", "origin"];
const SPAN_FIELDS = [
  ...TRACE_FIELDS, "start_timestamp", "timestamp", "exclusive_time", "is_segment", "segment_id",
];
const FRAME_FIELDS = ["function", "lineno", "colno", "in_app"];
const CRUMB_FIELDS = ["type", "category", "level", "timestamp", "event_id"];
const DATA_FIELDS = [
  "type", "method", "http.method", "http.request.method", "status_code", "http.response.status_code",
  "sentry.op", "sentry.origin", "sentry.source", "sentry.sample_rate", "sentry.exclusive_time",
  "release", "environment", "user_agent.original",
];
const ADDRESS_FIELDS = ["url", "http.url", "url.full", "url.path", "from", "to", "transaction"];

const isObject = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const isPlain = (value) => ["string", "number", "boolean"].includes(typeof value);
const fits = (pattern, value) => typeof value === "string" && pattern.test(value);
const list = (value) => (Array.isArray(value) ? value : []);
const pick = (source, fields) => (isObject(source)
  ? Object.fromEntries(fields.filter((key) => isPlain(source[key])).map((key) => [key, source[key]])) : {});

/* Addresses. No query or fragment ever: a reset or invitation link carries its proof there, and a search its words.
   In a path, an id and a fixed lower-case route word stay; a file name, an email address, a token or a typed word
   with a capital, a digit or a space does not. */
const UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
// With a prefix (barn_, ai_src_) an id may be short, but ten digits and no letter is a phone number.
const ID = new RegExp(`^(?:[0-9a-f]{20,32}|(?:[a-z]+_){1,3}(?=[0-9]*[a-f])[0-9a-f]{10,32}|(?:[a-z]+_){0,3}${UUID}|\\d{1,6})$`);
const ROUTE_WORD = /^[a-z][a-z_-]{0,47}$/;
const BUILT_FILE = /^\/static\/(?:js|css|media)\/[\w.-]+$/;
// The part after these is never a fixed word: a share link's working token, and a requirement key a barn may name.
const TOKEN_PARENT = "shared-horse-document";
const KEYED_PARENTS = new Set(["documents"]);
const OWN_HOST = /(?:^|\.)equine-sync\.com$|^(?:localhost|127\.0\.0\.1)$/;

const cleanSegment = (segment, parent) => {
  if (!segment || segment === MASKED) return segment;
  if (parent === TOKEN_PARENT) return MASKED;
  if (ID.test(segment)) return segment;
  return ROUTE_WORD.test(segment) && !KEYED_PARENTS.has(parent) ? segment : MASKED;
};
const cleanPath = (path) => {
  if (BUILT_FILE.test(path)) return path;
  // An empty part (a doubled slash) must not hide what came before it.
  let parent = "";
  return path.split("/").map((segment) => {
    const cleaned = cleanSegment(segment, parent);
    if (segment) parent = segment.toLowerCase();
    return cleaned;
  }).join("/");
};

// Any word before a colon parses as a scheme ("Bella: lame"), so only these are addresses.
const SCHEME = /^(?:https?|wss?|capacitor|data|blob|about|file|(?:chrome|moz|safari-web)-extension):$/;
const ownHosts = () => {
  const hosts = [globalThis.location?.hostname];
  try { hosts.push(new URL(process.env.REACT_APP_BACKEND_URL).hostname); } catch { /* no API address in this build */ }
  return hosts;
};

/** An address with only its route: ours keep their cleaned path, anyone else's only the host. */
export const cleanUrl = (value) => {
  if (typeof value !== "string" || !value) return undefined;
  const relative = value.startsWith("/") && !value.startsWith("//");
  if (relative) return cleanPath(value.split(/[?#]/)[0]);
  let url;
  try { url = new URL(value); } catch { return FILTERED; }
  if (url.protocol === "app:") return `app://${cleanPath(url.pathname)}`;       // the shell's rewritten script address
  if (!SCHEME.test(url.protocol)) return FILTERED;
  if (!url.hostname) return url.protocol;                                         // data:, blob:, about:
  const origin = `${url.protocol}//${url.host}`;                                  // never a user name or a password
  return OWN_HOST.test(url.hostname) || ownHosts().includes(url.hostname) ? origin + cleanPath(url.pathname) : origin;
};

const cleanData = (data) => {
  const kept = pick(data, DATA_FIELDS);
  for (const key of ADDRESS_FIELDS) {
    const address = cleanUrl(data?.[key]);
    if (address !== undefined) kept[key] = address;
  }
  return kept;
};

/** A step before an error: what kind, when and which route. Never the element's label or a console line's text. */
export const cleanBreadcrumb = (crumb) => ({ ...pick(crumb, CRUMB_FIELDS), data: cleanData(crumb?.data) });

// A request's text is "METHOD address", a page's is its path. Any other span may be named after an element's label.
const spanText = (op, description) => {
  if (typeof description !== "string") return undefined;
  if (op.startsWith("http")) {
    const [method, address] = description.split(" ");
    return /^[A-Z]{3,7}$/.test(method) && address ? `${method} ${cleanUrl(address)}` : undefined;
  }
  return /^(?:pageload|navigation|resource)/.test(op) ? cleanUrl(description) : undefined;
};
const STATUS = /^[a-z_]{1,40}$/;

/** A timing record, whether it travels inside a page's report or on its own. */
export const cleanSpan = (span) => {
  const kept = { ...pick(span, SPAN_FIELDS), data: cleanData(span?.data) };
  if (isObject(span?.measurements)) kept.measurements = span.measurements;         // numbers with a unit
  if (fits(STATUS, span?.status)) kept.status = span.status;
  const text = spanText(String(span?.op || ""), span?.description);
  if (text) kept.description = text;
  return kept;
};

/* A browser's stack text begins with the error's message, and the SDK reads a later line of that message as a frame if
   it looks like one. So a frame that names a file is kept only when that is a placeholder, an address or a built file of ours.
   The phone shell shortens our files to /static/... on Android and app:///static/... on iOS, and any other file of
   those two shapes may be words from a message. The function's name stays only beside a built script of ours. */
const SCRIPT = /^(?:(?:https?|capacitor|app):\/\/[^/]*)?\/static\/js\/[\w.-]+$/;
const CODE_NAME = /^(?:(?:new|async|get|set) )?[\w$.<>/#*]{1,120}(?: \[as [\w$]{1,60}\])?$/;
const SHORTENED = /^app:|^(?![a-z-]+:)/;
const PLACEHOLDER = /^(?:<anonymous>|\[native code\]|native)$/;
const cleanFile = (file) => {
  if (PLACEHOLDER.test(file)) return file;
  if (SHORTENED.test(file) && !BUILT_FILE.test(file.replace(/^app:\/\//, ""))) return FILTERED;
  return cleanUrl(file);
};
const cleanFrame = (frame) => {
  const kept = pick(frame, FRAME_FIELDS);
  if (typeof frame?.filename === "string") kept.filename = cleanFile(frame.filename);
  if ("function" in kept && !(fits(SCRIPT, kept.filename) && fits(CODE_NAME, kept.function))) kept.function = "?";
  return kept;
};
const ERROR_TYPE = /^(?:React ErrorBoundary )?[A-Za-z_$][\w$]{0,60}$/;
const cleanException = (raised) => {
  const kept = { type: fits(ERROR_TYPE, raised?.type) ? raised.type : "Error" };
  if (isObject(raised?.mechanism)) {
    kept.mechanism = pick(raised.mechanism, ["type", "handled", "synthetic", "exception_id", "parent_id", "is_exception_group"]);
  }
  const frames = list(raised?.stacktrace?.frames).map(cleanFrame).filter((frame) => frame.filename !== FILTERED);
  if (frames.length) kept.stacktrace = { frames };
  return kept;
};

const cleanContexts = (contexts) => {
  const kept = {};
  for (const [name, fields] of Object.entries(CONTEXTS)) {
    const named = pick(contexts?.[name], fields);
    if (Object.keys(named).length) kept[name] = named;
  }
  if (isObject(contexts?.trace)) {
    const { status, data } = contexts.trace;
    kept.trace = { ...pick(contexts.trace, TRACE_FIELDS), data: cleanData(data) };
    if (fits(STATUS, status)) kept.trace.status = status;
  }
  return kept;
};

const userAgent = (headers) => (typeof headers?.["User-Agent"] === "string" ? { "User-Agent": headers["User-Agent"] } : {});

/** An error or a page's timing report, changed in place: what failed and where, and nothing a person wrote. */
export const cleanEvent = (event) => {
  for (const key of Object.keys(event)) if (!EVENT_FIELDS.has(key)) delete event[key];
  if (event.message && !FIXED_MESSAGES.has(event.message)) event.message = FILTERED;
  if (event.exception) event.exception = { values: list(event.exception.values).map(cleanException) };
  if (event.breadcrumbs) event.breadcrumbs = list(event.breadcrumbs).map(cleanBreadcrumb);
  if (event.spans) event.spans = list(event.spans).map(cleanSpan);
  event.contexts = cleanContexts(event.contexts);
  event.tags = pick(event.tags, TAGS);
  if (event.request) {
    // The referrer goes too: the page before this one can be a reset link.
    event.request = { url: cleanUrl(event.request.url), headers: userAgent(event.request.headers) };
  }
  if (event.transaction) event.transaction = cleanUrl(event.transaction);
  if (event.debug_meta) {
    event.debug_meta = { images: list(event.debug_meta.images).map((image) => ({
      ...pick(image, ["type", "debug_id"]), code_file: cleanFile(String(image?.code_file)),
    })).filter((image) => image.code_file !== FILTERED) };
  }
  return event;
};

/** For an event that can no longer be stopped: nothing but its id and kind. */
export const emptyEvent = (event) => {
  for (const key of Object.keys(event)) if (key !== "event_id" && key !== "type") delete event[key];
  return event;
};

/** `clean` that answers `fallback` instead of throwing (see the note at the top). */
export const safely = (clean, fallback) => (...args) => {
  try { return clean(...args); } catch { return fallback(...args); }
};
