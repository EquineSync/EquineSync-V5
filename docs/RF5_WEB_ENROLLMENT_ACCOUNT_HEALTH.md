> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# RF5: Web enrollment and account health

## Enrollment paths (verified in `frontend/src/lib/enrollmentPaths.js`)

- Facility signup for barn owners and admins, with facility setup at `/setup/facility`.
- Marketplace signup for trainers, service providers, and horse owners, with `role_status`
  `pending_review` for roles that need admin review (`routes/admin_review.py`).
- A **limited seven-day individual-owner trial** (`limited_individual_owner_trial`) for a
  standalone owner with one horse; it converts through Stripe Checkout or stays on the free
  individual-owner tier.
- Riders, guardians, and staff without an invite are directed to their barn or trainer:
  they do not self-enrol into a facility.
- **Leasee access is recorded as invite-only** from the horse owner or the horse's assigned
  trainer (`leasee_invite_rule`); the landing copy names the rule and grants nothing itself.

## Account health

- `/auth/me` carries `facility_status` and `dunning_status` so the shell can show the
  facility-disabled and staged-dunning banners (`core/tenancy.py`, `core/dunning.py`).
- The horse-owner continuity carve-out applies at every dunning stage.
- Subscription state for the account comes from `/subscriptions/me`, which never exposes
  raw Stripe identifiers.

## Boundaries

RF5 records the enrollment entry points and account-health signals. It does not define
the horse access model: **RF7 owns the real invite/grant model** (owner-safe projections,
guardian links, provider grants), and RF7's report lists the enrollment depth that stays
deferred (limited trial depth and leasee depth remain explicit, not implied).
