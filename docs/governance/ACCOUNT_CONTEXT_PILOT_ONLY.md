# Account Context Pilot-Only Decision

Date: 2026-09-02

Status: Active V5 governance note.

## Decision

`backend/core/account_context.py` and `backend/core/account_memberships.py` remain a read-only pilot and compatibility layer. They are not the authoritative auth, tenancy, invite, billing, owner-projection, or route-guard scoping source for V5.

The authoritative launch scoping mirrors remain the existing guarded fields and route-level enforcement paths, including `users.barn_id`, `users.role`, current tenancy helpers, existing invite acceptance behavior, current billing workspace rules, existing owner projections, and explicit route guards.

## Rationale

The account-context and membership helpers are real wired code, but their own contracts preserve compatibility with current V5 launch behavior. Promoting them to the authoritative scoping layer would require a larger coordinated change across authentication, route guards, invite acceptance, billing ownership, owner-visible projections, provider access, and migration/backfill handling.

That promotion is intentionally out of scope for this P0 remediation item. A partial promotion would create the same ambiguous middle state this note resolves.

## Allowed Use

The pilot layer may continue to:

- Project read-only account context for selected surfaces.
- Mirror current user/barn/role data into compatibility membership rows.
- Support future migration planning and non-authoritative UI context selection.
- Provide fallback projections where explicitly documented by the calling route.

## Prohibited Interpretation

Until a later Founder-reviewed PR explicitly promotes this layer, the presence of `account_memberships` rows or active account-context projections must not be treated as:

- Proof of route authorization.
- Permission to bypass `users.barn_id` / `users.role` compatibility mirrors.
- Authority to change invite acceptance behavior.
- Authority to change billing ownership or Stripe workspace selection.
- Authority to broaden owner, provider, staff, or platform-admin visibility.
- Production authorization, deployment approval, public-launch readiness, or final closure.

## Promotion Gate

Any future promotion to authoritative scoping must include, in the same PR or explicitly linked gated PR set:

- Route-guard migration coverage for affected surfaces.
- Auth and token-claim compatibility proof.
- Invite acceptance and role/status transition proof.
- Billing workspace and owner-subscription proof.
- Owner projection and provider access isolation proof.
- Backfill and rollback plan for existing `users` and `account_memberships` rows.
- Static or integration tests that fail closed when a route has no authoritative scope.

Until those gates are satisfied, V5 treats account context as pilot-only.
