> V5 operating reference, re-verified against the V5 source on 8 Sep 2026. The V4 archive remains the record of the original phase evidence; this file carries only what the current proofs and contract tests read.

# Multi-barn / multi-role gap report

## Current state (verified)

Tenancy is single-context: `core/tenancy.py` resolves one barn per user
(`return user.get("barn_id") or PRIMARY_BARN_ID`), route filters use `barn_filter(user, ...)`,
and the frontend checks `roles.includes(user?.role)`. Platform roles live on
`User.platform_role` and are SEPARATE from the barn-scoped `role` (`core/permissions.py`).
`core/account_memberships.py` now carries the `account_memberships` collection as a
compatibility mirror; `routes/invites.py` attaches existing users through
`upsert_invite_membership` (`accepted_existing_user`, `accepted_membership_id`).

## Founder decisions (Codex-approved and locked)

- Future collection name should be `account_memberships`.
- Users may hold multiple roles across facilities; a membership carries the role.
- Individual users may be active without being attached to an active facility.
- Onboarding should collect barn information as a possible sales lead.
  Facility search / lead capture should apply to all non-platform onboarding.
- Billing entitlements remain account/facility scoped.
- The free individual owner with one horse account is the standalone owner tier.
- Owner access shape: horse-specific, barn-wide, or both.
  Locked after report: horse-specific for launch.
- Locked after report: preserve `users.barn_id` and `users.role` mirrors through launch.
- Standalone individual-owner account ids should be generated, never raw user ids
  (`generated_individual_owner_account_id`).
- Future `account_memberships` should not replace `platform_role`; platform authority stays
  on the user.

## Ordering

Do not start Build-Next-4 existing-user invite acceptance until `account_memberships` exists
with indexes and a backfill (`ensure_account_membership_indexes`,
`backfill_account_memberships_from_users`). That precondition is now met in V5.

## Cutover options

- Option A — Preserve `users.barn_id` and `users.role` through launch as compatibility
  mirrors while memberships are introduced additively.
- Option B — Stop using `users.barn_id` / `users.role` for authorization and read
  memberships only. Very high blast radius: every `barn_filter` caller, the frontend role
  gates, seeds, and proofs.

Recommendation, locked: Preserve `users.barn_id` and `users.role` as compatibility mirrors
through
launch; move readers to memberships one surface at a time behind proofs.
