// P01-D (D-03): the one place the browser code reads the server's privileged-
// session verdict. The API names the refusal in the X-Privileged-Session
// response header (exposed cross-origin); the codes map to one wording used
// by the admin shell, the admin sign-in page and the second-factor card.
export const PRIVILEGED_SESSION_HEADER = "x-privileged-session";

export const SIGN_IN_AGAIN_TEXT = {
  enrolment_required: "This account must enrol an authenticator app before it can use the admin portal.",
  expired_idle: "Your admin session expired after 30 minutes without activity.",
  expired_absolute: "Your admin session reached its 12-hour limit.",
  revoked: "Your admin session has ended.",
  mfa_not_proven: "This sign-in did not complete the second factor.",
  no_session: "This sign-in has no admin session.",
  no_verdict: "This sign-in has no admin session.",
};

// The codes that mean "this sign-in cannot continue as an admin session";
// enrolment_required and step_up_required have their own screens.
export const SIGN_IN_AGAIN_CODES = new Set(["no_verdict", "no_session", "revoked", "expired_absolute", "expired_idle", "mfa_not_proven"]);

export function privilegedSessionCodeOfHeaders(headers) {
  const h = headers || {};
  const value = h[PRIVILEGED_SESSION_HEADER] || h[PRIVILEGED_SESSION_HEADER.toUpperCase()]
    || (typeof h.get === "function" ? h.get(PRIVILEGED_SESSION_HEADER) : null);
  return value ? String(value) : null;
}

export function privilegedSessionCode(err) {
  return privilegedSessionCodeOfHeaders(err?.response?.headers);
}

export function signInAgainText(code, fallback) {
  return SIGN_IN_AGAIN_TEXT[code] || fallback;
}
