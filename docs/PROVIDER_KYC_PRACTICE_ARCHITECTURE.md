# Provider KYC and Connected Accounts: practice-aware architecture

Date: 2026-09-08

Status: `KYC-1 BUILT, KYC-2 BUILT, KYC-3 BUILT` — KYC-1 (individual payout eligibility, §3.3, §3.4 for individuals, §4.1 status, §4.2 for individuals) is implemented in `core/provider_kyc.py`, the two individual Connect routers, and `routes/admin_billing_actions.py`, with tests in `backend/tests/test_provider_kyc_eligibility.py`. KYC-2 (practices and memberships, §3.1, §3.2, the practice half of §3.4 and §4.1, kind `practice` in §4.2, the §5 flag) is implemented in `core/provider_practices.py` and `routes/provider_practices.py`, with tests in `backend/tests/test_provider_practices.py`, and is off in every environment until `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` is set. Practice-as-payee (KYC-3, §3.5) is implemented in `core/provider_payee.py`, the invoice, checkout, and refund paths of `routes/service_provider_payments.py`, and the practice fee-tier and provider-invoice visibility routes of `routes/admin_billing_actions.py`, with tests in `backend/tests/test_provider_practice_payee.py`; with the flag off every invoice is still billed by the individual practitioner. Founder decision of 8 Sep 2026 (expanded launch scope, item 3): individual provider Connected Accounts are launch-required; the practice-level payout architecture is launch-required if any launch provider is a clinic, farrier group, or multi-practitioner business, and otherwise may stay disabled behind a feature flag but must be designed. This document is that design; the built slices are marked in §6.

Source policies: the founder's *EquineSync Provider Onboarding, Connected Accounts, and KYC Policy* (Legal-Payee Principle, D1–D4) and *Provider Payments and Platform Fee Policy*, both adopted 6 Sep and implemented for individuals in PRs #25, #27, #29, #34, #40.

## 1. What exists today (verified from source)

| Concern | Today | Where |
| --- | --- | --- |
| Connected Account | One Stripe Connect Express account **per provider user**, created at onboarding with `business_type` individual or company (D4). Stored on the user row: `stripe_connect_account_id`, `stripe_connect_status`, `stripe_connect_business_type`, `stripe_connect_created_at`. Trainers have the same shape on their own rows; barns have it on the `barns` row. | `routes/service_provider_payments.py`, `routes/trainer_billing_packages.py`, `routes/billing.py` |
| Status model | Four values derived from Stripe's `charges_enabled` / `payouts_enabled`: `not_started`, `pending`, `active`, `restricted`. | `core/provider_payments.py` (`connect_status_from_account`) |
| Payee at invoice time | Always the individual provider user's account: the destination charge's `transfer_data.destination` is the invoicing user's `stripe_connect_account_id`. | `routes/service_provider_payments.py` checkout |
| Fee tier | Per user (`provider_billing_tier`, enterprise override), admin-assigned. | `core/provider_payments.py`, `routes/admin_billing_actions.py` |
| Status sync | `account.updated` webhook per surface updates the four-value status. No requirements, deadlines, or disabled reasons are stored. | the three webhook routers |
| Admin view | Fee-tier assignment only. No KYC/onboarding view, no override, no review path. | `routes/admin_billing_actions.py` |
| Step-up verification | None. If Stripe raises new requirements, the status flips to `restricted` and nothing tells the provider what to do. | — |
| Practice / group | No concept. Two practitioners at one clinic each onboard their own account and invoice separately; the clinic cannot be the payee. | — |

## 2. Requirements from the decision, mapped

| Requirement | Design element |
| --- | --- |
| Individual provider Connected Accounts | Kept as is; gains the richer eligibility status (§3.3) so individuals and practices share one model. |
| Practice / business Connected Account option | New `provider_practices` collection with its own Connect Express account of `business_type: company` (§3.1). |
| Authorized Representative concept | A named membership role with an attestation record; the only role that may create or re-onboard the practice account or change its payout details (§3.2). |
| Practitioner-to-practice membership | New `provider_practice_memberships` collection (§3.2). |
| Payout eligibility status | A seven-state status per account, individual or practice, with reasons and Stripe requirements snapshot (§3.3). |
| Onboarding status visibility | Provider-facing status endpoints extended with eligibility, outstanding requirements, and the next action (§4.1). |
| Admin review and override path | Platform-billing-authority endpoints to view KYC state, record a review, and override eligibility with reason, audit, and expiry (§4.2). |
| Step-up verification handling | `account.updated` requirements and deadlines drive the status; the provider is notified with a fresh onboarding link; money movement pauses only when Stripe pauses it (§3.4). |
| Feature flag | `PROVIDER_PRACTICE_ACCOUNTS_ENABLED`, default off. With it off, every practice route returns 404 and payee resolution is unchanged (§5). |

## 3. Data model

### 3.1 `provider_practices`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | `prac_<uuid>` |
| `barn_id` | string | Tenancy stamp like every other collection (`stamp_barn`); a practice belongs to the primary barn's platform scope, not to a customer barn. |
| `name`, `legal_name` | string | Legal name is what Stripe verifies. |
| `business_type` | `"company"` | Fixed. A sole proprietor is an individual account, not a practice. |
| `category` | `vet` / `farrier` / `service` | Same categories as grants (`PROVIDER_CATEGORY_BY_ROLE`). |
| `stripe_connect_account_id` | string or null | Created by the Authorized Representative. |
| `stripe_connect_status` | 4-value | Kept for compatibility with the existing status readers. |
| `payout_eligibility` | object | §3.3 |
| `authorized_representative` | object | `{user_id, full_name, title, attested_at, attestation_version}`; the person who accepted Stripe's terms on the practice's behalf. |
| `created_by`, `created_at`, `updated_at` | | |

### 3.2 `provider_practice_memberships`

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | |
| `practice_id`, `user_id` | string | Unique together. |
| `role` | `owner` / `authorized_representative` / `practitioner` / `billing` | `owner` and `authorized_representative` may manage the account; `practitioner` may invoice on the practice's behalf; `billing` may read invoices and payouts. |
| `status` | `invited` / `active` / `suspended` / `left` | Only `active` counts for payee resolution. |
| `invited_by`, `invited_at`, `joined_at`, `ended_at` | | |

Rules: a user may belong to several practices (locum vets do); a practice needs at least one `active` `authorized_representative` before its account can be created; removing the last one freezes the practice's payee eligibility to `restricted` with reason `no_authorized_representative` until another attests.

As built (KYC-2): the creator of a practice is its first `owner`, `active` at once. Every other member is `invited` by an owner or Authorized Representative and becomes `active` only by accepting the invitation themselves (`POST .../members/accept`); a manager can suspend, reactivate, re-role, or remove a member, and a member can leave, each audited. `authorized_representative` is never assigned by invitation: it is earned by attesting (`POST .../authorized-representative`, with the person's name, title, and explicit acceptance, recorded on the membership with an attestation version). An owner who attests keeps the `owner` role and carries the attestation; any other attester's role becomes `authorized_representative`. "Active Authorized Representative" therefore means an `active` membership carrying an attestation, whichever of the two roles it holds; the practice row's `authorized_representative` points at the most recent one and is re-pointed on every membership change. Demoting an attested member to `practitioner` or `billing`, suspending them, or removing them drops their attestation from the count. A change that would leave the practice with no `active` owner or Authorized Representative is refused (409), so a practice can never be orphaned. Only provider-role users (`service_provider`, `veterinarian`, `farrier`) may be invited. Membership, not barn, decides access to a practice; the row keeps the founding provider's `barn_id` as its tenancy stamp.

### 3.3 Payout eligibility (individual and practice)

Stored under `payout_eligibility` on the user row (individuals) and the practice row.

| Status | Meaning | Derived from |
| --- | --- | --- |
| `not_started` | No Connected Account. | no account id |
| `onboarding` | Account created, hosted onboarding not finished. | `details_submitted: false` |
| `pending_verification` | Details submitted; Stripe still verifying, or new requirements `currently_due` with a future deadline. | `requirements.currently_due` non-empty, `payouts_enabled` may still be true |
| `eligible` | Charges and payouts enabled, nothing currently due. | today's `active` |
| `restricted` | Stripe paused charges or payouts: `disabled_reason` set, or `past_due` requirements. | today's `restricted` |
| `admin_hold` | Platform review placed a hold (§4.2). Overrides every Stripe-derived state until lifted. | admin override |
| `disabled` | Account closed or rejected. | `disabled_reason: rejected.*` or account deleted |

Fields: `status`, `reasons[]` (Stripe `requirements.currently_due` / `past_due` / `disabled_reason`, redacted to field names, never values), `current_deadline` (Stripe `requirements.current_deadline`), `stripe_snapshot_at`, `last_admin_action_id`. The four-value `stripe_connect_status` is derived from this and kept in sync so nothing existing breaks.

### 3.4 Step-up verification

- `account.updated` (all three webhook routers) writes the eligibility object, not just the four-value status. Metadata on every account we create carries `equinesync_user_id` or `equinesync_practice_id`, so the handler knows which row to update.
- When `currently_due` becomes non-empty or a `current_deadline` appears, the account moves to `pending_verification`, a `provider.kyc.step_up_required` notification is queued to the provider (or the practice's Authorized Representative) with a freshly minted Account Link (`type: account_onboarding` if details were never submitted, `account_update` otherwise), and an audit entry is written.
- Money movement is never paused by EquineSync ahead of Stripe: checkout continues while `payouts_enabled` is true. When Stripe disables payouts, the status is `restricted`, checkout returns 409 with the same message the current code uses, and the provider's status endpoint says exactly which requirement is outstanding.
- Reminders: one at deadline minus 7 days and one at deadline minus 1 day, through the notification dispatcher, gated by the staged-automation policy (external provider notifications are manual for the first two weeks after cutover).

### 3.5 Payee resolution (Legal-Payee Principle)

At provider invoice creation, the payee is decided once and stored on the invoice (`payee_kind`, `payee_id`, `payee_connect_account_id`):

1. If the flag is on, the invoicing user holds an `active` membership with role `practitioner`, `owner`, or `authorized_representative` in a practice whose `payout_eligibility.status` is `eligible`, and the user selected that practice (or it is their only eligible practice), the payee is the practice.
2. Otherwise the payee is the individual user's own account, exactly as today.

A user with both may choose per invoice; the choice is shown on the invoice to the owner ("Billed by Willow Vet Group") and audited. The fee tier applies to the payee: a practice carries its own `provider_billing_tier` and override, assigned through the same admin endpoint extended to accept a practice id. Refunds reverse the transfer from whichever account received it, using the stored `payee_connect_account_id`, so the existing refund path needs only to read that field instead of the user's.

## 4. Surfaces

### 4.1 Provider-facing

| Route | Change |
| --- | --- |
| `GET /service-provider/connect/status` | Adds `payout_eligibility` (status, reasons, deadline, next action, onboarding link availability). |
| `POST /service-provider/practices` | Create a practice (flag on). The caller becomes `owner`; the Authorized Representative attests explicitly (`POST /service-provider/practices/{id}/authorized-representative`), which is the step that unlocks account creation. |
| `POST /service-provider/practices/{id}/connect/onboarding-link` | Authorized Representative or owner only. Creates the practice's Express account with `business_type: company` and `metadata.equinesync_practice_id`. |
| `GET /service-provider/practices/{id}` | Members, roles, eligibility. |
| `POST /service-provider/practices/{id}/members`, `DELETE .../members/{user_id}` | Invite by provider user id or email; only provider-role users; role changes audited. |
| `GET /service-provider/practices` | The caller's practices with their membership and the practice's eligibility (KYC-2). |
| `GET /service-provider/practices/{id}/connect/status` | The practice account's four-value status plus `payout_eligibility` with the representative overlay (KYC-2). |
| `POST .../members/accept`, `PATCH .../members/{user_id}` | Accept an invitation; suspend / reactivate / re-role a member (KYC-2). |
| `POST /service-provider/invoices` | Accepts optional `payee: {"kind": "individual"}` or `{"kind": "practice", "practice_id": ...}`; resolves per §3.5 and stores `payee_kind`, `payee_id`, `payee_name`, `payee_connect_account_id`, `payee_choice` (`requested`, `only_eligible_practice`, `default_individual`), `payee_membership_role`, and the owner-facing `billed_by` (KYC-3). |
| `GET /service-provider/payee-options` | The individual account, each practice the caller may invoice through with its eligibility, and the §3.5 default the form should preselect (KYC-3). |
| `/service-provider/invoices` (page) | `frontend/src/pages/ProviderInvoices.jsx`: line items for a granted horse, the payee choice from `payee-options` (individual, each eligible practice, ineligible practices shown disabled), the choice-required refusal handled inline, the issued list with "Billed by" and the stored choice, void and refund actions. Linked from the provider dashboard. |

### 4.2 Admin (platform billing authority)

| Route | Purpose |
| --- | --- |
| `GET /admin/billing/kyc/accounts` | Roster of individual and practice accounts with eligibility status, reasons, deadlines; filterable by status. This is the onboarding-visibility surface. |
| `GET /admin/billing/kyc/accounts/{kind}/{id}` | One account's full eligibility history, Stripe snapshot (redacted), memberships (for a practice), review notes. |
| `POST /admin/billing/kyc/accounts/{kind}/{id}/review` | Record a review: `outcome` (`cleared` / `needs_follow_up` / `escalate`), note. Audit + ledger. |
| `GET`/`PUT /admin/billing/practices/{practice_id}/fee-tier` | The practice's own fee tier and negotiated override, the same rule, ledger, and audit as the individual endpoint; `practice_id` in the ledger row (KYC-3). |
| `GET /admin/billing/provider-invoices` | Every provider invoice with its payee (kind, id, name, choice, membership role, Connected Account) and the practitioner who issued it; filter by `payee_kind`, `practice_id`, `provider_user_id`, `status` (KYC-3, FD-2026-09-09-10). |
| `POST /admin/billing/kyc/accounts/{kind}/{id}/override` | Place or lift `admin_hold`, with reason and optional expiry. A hold blocks checkout for that payee (409) regardless of Stripe's state; lifting restores the Stripe-derived status. Audit + `billing_actions` ledger, same shape as fee-tier assignment. |

Nothing here lets an admin mark an account `eligible` when Stripe says it is not: the override can only hold, never widen.

## 5. Feature flag and rollout

- `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` (default off). Off: every practice route is 404, payee resolution is unchanged, the eligibility object is still maintained for individuals (that part is launch-required and not flagged).
- Rollout: build behind the flag → Gate D with Stripe test-mode accounts (an individual, a practice with two practitioners, one step-up scenario forced through Stripe's test requirements) → founder decides whether a practice is in the first cohort → flag on in production only then, after the two-week staged-automation window for the notifications it sends.

## 6. Build plan (three PRs)

| PR | Scope | Tests that must exist |
| --- | --- | --- |
| **KYC-1: eligibility status for individuals** — *built* | `payout_eligibility` object, derivation from `account.updated`, redaction of Stripe requirements, extended provider status endpoint, step-up notification queueing, admin roster/detail/review/override routes. Flag not needed; this is launch-required. | Derivation table (every Stripe combination → status); redaction (no values, only field names); webhook idempotency; checkout 409 on `restricted` and `admin_hold`; override cannot widen; notifications queued only when the staged-automation policy allows; audit and ledger on every admin action. |
| **KYC-2: practices and memberships** — *built* | Collections, Authorized Representative attestation, practice account creation (company), membership lifecycle, flag; the `account.updated` webhook and deadline reminders route a practice account to the practice row and notify its Authorized Representative; the admin roster, detail, review, and override accept kind `practice` while the flag is on. | Attestation required before account creation; last-representative rule; membership status rules; 404 for everything with the flag off; tenancy stamping — all in `backend/tests/test_provider_practices.py`. |
| **KYC-3: practice as payee** — *built* | Payee resolution at invoice creation, stored payee fields, refund path reading the stored account, fee tier on a practice, owner-facing "billed by", admin visibility of the per-invoice choice. | Resolution rules per §3.5 incl. the multi-practice choice; refund reverses from the stored payee; fee tier on the practice applied at checkout; nothing changes with the flag off — all in `backend/tests/test_provider_practice_payee.py`. |

Estimated size: KYC-1 is comparable to the fee-tier PR (#40); KYC-2 and KYC-3 together are comparable to the barn-fee PR (#45).

## 7. Founder answers (9 Sep 2026, `docs/FOUNDER_DECISIONS_2026-09-09.md`)

1. **Practice flag and KYC-3 are launch scope** (FD-2026-09-09-09). If any first-cohort provider is a clinic, farrier group, or multi-practitioner business, `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` is on at launch and KYC-3 must be built for launch; otherwise the flag may stay hidden operationally, but the model must be ready. The cohort list decides the flag.
2. **A practice member may invoice either individually or through the practice** (FD-2026-09-09-10), with the choice captured per invoice, auditable, and visible to admins. §3.5 stands as designed.
3. **Reminder cadence is 7 days and 1 day** before the Stripe deadline (FD-2026-09-09-11), as built in `core/provider_kyc.py`.
