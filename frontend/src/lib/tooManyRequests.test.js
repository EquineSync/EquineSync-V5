import { recentLinkSentence, tooManyMessage } from "./tooManyRequests";

const limited = (detail, headers = {}) => ({ response: { status: 429, data: { detail }, headers } });

test("not a 429: null, so the screen keeps its own words", () => {
  expect(tooManyMessage({ response: { status: 503, data: { detail: "Try again in 5 minutes." } } })).toBeNull();
  expect(tooManyMessage(new TypeError("offline"))).toBeNull();
});

test("the server's words when they name the wait", () => {
  expect(tooManyMessage(limited("Too many requests. Try again in 2 minutes."))).toBe("Too many requests. Try again in 2 minutes.");
});

test("Retry-After when the words don't name it", () => {
  expect(tooManyMessage(limited("private detail", { "retry-after": "1" }))).toBe("Too many requests. Try again in 1 second.");
  expect(tooManyMessage(limited(undefined, { "retry-after": "61" }))).toBe("Too many requests. Try again in 2 minutes.");
});

test("no wait named: the screen's fallback, never the server's other words", () => {
  expect(tooManyMessage(limited("private detail"))).toBe("Too many requests. Wait a moment, then try again.");
  expect(tooManyMessage(limited("private detail"), "Too many reset attempts.")).toBe("Too many reset attempts.");
  expect(tooManyMessage(limited("private detail", { "retry-after": "soon" }), null)).toBeNull();
});

test("other 429 text that happens to name a wait is never echoed", () => {
  expect(tooManyMessage(limited("Upstream says: try again in 5 minutes, call 555-0100"), null)).toBeNull();
  expect(tooManyMessage(limited("Too many requests. Try again in 5 minutes. Contact attacker@example.com"))).toBe(
    "Too many requests. Wait a moment, then try again.");
});

test("after a recovery request everyone reads which email to use and how long a link lasts", () => {
  expect(recentLinkSentence({ link_lasts_hours: 1 }, "reset")).toBe(" Use the most recent email from us: a reset link lasts 1 hour.");
  expect(recentLinkSentence({ link_lasts_hours: 48 }, "verification")).toBe(
    " Use the most recent email from us: a verification link lasts 48 hours.");
});

test.each([undefined, null, {}, { link_lasts_hours: 0 }, { link_lasts_hours: -1 }, { link_lasts_hours: 1.5 },
  { link_lasts_hours: "1 hour; call 555-0100" }, { message: "Use attacker.example" }])(
  "without a whole number of hours (%p) nothing is added, so the screen keeps today's words", (data) => {
  expect(recentLinkSentence(data, "reset")).toBe("");
});
