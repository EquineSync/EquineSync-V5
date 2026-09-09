> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# Phase 15A: environment placeholders

`backend/.env.example` lists every variable with an empty value. Values that must never be
committed, logged, or echoed in a proof:

- The raw `STRIPE_API_KEY` value.
- Every `STRIPE_*_WEBHOOK_SECRET` value.
- `JWT_SECRET`, `RESEND_API_KEY`, `DOCUSIGN_PRIVATE_KEY`, and the Twilio credentials.

Catalog behaviour by environment:

- Production: `STRIPE_API_KEY` is required and every provisioned tier must resolve monthly
  and annual Price ids from the environment or the live map; each is retrieved from Stripe at
  boot. No Products/Prices are created at startup in production.
- Development and test: a missing key provisions the catalog rows with null Price ids and
  logs the gap; test-mode keys may create sandbox objects only through explicit scripts.
