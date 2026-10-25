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

## 3. Canonical definitions (decision D-01: ACCEPTED with amendments, 18 Oct 2026; D-01b deferral accepted)

Revised 19 Oct 2026 (P01-F) to the accepted decision. The proposal below is kept as history where it differs; the accepted rules are: the billing-workspace `account_id` is the canonical customer-account key; people, accounts, facilities, subscriptions and income recipients are **counted separately**; a free workspace is an account, not a paying account; subscription recurring value, platform-fee revenue, customer payment volume and payouts are different measures; an income identity links to a billing workspace only through an explicit, auditable mapping, which does not exist yet, so **workspace counts and income-recipient counts are reported separately with unmapped / conflicting coverage and are never summed into a unique-customer headline**; an onboarded Connect account alone is not a paying customer; no multi-facility parent account is built (D-01b).

There is **no `customer_account_id`** in the code. The closest existing key is **`account_id`, the billing workspace**: `barns.id` for a facility, or `acct_owner_<hash>` for a standalone person (`routes/subscriptions.py:193-196` `_billing_workspace_id`). It already keys memberships, subscription projections, usage limits and the Stripe customer.

Canonical identifiers for metrics and the customer workspace (accepted D-01):

| Canonical concept | Key | Rationale | Not counted as |
|---|---|---|---|
| **Customer account** | `customer_account_id := account_id` (billing workspace). A free workspace is an account, not a paying one. | Reuses the existing key; each resolved account counts once within the named metric. | a person; a `barns` row that is not a real facility or billing workspace; an income recipient |
| **Income recipient** (provider / trainer) | the verified Connect owner kind + owner id (`user:<id>` or `practice:<id>`); a practice and its members are separate; a Connect id is a provider reference, not a customer | D-01: an income identity links to a workspace only through an explicit, auditable mapping proving the same commercial account. **No such mapping exists**, so income-recipient counts are reported beside workspace counts, never added to them. (Historical proposal: `"income:" + <kind>:<id>` as a second customer-account form, counted once with the subscription account; superseded.) | a customer account; a paying customer (an onboarded Connect account alone proves nothing) |
| Person | `users.id` | as built | a customer |
| Facility | `barns.id` where `_is_real_barn` is true (named, not `acct_owner_`, not `individual_owner`, not disabled; `core/barn_joining.py:80-86`) | the existing filter is already the product's definition | a personal billing row |
| Practice | `provider_practices.id` | as built | a facility |
| Subscription | `subscriptions.id` | as built | revenue on its own |
| Payer | `subscriptions.owner_user_id` (purchaser) until a distinct payer field exists | no payer field today | a customer account |

**Multiple facilities (D-01b, accepted deferral):** no parent-organisation account and no consolidated billing or reporting across facilities in this release; each billing workspace stays a separate customer account; existing multi-barn memberships, active-barn switching and separate private workspaces are preserved; organisation grouping is revisited as its own identity, billing, permissions and migration packet when an actual customer needs it. Multi-barn use is not described as unsupported. Multi-barn *people* are deduplicated at person grain and do not create accounts.

### Scenario checks (ADM-007 acceptance: no duplicate account counts)

| Scenario | People | Facilities | Customer accounts (D-01) | Current dashboard would count |
|---|---|---|---|---|
| Barn with Barn Admin + 2 staff + 3 owners on one facility subscription | 6 | 1 | 1 | users 6, facilities 1 |
| Trainer who is a member of 2 barns and buys nothing | 1 | 0 new | 0 | users 1 |
| Standalone owner on Private Owner Plus | 1 | 0 | 1 (`acct_owner_*`) | users 1, **facilities 1** (lazy personal `barns` row) |
| Free private signup that never checks out | 1 | 0 | 0 paying; 1 free workspace | users 1, facilities 0 |
| Provider on Provider plan with practice Connect | 1 | 0 | 1 workspace account **and** 1 income recipient, reported as two separate counts with the recipient shown as unmapped (D-01: no explicit mapping exists; the two are never summed into a unique-customer headline) | users 1 |
| Same person owns one barn and also subscribes privately | 1 | 1 | 2 (two billing workspaces, two subscriptions) | users 1, facilities 2 |

## 4. Test / synthetic / internal flags (decision D-01c: ACCEPTED with amendments, 18 Oct 2026; field and backfill planning only)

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

**Accepted rule (D-01c).** One explicit field, `population`, on people and on the workspace / practice entities counted in metrics, classified independently (a Founder or staff login does not by itself exclude a genuine customer's barn it administers). Values: `customer`, `internal_staff`, `founder`, `uat`, `demo`, `synthetic`, `unknown`. There is **no default of `customer`**: a missing, conflicting or unverified legacy classification is `unknown`, never `customer`; only a documented trusted provisioning path may assign `customer`, and the client never selects its own. Seed and provenance markers establish exclusions; the absence of a marker, an email pattern, a platform role or a live payment alone establishes nothing. Founder / internal test businesses stay excluded; ambiguous business identity needs review. Every classification change keeps actor, reason, evidence, before / after, policy version and effective time. The field, its history and the backfill (a production write under SR-04 / SR-05, separately authorised from approved deployed code with a reviewed dry-run diff, exact scope, reconciliation / rollback plan and an audit row per changed record) are **ADM-054 (APG-06)**.

**Near-term derived rule (P01-F, `core/recurring_revenue.py` `derive_population`; Codex R-461-01/02 applied 19 Oct 2026).** Until the field and backfill exist, metric code resolves the population of the **business a subscription bills**, at the billing-workspace grain (the `barns` row named by `account_id`, else `barn_id`); the purchaser (`owner_user_id`) is classified independently and is not read, so a Founder or staff person administering a customer's workspace neither excludes nor proves it, and a customer-labelled purchaser or subscription row cannot include a Founder workspace. In order: a workspace classified `customer` includes unless a seed / provenance marker on the workspace or the row, or an excluding label on the row, contradicts it (then **unknown**, `conflict`); a workspace classified `internal_staff` / `founder` / `uat` / `demo` / `synthetic` excludes; `unknown` stays unknown; an unrecognised value is unknown; a workspace with no classification is excluded by a marker on it or on the row (`fixture_provenance` → synthetic; `uat_seed` / `uat_seed_key` / `uat_id` → uat; `demo_seed` / `demo_seed_key` / `local_demo_seed` → demo; `signup_source: "phase_admin_8_seed"` → internal_staff) or by an excluding label on the row, and is otherwise **unknown** (`no_evidence`): absence of a marker never establishes a customer; a missing workspace row is unknown (`workspace_missing`). Every derived total is labelled **"Provisional — derived exclusions; classification incomplete"** and carries included (classified customer), excluded and unknown coverage with the unknown reasons; the known value of population-unknown rows stays visible beside the subtotals, per currency, bucket and basis, and is never summed into them. Live mode is separate evidence (`store_environment` for store rows; `provider_livemode` for provider rows; missing is unknown, not live) and is reported independently of population. Classification never deletes financial history. The Founder's own customer barn (if any) is classified per D-01c, not by email.

**Provenance is separate from population (R-02, tightened by D-01c).** `population` classifies who a row *represents*. Fixture provenance (`fixture_id`, `fixture_provenance`) is a separate, immutable record of origin, and `fixture_provenance` is itself an excluding marker: a row that carries it is synthetic wherever it is stored, and a `population: "customer"` on such a row is a conflict (unknown), never an inclusion. In every shared environment a fixture row carries both `fixture_provenance` and `population: "synthetic"`. Simulated eligible customers exist only as in-memory rows in the in-process harness, never written to any database (`APG-00_FIXTURES.md` §2, revised 19 Oct 2026); the real-database harness, which refuses to run outside a test database, proves exclusion only. No production code path, flag or option includes synthetic rows.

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
