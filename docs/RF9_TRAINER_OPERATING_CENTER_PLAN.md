> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# RF9: Trainer operating center plan

## Built

`GET /trainer/operating-center` (`routes/trainer_operating_center.py`, facility-gated) reads
the trainer's own lessons, training rows, training plans, assigned horses, and riders by
stable id. The trainer dashboard renders it; the trainer intake shell stays separate and
ungated (Build-Next-13G).

## Deferred by design

- Trainer package/billing truth: **trainer package/billing truth belongs in RF9 or RF12**;
  the operating center shows no **billing/payment truth**. Trainer packages and Stripe
  Connect collection shipped separately (`routes/trainer_billing_packages.py`) and stay out
  of this read model.
- The multi-facility trainer context: a trainer working at several barns needs the
  **account-membership/grant work** (`core/account_memberships.py`, provider-style grants)
  before the center can span facilities; until then it reads the trainer's single active
  facility.

These two rows are recorded as `deferred` in the RF9 proof, never as blocked.
