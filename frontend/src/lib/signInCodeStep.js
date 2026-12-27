// The second sign-in step has its own page: /login/verify (customer) and /admin/portal/login/verify (Admin Portal).
// The sign-in page hands the challenge over in router state only, never in the URL, a query string or storage.

export const LOGIN_PATH = "/login";
export const LOGIN_VERIFY_PATH = "/login/verify";

// The server's answers to POST /auth/mfa/verify that end the challenge (backend/routes/auth.py mfa_verify): an
// expired, spent or unknown challenge is 401 "Sign in again", and too many codes is 423. Another code cannot help,
// so the code page goes back to its sign-in page, which shows the text. A wrong code (401 "That code did not match")
// stays on the code page.
export const CHALLENGE_ENDED_MESSAGES = Object.freeze(["Sign in again", "Too many codes tried. Sign in again."]);

export const challengeEnded = (status, message) => status === 423 || message === "Sign in again";

// Only these texts are shown from router state; any other text there is never shown as a reason.
export const challengeEndedNotice = (state) =>
  (CHALLENGE_ENDED_MESSAGES.includes(state?.notice) ? state.notice : "");

export function signInErrorText(err) {
  const d = err?.response?.data?.detail;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => x?.msg).filter(Boolean).join(", ") || "Sign in failed";
  return "Sign in failed";
}
