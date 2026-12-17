// #1587 PR 5b (IDENTITY_FEATURES=terms_hold): a person with no Terms agreement on record is held until they agree. The
// server refuses them every route but its allowed ones (core/terms_prompt.py: sign-in and sign-out, password, sessions,
// two-step sign-in, a missing date of birth, data export, account deletion, turning off push notifications, and the
// customer portal for a paid plan), with these exact words, and /auth/me says so (terms_status.held).
// components/TermsGate.jsx shows the agreement in the page's place; the write queue keeps work the hold refuses
// waiting until the person agrees.

// The server's refusal, word for word (backend/tests/test_terms_hold.py checks this copy against it).
export const TERMS_HOLD_REFUSAL =
  "Please agree to the Terms of Service and Privacy Policy to continue. If you can't agree here, sign in on the web to read them and agree.";

// What a queued write says while it waits for the person to agree.
export const TERMS_HOLD_WAITING = "Waiting until you agree to the Terms of Service and Privacy Policy.";

// The pages a held person may still open: the agreement itself, and their data (download it, sign out everywhere,
// delete the account). Each is a whole path, never a fragment of another.
export const TERMS_HOLD_PATHS = ["/agree", "/settings/your-data"];

export const allowedWhileTermsHeld = (pathname) =>
  typeof pathname === "string" && TERMS_HOLD_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));

export const isTermsHoldRefusal = (error) =>
  error?.response?.status === 403 && error?.response?.data?.detail === TERMS_HOLD_REFUSAL;

// lib/api.js says a request was refused by the hold; a session that started before the hold re-reads the account.
export const TERMS_HOLD_EVENT = "equine:terms-hold";
