// FF-30-R009 PR B: what an amendment's refusal says, for barn management (AgreementAmendments) and for the signer
// (AmendmentDecision). The amendment routes refuse in plain words (core/agreement_amendments.py), and those words are
// said as they are. A 404 saying only "Not found", in any case (a switch is off: the router's own, or a route's), is
// said as `unavailable`, in words for what can't be reached.
export const UNAVAILABLE = "Amendments aren't available here now.";

export function amendmentRefusal(err, fallback, unavailable = UNAVAILABLE) {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail.message === "string") return detail.message;
  if (typeof detail === "string" && detail.trim() && detail.trim().toLowerCase() !== "not found") return detail;
  if (err?.response?.status === 404) return unavailable;
  return fallback;
}
