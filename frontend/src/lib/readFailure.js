// FF-10-R009: why a read didn't answer. A refusal (403/404) is said in neutral words, with no reason named and no
// connection hint; anything else is a failed read, which offers Try again.
// FF-01-R006 (R006-1b, R006-1c-2), the lead (24 Nov 2026): "A 401 means the same thing on every screen: clear what was
// shown and say "Sign in again to see this." A 403 or 404 and a plain failure stay exactly as each screen has them
// today." A 401 means the sign-in has ended: it is neither a refusal nor a failed read.
// This is the one answer a read's catch asks for: "signedOut" (401), "refused" (403/404) or "failed" (anything else).
// A caller handles all three on purpose: one that only compares with "refused" would say an ended sign-in as a failed
// read. There is no second name with a 401 as a failed read (failureKind went with its last caller, pages/Health.jsx).
export const readFailure = (err) => {
  const status = err?.response?.status;
  if (status === 401) return "signedOut";
  return [403, 404].includes(status) ? "refused" : "failed";
};
