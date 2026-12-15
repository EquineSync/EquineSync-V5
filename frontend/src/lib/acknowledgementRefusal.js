// FF-30-R002 PR B: what an acknowledgement's refusal says, for the person answering it (AcknowledgementPane) and for
// management offering it (AcknowledgementOffer). The lead's review of #1962: a refusal is said in the server's own
// words, a code's message or a refusal (403) said as plain words (the facility gate's: a read-only barn, core/tenancy
// READ_ONLY_DETAIL), never "Try again", which can't work then. A 404 without its own words (the switch went off, or
// the request isn't there) is not available now. Other plain words (a sign-in answer's, "Not authenticated") are for
// the app, not the person (review 9).
export const UNAVAILABLE = "This acknowledgement isn't available in the app now.";

export function refusalWords(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail.message === "string") return detail.message;
  if (err?.response?.status === 404) return UNAVAILABLE;
  if (err?.response?.status === 403 && typeof detail === "string" && detail.trim()) return detail;
  return fallback;
}
