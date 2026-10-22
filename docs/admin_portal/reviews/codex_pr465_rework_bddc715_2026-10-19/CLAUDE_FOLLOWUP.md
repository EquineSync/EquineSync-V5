# Claude follow-up — PR #465 at bddc715

**REWORK. Keep auto-merge off.** Review applies to `bddc7152bed8bed366f8c913bcb69f187ee8b1b2`, base `65b550e8affae2f99d3e55cdf04797b611efa783`.

Eight findings, with repair detail and probes in REVIEW.md:

1. R-465-01 (P1): apply the ten-minute step-up to the explicit accepted sensitive-action inventory; the older implemented audit list omits real critical mutations and invoice automation.
2. R-465-02 (P2): inventory top-level mounted routers too; push-proof/send-me still accepts platform authority on a no-session token.
3. R-465-03 (P1): atomically consume single-use recovery codes across step-up/sign-in consumers; concurrent requests currently reuse and restore accepted codes.
4. R-465-04 (P1): make reset failure/reconciliation durable and invalidate old credentials regardless of partial failure. Real-app evidence shows an old refresh token regaining privilege after new-factor enrollment.
5. R-465-05 (P1): fix the actual Sign in again flow; preserved ordinary tokens cause a role-only redirect back to the refusal page, including after first enrollment.
6. R-465-06 (P2): expose the safe session-verdict response header under CORS, or use a stable body code; browser-visible step-up signaling currently fails across origins.
7. R-465-07 (P2): repair and subprocess-test the exact documented reset command; the backend-directory module invocation cannot import the new root-level file.
8. R-465-08 (P2): implement or accurately document/test the actual recovery replacement procedure; enabled MfaCard has no restart-enrollment control or settings-surface step-up prompt.

N-465-01: contextualize remembered-device copy and stale policy comments. N-465-02: distinguish attempted denial audit writes from verified persistence.

76 submitted backend tests and 69 submitted frontend tests pass independently, but the additional probes reproduce these failures. Backend non-regression CI also failed; use the included diagnostics and repair without weakening guards or replacing behavioral proof with universal fake verdicts. Return exact head, full dispositions, regression results and preserved evidence. No new Founder decision is required for these D-03 repairs. No packet acceptance, gate closure, live reset, or deployment is authorized by this review.
