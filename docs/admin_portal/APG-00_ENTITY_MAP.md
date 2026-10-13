# APG-00 / ADM-007: canonical customer and billing entity map

Gate APG-00 · Task ADM-007 (depends on ADM-001) · Section reviews RV-05, RV-07 · Baseline `b4ee8ef` (source findings verified at `fcf03c3`; no cited file changed)
This map is a source reading. No production or staging data was queried, so cardinalities are as enforced or implied by code, not measured.

## 1. Entities as built

| Entity | Collection(s) | Id | Key links | Status / lifecycle | Owning writes |
|---|---|---|---|---|---|
| **Person** | `users` | `id` (uuid); email lowercased, uniqueness checked in code (`routes/auth.py:430`) | `barn_id` (home mirror), `role` (barn role), `platform_role` (staff), `workspace` (`private`/`barn`) | `role_status` (pending_review/rejected/active/approved), `account_status` (suspended/active/deleted tombstone), `email_verified`, `session_version` | `routes/auth.py:443,619`; `routes/barns.py:79`; `routes/invites.py:325`; `routes/student_guardians.py:728`; seeds |
| **Membership** | `account_memberships` (`core/account_memberships.py:19`) | `am_<sha256(compatibility_key)[:24]>` | `account_id`, `account_type` (`facility`/`individual_owner`), `barn_id`, `user_id`, `role` | `membership_status` (active/pending_review/suspended/rejected), derived from the user. **No removed/revoked state; rows never deleted** | `backfill_account_memberships_from_users` (boot, `core/lifespan.py:211`); `upsert_invite_membership` (`routes/invites.py:340`) |
| **Active barn (multi-barn, FD-2026-10-05-50)** | none persisted | n/a | `X-Active-Barn` header per request → `active_membership_id`, `home_barn_id`, `home_role` on the request user | n/a | `core/active_barn.py:24-63` |
| **Facility (barn)** | `barns` (+ legacy profile `barn`, merged by `core/tenancy.py:224-270`) | `id` (`barn_<hex10>`, `new_id()`, or `"primary"`) | `created_by` (no owner field), `stripe_customer_id`, `subscription_id`, `stripe_connect_account_id` | `status` (active/disabled), `dunning_restricted`, `dunning_stage`, `source` | `core/barn_joining.py:112`; `routes/barns.py:55`; `routes/admin_billing.py:543` |
| **Private workspace (FD-44)** | `users.barn_id` only; lazily a `barns` row on checkout/free finalise | `acct_owner_<sha256("standalone_owner:{user_id}")[:24]>` (derived in `core/account_context.py:87-94` and `core/account_memberships.py:64-76`; used for signup by `core/barn_joining.py:45-51`). An unused generator of random `acct_owner_` ids remains at `core/account_memberships.py:53-61`; nothing calls it, and it must not be used for canonical ids | on the lazy row: `account_type:"individual_owner"`, `billing_scope:"standalone_individual_owner"`, `owner_user_id` | n/a | `routes/subscriptions.py:233-253` |
| **Provider practice** | `provider_practices`; `provider_practice_memberships` | `prac_<hex>`; `pm_<hex>` | `stripe_connect_account_id`; membership `practice_id`, `user_id`, `role` | membership `status` invited/active/suspended/left | `routes/provider_practices.py`; flag `PROVIDER_PRACTICE_ACCOUNTS_ENABLED` (default off) |
| **Horse** | `horses`; `horse_access_grants`; `guardian_links`; `custodian_removal_requests`; `horse_provider_assignments` | `id` | `barn_id`, `owner_id` (a user or an `owners` client record), `trainer_id`; grants `grant_type` lessee/ledger_view | grant `status` pending/active/revoked/expired | `routes/horses.py:188-216`; `core/leasee_grants.py`; `core/horse_ledger_grants.py` |
| **Subscription** | `subscriptions` (+ projections `account_subscriptions`, `account_usage_limits` keyed `account_id`) | Stripe sub id / `"{tier}_{barn_id}"` (free) / `"store_{account_id}"` | `barn_id` (= billing account), `owner_user_id` (purchaser), `stripe_customer_id`, `billing_provider` (stripe/apple/google/manual/comped) | `status`, `billing_cycle` (monthly/six_month/annual), `trial_end`, `cancel_at_period_end`, `canceled_at`, `dunning_*`, `source_conflict` | webhook handlers; `routes/store_subscriptions_webhook.py`; `core/dunning.py`; `routes/subscriptions.py:593` |
| **Entitlements** | derived | keyed `account_id` | plan if status ∈ {active, trialing, past_due} else `free`, plus add-ons (`core/entitlements.py:54,211-285`); Provider Premium keyed on user (`core/provider_entitlements.py:104-173`) | n/a | read-only derivation |
| **Barn invoice** | `invoices` | `id` | `barn_id`, `owner_id` (payer user), `horse_id`; `platform_fee_cents`, `platform_fee_is_live`, `payment_rail` | `status` | `routes/billing.py`, `routes/barn_invoice_payments.py`, `routes/recurring_charges.py` |
| **Provider invoice** | `provider_invoices` | `pinv_*` | `provider_user_id`, `owner_id`, `payee_kind` (individual/practice), `payee_id`, `payee_connect_account_id` | `status` | `routes/service_provider_payments.py` |
| **Trainer package purchase** | `trainer_package_purchases` | `id` | `trainer_user_id`, `purchased_by_user_id`, `amount_cents`, `platform_service_fee_cents`, `trainer_proceeds_cents` | `status` | `routes/trainer_billing_packages.py:693-752` |
| **Payout** | `provider_payouts` | `id` | `account_id` (Connect), `owner_kind` (individual/practice/barn), `owner_id` | `status` | `core/provider_payouts.py:93-120` |
| **Subscription money** | `subscription_invoices`, `payments` | `id` | `barn_id`, `subscription_id` | `status` | webhook handlers; `routes/admin_billing_actions.py:433` |
| **Support ticket** | `support_tickets` | `ticket_<uuid>` | `submitter_user_id`, `barn_id`, `assignee_user_id`, `submitter_context` | `status` new/in_progress/waiting/resolved | `routes/support.py:101-134`; `routes/admin_portal/support.py` |
| **Audit** | `audit_log` (+ `horse_ledger_audit`, `billing_actions`, `backlog_audit_events`) | `id` | `actor_user_id`, `actor_role`, `barn_id`, `resource_type/id` | `outcome` | `core/audit.py:131-173` (fail-open) |

## 2. Relationships

- Person ↔ Facility: **N:M** via `account_memberships`; `users.barn_id` is one home mirror.
- Person → Private workspace: **1:1** deterministic id; a `barns` row exists only once billing is used.
- Billing account (`barns.id` = `account_id`) → Subscriptions: **1:N** history, one current (`barns.subscription_id`); Stripe customer 1:1 per billing account.
- Subscription → Purchaser: **N:1** `owner_user_id`. There is **no payer field distinct from the purchaser**.
- Facility → Horses: **1:N** `barn_id`. Horse → Owner: **N:1** `owner_id`. Horse ↔ Grantees: **N:M** `horse_access_grants`.
- Practice ↔ Person: **N:M** `provider_practice_memberships`.
- Connect account: **1:1 with exactly one** of person, practice or facility (`core/provider_kyc.py:390-463`).
- Ticket → Submitter person **N:1**, → Facility **N:1**.

## 3. Canonical definitions (PROPOSED: decision D-01)

There is **no `customer_account_id`** in the code. The closest existing key is **`account_id`, the billing workspace**: `barns.id` for a facility, or `acct_owner_<hash>` for a standalone person (`routes/subscriptions.py:193-196` `_billing_workspace_id`). It already keys memberships, subscription projections, usage limits and the Stripe customer.

Proposed canonical identifiers for metrics and the customer workspace:

| Canonical concept | Proposed key | Rationale | Not counted as |
|---|---|---|---|
| **Customer account** | `customer_account_id := account_id` (billing workspace) for subscribing customers. For provider/trainer income customers with no workspace subscription, `customer_account_id := "income:" + <connect owner kind>:<id>` (user or practice). | Reuses the existing key; one paying customer counted once regardless of people/facilities. | a person; a `barns` row that is not a real facility or billing workspace |
| Person | `users.id` | as built | a customer |
| Facility | `barns.id` where `_is_real_barn` is true (named, not `acct_owner_`, not `individual_owner`, not disabled; `core/barn_joining.py:80-86`) | the existing filter is already the product's definition | a personal billing row |
| Practice | `provider_practices.id` | as built | a facility |
| Subscription | `subscriptions.id` | as built | revenue on its own |
| Payer | `subscriptions.owner_user_id` (purchaser) until a distinct payer field exists | no payer field today | a customer account |

**Known gap (decision needed, D-01b):** one paying organisation with several facilities cannot be grouped today; each facility is its own billing account. The proposal counts each billing workspace as one customer account and records multi-facility grouping as **not supported** rather than inventing a parent key. Multi-barn *people* are not affected, because they are deduplicated at person grain and do not create accounts.

### Scenario checks (ADM-007 acceptance: no duplicate account counts)

| Scenario | People | Facilities | Customer accounts (proposed) | Current dashboard would count |
|---|---|---|---|---|
| Barn with Barn Admin + 2 staff + 3 owners on one facility subscription | 6 | 1 | 1 | users 6, facilities 1 |
| Trainer who is a member of 2 barns and buys nothing | 1 | 0 new | 0 | users 1 |
| Standalone owner on Private Owner Plus | 1 | 0 | 1 (`acct_owner_*`) | users 1, **facilities 1** (lazy personal `barns` row) |
| Free private signup that never checks out | 1 | 0 | 0 paying; 1 free workspace | users 1, facilities 0 |
| Provider on Provider plan with practice Connect | 1 | 0 | 1 (subscription account) + income identity, **intended** to be counted once. The join/precedence rule linking an income identity to a subscription account, and its fixtures, are **unresolved under D-01**; this metric must not be published until they exist | users 1 |
| Same person owns one barn and also subscribes privately | 1 | 1 | 2 (two billing workspaces, two subscriptions) | users 1, facilities 2 |

## 4. Test / synthetic / internal flags (PROPOSED: decision D-01c)

**Current state.** No runtime code reads any exclusion flag. `is_test`, `is_internal`, `exclude_from_metrics` and similar flags do not exist in `core/`, `routes/` or `services/`. Seed scripts tag rows that nothing reads:

| Population | Existing marker | Source |
|---|---|---|
| UAT roster (in production) | `uat_seed`, `uat_seed_key`, `created_by_seed`, `uat_id` (UAT-R1…); emails `uat.*@equine-sync.com` | `scripts/seed_bn12_uat_accounts.py:138-143`; `seed_bn13_role_smoke_accounts.py:176-181` |
| Demo accounts | `demo_seed`, `demo_seed_key`; `demo.*@equine-sync.com` | `scripts/seed_demo_account.py:52-82` |
| Local demo | `local_demo_seed: true`; ids `local_demo_*` | `scripts/seed_local_demo_test_accounts.py:98,115` |
| Platform staff / Founder | non-empty `platform_role`; `signup_source:"phase_admin_8_seed"` | `core/permissions.py`; `scripts/seed_initial_admins.py:256` |
| Deleted | `account_status:"deleted"`, `@deleted.equinesync.invalid` | `core/account_lifecycle.py:307-318` |
| Fee test money | `platform_fee_is_live:false` | `core/barn_platform_fee.py` |
| Store sandbox | `store_environment` | `core/store_subscriptions.py` |

**Proposed rule.** Add one explicit field, `population`, on `users` and on billing-workspace `barns` rows. Values: `customer` (default), `internal_staff`, `founder`, `uat`, `demo`, `synthetic`. A one-off backfill would set it from the markers above. That backfill is a production write, so it runs under SR-04 and SR-05 (one audit row per changed record) and needs its own authorization. Metric eligibility = `population == "customer"` AND not deleted AND (for money) live mode. Until the field exists, metric code must derive exclusions from the marker list above **and label the result "derived exclusion"**. The Founder's own customer barn (if any) is classified per D-01c, not by email.

**Provenance is separate from population (R-02).** `population` classifies who a row *represents*; it is the only field metric eligibility reads. Fixture provenance (`fixture_id`, `fixture_provenance`) is a separate, immutable record of origin. In every shared environment a fixture row carries `population: "synthetic"` and is excluded. Only the isolated metric harness, which refuses to run outside a test database, may give a fixture `population: "customer"` to simulate eligibility (`APG-00_FIXTURES.md` §2). No production code path, flag or option includes synthetic rows.

## 5. Inconsistencies to repair (owners)

| ID | Inconsistency | Evidence | Owner |
|---|---|---|---|
| E-07-1 | Dashboard `users_total` counts every user (staff, seeds, tombstones); `facilities_total` counts every `barns` row including `acct_owner_*` and `primary` | `routes/admin_portal/dashboard.py:106-117` | ADM-008/ADM-009 (first), ADM-034 |
| E-07-2 | Two MRR definitions: dashboard Σ raw `amount_cents` over `active`; billing overview monthly-equivalent over active+trialing+past_due ("committed") and active+past_due ("active") | `dashboard.py:67,124-132`; `admin_billing.py:34-36,87-124` | ADM-008 |
| E-07-3 | Stripe subscription rows have no `currency`; `amount_cents` set only when Stripe sends `unit_amount`; no discount field (promotion codes allowed at checkout, unrecorded) | `subscriptions_webhook_handlers.py:589-606`; `routes/subscriptions.py:720` | ADM-008 |
| E-07-4 | Plan-code naming drift: `plan_tier_code`, `tier_code`, `plan_code`, `subscription_tier_code`, `membership_tier`, `subscription_plan_code`; reports group by `tier` | entity sweep; `reports.py:157-164` | ADM-008 |
| E-07-5 | Admin user detail counts horses by `owner_user_id`; horse create writes `owner_id` | `admin_portal/users.py:324`; `routes/horses.py:200-209` | ADM-011 |
| E-07-6 | Ticket requester field mismatch (S5) | `support.py:122`; `platform_assist.py:158-160` | ADM-004 |
| E-07-7 | Memberships have no removed/revoked state; removal history lives only in grants/removal requests | `core/account_memberships.py:28-31,300-302` | ADM-012/ADM-013 (timeline and access explanation must not claim a removal history that is not stored) |
| E-07-8 | Legacy user-level billing fields (`membership_tier`, `subscription_status`, `payment_transactions`) coexist with workspace subscriptions | `routes/membership.py:214-314` | ADM-008 (classify as legacy; exclude or map explicitly) |
