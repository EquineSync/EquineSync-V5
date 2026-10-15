# PR415 delta review — 8c3d40d

Reviewed `0fc1595df0102c971ff15c6976a4e67334fa4b80..8c3d40de709a8fd76e891c329bde8e508be680d4` in the clean admin-apg00 worktree. Read-only source review; the accompanying probe ran locally with JSDOM, real React/MemoryRouter and fake AuthContext, without network or credentials.

**R-415-01: resolved. No new actionable regression found in this delta.**

- `frontend/src/pages/admin/AdminLogin.jsx:91-96` now guards `startOver` while submitting, and `:236-244` disables the visible Start over control during verification. A pending verification keeps the code step visible until it settles, so it no longer silently returns to the credential form while that request can still establish a session.
- The independent exact-current-component probe confirmed pending Start over cannot switch forms, a delayed success still navigates to the dashboard, and a retryable code failure re-enables Start over, which then returns to credentials and clears the error. The delayed success is expected because the page keeps the original verification active; this correction does not claim to cancel authentication.
- The added deferred-promise regressions at `frontend/src/pages/admin/AdminLogin.test.jsx:138-203` cover the original race, delayed safe-redirect success, retryable failure and the pre-verification control state.
- The new `frontend/src/context/AuthContext.deviceToken.test.jsx:42-63` accurately records the inherited saved-device-token contract. It tests the real AuthProvider against a mocked API; it does not prove live server policy. Runtime comments now acknowledge the shared login still forwards an existing device token.
- `AuthContext.jsx`, `lib/api.js` and `backend/routes/auth.py` have identical Git blobs at both heads. No AuthContext or session-policy change accompanies this fix. MFA verification still passes `remember_device=false`; platform-role access and safe redirect behavior are unchanged by this delta.

Limits: this review did not run the full Jest/build/browser validation or any staging request. Parent reviewer owns those checks and the records-only changes. No repository files were edited.
