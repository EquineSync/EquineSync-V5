// FF-03-R007: a limited sign-in or recovery request says how long to wait. The server's 429 names the wait in its
// message and in Retry-After (seconds); a screen shows that rather than a generic failure. A 429 that names no wait
// gets the screen's own words (`fallback`). Not a 429: null, so the screen keeps its own message.
// Only the server's own wording is shown word for word; any other 429 text (a proxy's, a provider's) is never echoed.
const SERVER_WAIT = /^Too many [a-z ]+\. Try again in \d+ (seconds?|minutes?)\.$/i;

// FF-03-R007: after a recovery request the server (with its switch on) says how long a link lasts; every caller gets the
// same sentence, whether the address has an account and whether mail went out now. Without it: "" (today's words).
export function recentLinkSentence(data, kind) {
  const hours = Number(data?.link_lasts_hours);
  if (!Number.isInteger(hours) || hours < 1) return "";
  return ` Use the most recent email from us: a ${kind} link lasts ${hours === 1 ? "1 hour" : `${hours} hours`}.`;
}

export function tooManyMessage(err, fallback = "Too many requests. Wait a moment, then try again.") {
  const response = err?.response;
  if (response?.status !== 429) return null;
  const detail = response?.data?.detail;
  if (typeof detail === "string" && SERVER_WAIT.test(detail)) return detail;
  const seconds = Number(response?.headers?.["retry-after"]);
  if (Number.isFinite(seconds) && seconds > 0) {
    const minutes = Math.ceil(seconds / 60);
    const wait = seconds < 60 ? `${seconds} second${seconds === 1 ? "" : "s"}` : `${minutes} minute${minutes === 1 ? "" : "s"}`;
    return `Too many requests. Try again in ${wait}.`;
  }
  return fallback;
}
