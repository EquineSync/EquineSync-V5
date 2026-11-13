> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# RF5: Web enrollment and account health

## Enrollment paths (verified in `frontend/src/lib/enrollmentPaths.js`)

- Facility signup for barn owners and admins, with facility setup at `/setup/facility`.
- Marketplace signup for trainers, service providers, and horse owners. Since FD-2026-11-12-01
  (12 Nov 2026, `docs/FOUNDER_DECISIONS_2026-11-12.md`) every public sign-up role is stored with
  `role_status` `active`. `pending_review` remains on accounts held before that decision, and
  `rejected` on accounts an admin rejected (`routes/admin_review.py`); both are still refused
  outside the paths that finish signing up.
- A **limited seven-day individual-owner trial** (`limited_individual_owner_trial`) for a
  standalone owner with one horse; it converts through Stripe Checkout or stays on the free
  individual-owner tier.
- Riders, guardians, and staff without an invite are directed to their barn or trainer:
  they do not self-enrol into a facility.
- **Leasee access is recorded as invite-only** from the horse owner or the horse's assigned
  trainer (`leasee_invite_rule`); the landing copy names the rule and grants nothing itself.

## Required sign-up fields per path (FD-2026-09-09-06)

Decided 9 Sep 2026 and enforced server-side by `core/signup_requirements.py` on
`POST /auth/signup`; the sign-up page collects the same fields before the account is created.

- **Every decided path:** name, email, password, phone, country, state or province, and
  explicit consent to the Terms of Service and the Privacy Policy (stored as
  `signup_consent` with the policy versions and timestamp).
- **Horse owner:** horse name, relationship to the horse (owner, co-owner, lessee,
  authorized agent, rider, guardian, staff), stable or facility association if applicable.
  The limited individual-owner trial is this path; the facility, trainer, or provider it
  names is the association.
- **Trainer:** business or individual display name, facility affiliation, service area,
  role type (independent, facility trainer, clinician).
- **Barn owner / facility:** facility legal or display name, physical address, facility
  role authority (owner, manager, authorized agent).
- **Service provider:** provider type (veterinarian, farrier, body worker, dentist, hauler,
  other), billing identity (individual or business), service area, and a credential or
  license number when the provider type is veterinarian or farrier.
- **Rider:** unchanged; invite-first with the limited fallback, birthdate age gate only.

A request missing any of these is refused with `422 signup_fields_required`, naming every
missing field; the refusal is audited and creates nothing. Review gating (FD-07) was left
unchanged by this rule and was removed later, by FD-2026-11-12-01 (12 Nov 2026): trainers, barn
owners, and service providers are now `active` at once.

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

## FD-2026-09-09-30 (10 Sep 2026)

The main selector now lists the founder's thirteen profile types in order; riders over 18 and parents or guardians enroll publicly into the limited trial with their facility contact; staff stay invite-first with the limited individual-owner fallback. See `docs/SIGNUP_PROFILE_TYPES.md`.
