// FF-30-R009 PR B: what an amendment's refusal says, for barn management (AgreementAmendments) and for the signer
// (AmendmentDecision). The amendment routes refuse in plain words (core/agreement_amendments.py), and those words are
// said as they are. A 404 with only the router's "Not Found" (the switches went off) is not available now.
export const UNAVAILABLE = "Amendments aren't available here now.";

export function amendmentRefusal(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail.message === "string") return detail.message;
  if (typeof detail === "string" && detail.trim() && detail !== "Not Found") return detail;
  if (err?.response?.status === 404) return UNAVAILABLE;
  return fallback;
}
