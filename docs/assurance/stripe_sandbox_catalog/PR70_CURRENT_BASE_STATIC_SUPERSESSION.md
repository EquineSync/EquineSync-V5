> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# PR #70 Current-Base Static Supersession

Status: `CONTENT_REMEDIATION_BLOCKED_RETAINED_OPEN` in the V4 archive; carried here as the
boundary note the Gate 7 guard reads.

PR `#70` proposed a static Stripe sandbox catalog sync (`backend/core/stripe_catalog_sync.py`,
`backend/core/stripe_config.py`, `backend/scripts/sync_stripe_catalog.py`) and an assurance
report at `docs/assurance/stripe_sandbox_catalog/stripe_sandbox_catalog_assurance_report.md`.
None of those modules exist in V5. The current base superseded them with
`backend/core/billing_provisioning.py`, whose behaviour is pinned by
`backend/tests/test_phase15r_stripe_catalog.py` and documented in
`docs/PHASE_15A_ENV_PLACEHOLDERS.md`.

## Boundary

This note is static and non-runtime only. It authorizes none of the following:

- Stripe API calls
- Stripe live mode
- Stripe object mutation
- real payment mutation
- provider-live activity
- deployment
- production use
- public claims
- certification
- risk acceptance
- Gate 7 closure
- final package closure

Live Stripe activity in V5 happens only through the per-surface `STRIPE_LIVE_*` founder
readiness flags, one surface at a time, each with its own proof.
