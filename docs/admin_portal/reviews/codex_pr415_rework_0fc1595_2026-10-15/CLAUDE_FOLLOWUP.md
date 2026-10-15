Codex returns REWORK for PR #415 at 0fc1595df0102c971ff15c6976a4e67334fa4b80. Keep auto-merge off.

1. R-415-01 (P2): disable Start over while MFA verification is pending. Currently it presents a disabled credentials form while the earlier request can still establish a session and navigate. Add deferred-response coverage: pending => Start over disabled/code step retained; success => normal safe redirect; retryable failure => controls usable again and idle Start over works. Do not change shared AuthContext/session policy to implement this bounded UI fix.
2. R-415-02 (P3): correct AdminLogin.jsx's comment, the P01-C packet, ADM-003's backlog status, and the matching handoff description. This change offers no new remembered device and passes false when challenged; existing AuthContext.login still forwards a saved device token, and the server may accept it. Keep policy unchanged and deferred to P01-D/D-03. Preserve an integration test or explicit evidence limitation for that behavior.

Run the focused regression tests and existing frontend suite/build, update affected evidence/counts, store this review with the substantive correction, and return the exact corrected head for delta review. Do not carry approval forward from this head. No policy decision or staging run is requested by these corrections.

Independent review results: 278 frontend tests, 14 guards, production build, six rendered desktop/mobile cases; actual router/AuthContext with synthetic API responses. #414 stored checksums 12/12; merge tree identity and N-414-01 tidy-up verified. The expected failing behavior is reproduced, despite the existing suite passing.

This review is not Founder acceptance, ADM-003 completion, APG-01 closure, a D-03 decision or deployment authorization. See REVIEW.md and the evidence receipts for exact limits.
