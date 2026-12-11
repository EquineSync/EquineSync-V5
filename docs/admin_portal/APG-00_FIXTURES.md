# APG-00 / ADM-010: Founder workflows, first-release fixtures and work packets

Gate APG-00 · Task ADM-010 (depends on ADM-001, ADM-006) · Section reviews RV-01, RV-09, RV-10 · Baseline `b4ee8ef` (source findings verified at `fcf03c3`; no cited file changed)

**Status of this document:** the scenarios, outcomes and packet split are **proposed for Founder acceptance** (ADM-010 acceptance item: "Founder accepts scenario scope and named outcomes"). Nothing here is accepted until the Founder records it in the decision log.

## 1. Founder workflows for the first release (Founder read-only slice → support console)

Mapped to plan Section 9 and the scenario-to-gate map. "Unavailable" capabilities stay disabled or absent in that slice.

| WF | Founder workflow | Named outcome | Gate / tasks | Unavailable in this slice |
|---|---|---|---|---|
| WF-1 | Sign in to `/admin/portal/login` with MFA | Challenge completes; customer and Barn Admin accounts get no platform data through URL, API or export | APG-01 / ADM-003, ADM-006 | employee sign-in; any non-MFA platform session (target) |
| WF-2 | Open a customer from a ticket, stating the ticket as the reason | Account shows the person, memberships, horses, plan and **that ticket**, with no secret field at any depth; the read is durably audited with operator and reason | APG-01 / ADM-002, ADM-004, ADM-005 → APG-02 / ADM-011 | any edit; raw JSON dump as the operator view (ADM-011) |
| WF-3 | "Why can't this owner see their horse?" | Explanation names the governing membership/grant/role/plan state using product policy code; unrelated restricted content not shown | APG-02 / ADM-013 | **any correction of the access.** Restoring a revoked horse-ledger grant is not in ADM-017 (verification, invitation and session recovery only) and is not granted by ADM-016 (action controls only). It needs a separately scoped grant-policy/action packet (P03-GRANT, proposed; owning task D-14) |
| WF-4 | Read initial billing figures | Monthly / six-month / annual, trial, past-due, missing-amount fixtures produce the expected normalised MRR on **both** admin surfaces; a failed query shows "unavailable", never 0 | APG-01 / ADM-008, ADM-009 | revenue bridge (APG-06); reconciliation actions (APG-05) |
| WF-5 | Spot a paid-but-locked-out account | Diagnostic queue lists the fixture mismatch with provider/channel and freshness | APG-02 / ADM-018 | fixing it (APG-05 / ADM-031) |
| WF-6 (first support release) | Resend a verification/invite to the verified address, or revoke sessions, for a test account | One effect, throttled, audited with preview, version and idempotency | APG-03 / ADM-016, ADM-017 | email/MFA change, refunds, grants, deletion |

**Intended first support scenario for the APG-00 Founder walkthrough.** `FX-U-OWNER-LOCKED` opens a ticket saying "I can't see my horse". The Founder signs in with MFA (WF-1), opens the account from the ticket (WF-2), sees the ticket on the account, and gets the explanation "ledger grant revoked on <date> by <owner>" (WF-3). **Expected result:** a correct diagnosis with no data edit. **Permitted scope:** read-only, audited. **Unavailable:** restoring the grant (no task currently covers it; requires the separate grant-policy/action packet P03-GRANT, D-14, built on the ADM-016 controls), and messaging the customer (ADM-015). The first scenario is read-only end to end.

## 2. Sanitized fixture definitions

Rules (ADM-010 acceptance: "no test fixture contains real private customer data"):

- Every fixture is synthetic, created by test code or a seed in the **test database or staging only**. Production is never used.
- Email domain `@fixtures.equinesync.invalid` (RFC 2606 `.invalid` cannot deliver). Names are generic ("Fixture Owner A"). No real phone numbers, addresses, card or bank data, clinical text, or minors' details. A minor fixture uses a synthetic birth date only.
- **Provenance and simulated eligibility are separate fields** (R-02):
  - `fixture_id` and `fixture_provenance: "apg_synthetic"` are on **every** fixture row in every environment. They record where the row came from, and they never change.
  - `population` is the customer classification the fixture **simulates**. In a **shared environment** (staging, or any seed outside the isolated test database) every fixture row has `population: "synthetic"` (and `created_by_seed: "apg_fixtures"` until D-01c), so the normal operational exclusion removes it from every metric. Exclusion tests EX-1..EX-3 below prove this.
  - Only inside the **isolated metric harness** may a fixture row have `population: "customer"`, to simulate an eligible customer.
- **Isolated metric harness.** The harness runs only when `APP_ENV=test` and `DB_NAME` starts with `equinesync_test` (the `conftest.py` defaults), and refuses to start otherwise. It writes its rows into a database that it creates and drops. The production metric code is called **unchanged**: no flag, parameter or environment option includes synthetic or fixture-provenance rows, and adding one is out of scope for any packet. Before each run the harness asserts that the target database holds no row lacking `fixture_provenance`.
- Secret sentinels use the obvious marker value `SENTINEL-<field>-DO-NOT-RETURN`, so any leak is detectable by a plain string search of responses and logs.
- Stripe/store references use test-mode-shaped ids only (`sub_test_FX…`, `cus_test_FX…`) and never reach a live provider.

### People and platform actors

| Fixture | Barn role | Platform role | Notes |
|---|---|---|---|
| `FX-P-SA` | horse_owner | super_admin | MFA enrolled (D-03); the Founder-equivalent actor |
| `FX-P-SA-MFA` | horse_owner | super_admin | MFA enrolled; used for the login challenge case |
| `FX-P-SA-NOMFA` | horse_owner | super_admin | not enrolled; target is denied (D-03) |
| `FX-P-SA-NOBARN` | horse_owner (not `admin`) | super_admin | exposes the F-06-3 double gate |
| `FX-P-PA` / `FX-P-SUP` / `FX-P-BA` / `FX-P-AUD` | horse_owner | each role | barn role deliberately **not** `admin` (batch 1 fixtures hide F-06-3) |
| `FX-U-BARN-ADMIN` | admin (Barn Admin) | none | must be refused by every platform route |
| `FX-U-CUST-OWNER` | horse_owner | none | ordinary customer |
| `FX-U-SECRET` | horse_owner | none | carries every `USER_SECRET_FIELDS` field plus `password_hash`, `mfa_secret`, set to sentinel values; `mfa_trusted_devices: [{"hash": "SENTINEL-hash-…", "label": "Fixture phone"}]` |
| `FX-U-SAME-NAME-1` / `-2` | horse_owner | none | identical display name "Fixture Same Name", different barns and emails |
| `FX-U-MULTI` | trainer | none | active memberships in `FX-B-1` and `FX-B-2` (multi-barn) |
| `FX-U-OWNER-LOCKED` | horse_owner | none | owns no horse; had a `ledger_view` grant on `FX-H-1`, now `revoked` |
| `FX-U-ARCHIVED` | horse_owner | none | `account_status: "deleted"` tombstone |
| `FX-U-SUSPENDED` | groom | none | `account_status: "suspended"` |
| `FX-U-UAT` | horse_owner | none | `uat_seed: true`, `population: "uat"` (excluded population) |

### Facilities, accounts, horses

| Fixture | Definition |
|---|---|
| `FX-B-1` | real facility (`_is_real_barn` true), Barn Admin `FX-U-BARN-ADMIN`, subscription `FX-S-MONTHLY` |
| `FX-B-2` | second real facility; `FX-U-MULTI` member |
| `FX-B-DISABLED` | `status: "disabled"` facility |
| `FX-W-PRIVATE` | `acct_owner_*` private workspace of `FX-U-CUST-OWNER`, lazy `barns` row with `account_type: "individual_owner"` |
| `FX-H-1` | horse in `FX-B-1`, `owner_id` = `FX-U-CUST-OWNER` (exposes E-07-5) |

### Subscriptions and billing (expected normalised recurring value in cents; independent of code)

Revised 19 Oct 2026 for **D-06 as accepted with amendments (15 Oct 2026)** and **D-01c (18 Oct 2026)**, and again the same day for Codex **R-461-01 … R-461-07** (the business is classified at the billing-workspace grain; absence of evidence is unknown; independent uncertainty facts; the producer establishes every discount scope). The proposal-era table and the first P01-F table (which included an "unclassified → derived customer" row) are superseded. Contract: `backend/core/recurring_revenue.py` (P01-F).

**Where simulated eligibility lives (D-01c supersedes the R-02 override).** A row that carries `fixture_provenance` is a synthetic record and is excluded by the production rule wherever it is stored; no classification overrides that, so a fixture row written to **any** database (staging, the isolated harness database, anything) has `population: "synthetic"` and contributes 0. Simulated eligible customers therefore exist only as **in-memory rows** in the in-process harness (`backend/tests/test_recurring_revenue_p01f.py`): the real route code runs over a fake database whose rows are Python dicts that are never written to any database, carry `fixture_id` as their record of origin and no `fixture_provenance`. The real-database harness keeps its guard (it runs only with `APP_ENV=test` and a `DB_NAME` starting `equinesync_test`, creates and drops its own database, and asserts before each run that every row carries `fixture_provenance`) and proves exclusion only: EX-1, EX-2 below.

**The counted business is the billing workspace (R-461-01/02).** Population is read from the `barns` row named by the subscription's `account_id` (else `barn_id`): a workspace classified `customer` includes; `internal_staff` / `founder` / `uat` / `demo` / `synthetic` exclude; `unknown` stays unknown; a workspace with no classification is excluded by a seed / provenance marker on it or on the subscription row (or by an excluding label on the row) and is otherwise **unknown** (`no_evidence`): absence of a marker never establishes a customer. A conflict (a customer workspace carrying a marker, or a row whose marker or label contradicts a customer workspace) is **unknown**. The purchaser (`owner_user_id`) is classified independently and is **not read**: a Founder or staff person administering a customer workspace does not exclude it, and a customer-labelled purchaser or row cannot include a Founder workspace. A missing workspace row is unknown (`workspace_missing`).

Harness workspaces (in-memory): `FX-B-1` `population: "customer"`; `FX-B-UAT` `uat_seed: true, population: "uat"`; `FX-B-SYNTH` `population: "synthetic"`, `fixture_provenance`; `FX-B-UNKNOWN` `population: "unknown"`; `FX-B-NONE` no classification, no marker. Every row below bills `FX-B-1` unless the case says otherwise; no row carries its own `population` unless the case says so.

Fields the contract reads on a `subscriptions` row: `status`, `billing_cycle`, `amount_cents`, `currency`, `recurring_discount_cents` (the recurring discount per billing period, explicit 0 when none applies, written by the Stripe projection only when every discount scope was established), `recurring_discount_end` (the recorded end of a repeating coupon; a stored discount past its end no longer applies, N-461-01), `provider_livemode`, `store_environment`, `plan_tier_code`, `population` and markers, plus the workspace's `population` and markers. The harness catalog is a fixture row, not the production `plans` collection: `FX-PLAN-1` with `tier_code: "fx_plan_1"`, `monthly_price_cents: 4999`, `six_month_price_cents: 24999`, `annual_price_cents: 49990`; the catalog's currency is USD by construction (`CATALOG_CURRENCY`). Every provider-shaped row below carries `provider_livemode: true` unless the case says otherwise; every store-shaped row carries `store_environment`.

Three facts are independent per row and each is reported: **population** (included / excluded / unknown with its basis), **live mode** (live / excluded / unknown) and **value** (basis actual / zero / catalog_estimate / unknown with reasons). Status decides the bucket first; a status-excluded, sandbox / test-mode or population-excluded row is excluded; a row whose population and live mode are both established is **counted**; a row whose population or live mode is unknown is **conditional**: its known value is reported as `conditional_value` (per currency, bucket and basis) and never summed into a subtotal, and every unknown fact it carries is counted in `unknown` with its reason.

| Fixture | Cycle | `amount_cents` | `recurring_discount_cents` | `currency` | Status / population / live | Expected verdict (disposition; basis; monthly-equivalent) |
|---|---|---|---|---|---|---|
| `FX-S-MONTHLY` | monthly | 9999 | 0 | usd | active | counted; actual; 9999 |
| `FX-S-SIX` | six_month | 74999 (Advanced Barn, FD-2026-09-14-01) | 0 | usd | active | counted; actual; 12500 (74999 ÷ 6 = 12499.83) |
| `FX-S-ANNUAL` | annual | 149900 | 0 | usd | active | counted; actual; 12492 (149900 ÷ 12 = 12491.67) |
| `FX-S-HALF` | six_month | 74991 | 0 | usd | active | counted; actual; **12499** (74991 ÷ 6 = 12498.5, half-up; half-to-even would give 12498) |
| `FX-S-DISCOUNT` | monthly | 9999 | 2000 | usd | active | counted; actual; **7999** (net of the recurring discount) |
| `FX-S-DISC-ANNUAL` | annual | 149900 | 29980 (a 20 % forever coupon) | usd | active | counted; actual; **9993** ((149900 − 29980) ÷ 12 = 9993.33) |
| `FX-S-DISC-UNKNOWN` | monthly | 9999 | **absent** | usd | active | counted; **unknown** (`discount_unknown`): missing discount information is not "no discount" |
| `FX-S-ZERO` | monthly | **0** | absent | absent | active | counted; **zero**: an explicit zero is known, needs no currency or discount, and never falls back |
| `FX-S-ZERO-PLAN` | monthly | **0**; `plan_tier_code: "fx_plan_1"` (a catalog price exists) | 0 | usd | active | counted; **zero**: the catalog price is never used for an explicit zero |
| `FX-S-NOAMOUNT` | monthly | absent; `plan_tier_code: "fx_plan_1"` | absent | absent | active | counted; **catalog_estimate; 4999** USD (plan and cycle: monthly), outside the actual subtotal |
| `FX-S-NOAMOUNT-SIX` | six_month | absent; `plan_tier_code: "fx_plan_1"` | absent | absent | active | counted; **catalog_estimate; 4167** USD (24999 ÷ 6 = 4166.5, half-up; the cycle's own price) |
| `FX-S-NOAMOUNT-NOPLAN` | monthly | absent; `plan_tier_code: "fx_plan_none"` | absent | absent | active | counted; **unknown** (`plan_unknown`) |
| `FX-S-NOCURRENCY` | monthly | 9999 | 0 | **absent** | active | counted; **unknown** (`currency_missing`): missing currency is not USD |
| `FX-S-EUR` | monthly | 8999 | 0 | **eur** | active | counted; actual; 8999 **in the EUR bucket**, never added to USD |
| `FX-S-UNKNOWNCYCLE` | **absent** | 5000 | 0 | usd | active | counted; **unknown** (`cycle_missing`) |
| `FX-S-QUARTERLY` | quarterly | 5000 | 0 | usd | active | counted; **unknown** (`cycle_unrecognised`) |
| `FX-S-LIVEMODE-UNKNOWN` | monthly | 9999 | 0 | usd | active; **no** `provider_livemode` | **conditional** (live mode unknown, D-01c); actual; 9999 reported as conditional value, not counted |
| `FX-S-TRIAL` | monthly | 9999 | 0 | usd | trialing | **excluded** (trialing) |
| `FX-S-PASTDUE` | monthly | 9999 | 0 | usd | past_due | counted; actual; 9999 in the **past-due** bucket (separate) |
| `FX-S-PASTDUE-EST` | annual | absent; `plan_tier_code: "fx_plan_1"` | absent | absent | past_due | counted; catalog_estimate; 4166 USD (49990 ÷ 12 = 4165.83) in the past-due bucket |
| `FX-S-CANCELLED` | monthly | 9999 | 0 | usd | canceled | **excluded** (cancelled) |
| `FX-S-UNPAID` | monthly | 9999 | 0 | usd | unpaid | **excluded** and disclosed under its status (`other_status.unpaid`) |
| `FX-S-UAT` | monthly | 9999 | 0 | usd | active; bills `FX-B-UAT`; purchaser `FX-U-UAT` | **excluded** (workspace population `uat`) |
| `FX-S-SYNTH` | monthly | 9999 | 0 | usd | active; bills `FX-B-SYNTH`; row `population: "synthetic"` + `fixture_provenance` (as in every shared environment) | **excluded** (workspace population `synthetic`) |
| `FX-S-POP-UNKNOWN` | monthly | 9999 | 0 | usd | active; bills `FX-B-UNKNOWN` (`population: "unknown"`) | **conditional** (`population_classified_unknown`); actual 9999 as conditional value |
| `FX-S-UNCLASSIFIED` | monthly | 9999 | 0 | usd | active; bills `FX-B-NONE` (no classification, no marker); purchaser `FX-U-CUST-OWNER` unclassified | **conditional** (`population_no_evidence`): a normal live payment with no verified business classification is **never** counted as a customer (R-461-01); actual 9999 as conditional value |
| `FX-S-STORE-SANDBOX` | six_month | 74999 (store) | 0 | usd | active; `store_environment: "Sandbox"` | **excluded** (sandbox) |
| `FX-S-PAID-LOCKED` | monthly | provider says active; local `status: "canceled"` | | | mismatch | diagnostic fixture for ADM-018; not a P01-F input |
| `FX-S-DUP` | two active rows for one `account_id` | | | | active ×2 | duplicate-plan fixture for ADM-018; not a P01-F input |

**Independent expected totals** (D-06 as accepted, R-461 corrected; the 27 P01-F rows above, the two ADM-018 diagnostic fixtures excluded; in-process harness only):

| Total | Members | Cents / count |
|---|---|---|
| USD active, **actual** (the headline subtotal supported by actual amounts, counted rows only) | MONTHLY 9999 + SIX 12500 + ANNUAL 12492 + HALF 12499 + DISCOUNT 7999 + DISC-ANNUAL 9993 | **65,482** (6 subscriptions) |
| USD active, **estimated** (catalog fallback, separate; list price, not net) | NOAMOUNT 4999 + NOAMOUNT-SIX 4167 | **9,166** (2) |
| EUR active, actual | EUR 8999 | **8,999** (1); reported separately, never summed with USD |
| EUR past-due | none | 0 (0); the block is still reported |
| Active, explicit zero (counted) | ZERO, ZERO-PLAN | count **2**, value 0, no fallback |
| USD past-due, actual (separate) | PASTDUE | **9,999** (1) |
| USD past-due, estimated (separate) | PASTDUE-EST | **4,166** (1) |
| **Conditional value** (population or live mode unknown; never summed into a subtotal) | LIVEMODE-UNKNOWN 9999 + POP-UNKNOWN 9999 + UNCLASSIFIED 9999 | USD active actual **29,997** (3); no estimates; no past-due |
| **Unknown facts** (rows with any unknown fact, by bucket; one reason per fact) | active: DISC-UNKNOWN (`discount_unknown`), NOAMOUNT-NOPLAN (`plan_unknown`), NOCURRENCY (`currency_missing`), UNKNOWNCYCLE (`cycle_missing`), QUARTERLY (`cycle_unrecognised`), LIVEMODE-UNKNOWN (`livemode_unknown`), POP-UNKNOWN (`population_classified_unknown`), UNCLASSIFIED (`population_no_evidence`) | active **8**, past-due 0; eight reasons, one each |
| Excluded by status | TRIAL (trialing 1), CANCELLED (cancelled 1), UNPAID (`other_status.unpaid` 1) | 3 |
| Excluded, sandbox | STORE-SANDBOX | 1 |
| Excluded, population | UAT (`uat` 1), SYNTH (`synthetic` 1) | 2 |
| Population coverage (all 27 subscription rows, classified through their billing workspaces; a count of rows, not of workspaces or customers) | included (classified customer) **23**, excluded **2**, unknown **2** (`classified_unknown` 1, `no_evidence` 1) | labelled "Provisional — derived exclusions; classification incomplete" |
| Live-mode coverage (all 27 rows) | live 25, excluded 1 (STORE-SANDBOX), unknown 1 (LIVEMODE-UNKNOWN) | |

Both surfaces return these numbers from the same contract: the KPI `mrr_cents` is the USD active actual subtotal (65,482) with the full summary beside it; the billing overview returns the same summary. A surface reporting 75,481 (an unclassified business counted as a customer), 74,648 (actual + estimate), 65,481 (half-to-even on HALF), 75,481 (trialing included) or 95,479 (conditional rows counted) is applying a superseded rule; each fixture isolates one such rule, and the harness asserts the per-row verdict as well as the totals so that two wrong rules cannot cancel out.

**Exclusion tests (operational rule unchanged; real-database harness):** EX-1, the same 27 rows and their workspaces written with `fixture_provenance` and `population: "synthetic"` contribute **0** to every subtotal and to the conditional value, and appear as `excluded.population.synthetic` (23, after the 3 status and 1 sandbox exclusions). EX-2, a workspace classified `customer` that carries `fixture_provenance` makes its subscription **unknown** (`population_conflict`), never included; its money stays visible as conditional value: no override makes a synthetic record eligible (D-01c). EX-3, if the harness is started with a `DB_NAME` that is not a test database, it refuses before writing. EX-4 (in-process), the purchaser's markers and platform role do not decide the business: a UAT-seeded or staff purchaser of a customer workspace is counted; a workspace with a `uat_seed` marker is excluded.

**Producer note (P01-F, R-461-03/04, R-461-D01/D02, N-461-01).** The Stripe projection (`_recurring_money_fields`) writes `currency`, `provider_livemode`, `recurring_discount_cents` (+ `recurring_discount_basis`, `recurring_discount_end`) on every row it creates or updates. The discount is **established** (0, or one applicable recurring coupon's per-period amount) only when the effective discount scopes were observed on the object — subscription-level `discounts` (or legacy `discount`) and the single item's `discounts` always; the expanded customer's `discount` only when the subscription carries no discount of its own, since a customer-level discount is inherited by a subscription without a subscription-level discount and is never a fallback for a subscription coupon that happens not to apply to this price (R-461-D02); subscription-level and item-level discounts on the one item stack and are not valued, and an item-level discount together with a customer discount is unknown (N-461-D2-01) — every effective reference is expanded to a coupon (the pinned client's API, 2026-04-22.dahlia, carries it under `source.coupon`; the legacy flat `coupon` is also read), the coupon's `applies_to.products` restriction (if any) names this price's product, the subscription has one item at quantity 1, and at most one recurring coupon applies; otherwise `recurring_discount_cents` is **null** (unknown) with the reason in the basis (an unobserved scope, an unexpanded reference, a product restriction that cannot be checked, stacked coupons, another currency, quantity or multiple items). A `once` coupon, an ended `repeating` coupon and a coupon restricted to other products do not reduce the price. **A webhook payload expands nothing and carries the customer as an id, so every row written from a webhook is unknown (`customer_discounts_unobserved`) until an operator resync re-projects it**: the resync retrieve expands `discounts.source.coupon`, `items.data.discounts` and `customer.discount.source.coupon`, and the expanded customer is persisted only as its id (`stripe_customer_id` stays a string; R-461-D01). Rows written before P01-F lack these fields and are likewise unknown until re-projected; P01-F performs no backfill (a production write under SR-04 / SR-05 is separately authorised). Store rows carry `currency` and `store_environment` from their writer and no discount information, so a store subscription is unknown (`discount_unknown`) until its writer records an offer state; that is disclosed, not assumed away.

### Tickets

| Fixture | Definition |
|---|---|
| `FX-T-NEW` | created through `POST /support` by `FX-U-OWNER-LOCKED`, so it carries `submitter_user_id`; must appear on that account (exposes S5) |
| `FX-T-OTHER` | ticket from `FX-U-SAME-NAME-2`; must **not** appear on `FX-U-SAME-NAME-1` |

## 3. Bounded work packets (dependency-ready order after APG-00 passes)

One active writer. Each packet has its own branch and worktree, review session and evidence record.

| Packet | Task | Outcome | Depends on | Size/risk |
|---|---|---|---|---|
| **P01-A** | ADM-002 | Assist reads users through an explicit allowlist projection; no `USER_SECRET_FIELDS` sentinel at any depth in account/horse/facility views or logs | APG-00 PASSED (or D-07 early start) | small / high (secrets) |
| P01-B | ADM-004 | Tickets from every intake path appear once on the right account; legacy fields mapped | APG-00 | small / medium |
| P01-C | ADM-003 (part 1) | `AdminLogin` completes the MFA challenge; `?redirect=` honoured; tests | APG-00 | small / high |
| P01-D | ADM-003 (part 2) | Server-side: the privileged session (enrolment and proof on this sign-in, no remembered-device bypass, 30 min / 12 h expiry, 10-minute step-up, protected recovery) under D-03 as accepted. **BUILT 19 Oct 2026**: `PACKET_P01-D_ADM-003.md`; Codex REWORK R-465-01..08 (review of bddc715) applied 19 Oct; substitute reviews 20 Oct (D-24); rebased onto `main` `91bb1a2` and merged `4556228` / `894b2b5` 21 Oct; Codex REWORK R-465-M01..M03 (review of 50ceec4) applied 21 Oct; delta REWORK (M02 narrowed, review of 3a6fdd8) applied 21 Oct; Codex APPROVED c81f918 and final head d90c924; merged 22 Oct 2026 as `314842e`; **Founder accepted 22 Oct (D-25): ADM-003 complete** | P01-C, D-03 | medium / high |
| P01-E | ADM-005 | Durable audit policy for privileged reads/actions; dunning tick and email-pass audited; denials audited | P01-A, D-08 | medium / high |
| P01-E2 | ADM-005 (part 2) | The 77 D-08a classes implemented: 45 fail-closed reads through the route class (acknowledged access row before anything is sent), 29 fail-closed actions (20 canonical routes + 9 aliases: intent, linked outcome, receipts, and since the R-487 rework a durable action identity with a record proof, so a retry confirms instead of repeating), 3 routine reads; `UNRESOLVED` empty; the 16 F-PM-4 routes named uncovered and proposed to the Founder (F-P01E2-1). **BUILT 23 Oct 2026** on `claude/admin-portal-p01e2` from `main` `e19b538`; Codex REWORK on `9589afb` and delta REWORK on `945a5ca` repaired 23 Oct; delta-2 and delta-3 REWORK on `e56053a` / `37788f2` repaired 24 Oct; delta-4 REWORK on `10216db` left only D07, implemented 24 Oct to the approved D07 contract on `main` `098fe33` (Care's shared change, #492); Codex REWORK on `eb46a4a` (R-487-D07-01 … 03) and on `c6a81cd` (R-487-D07-04) repaired and rebuilt on current `main`; Codex review of the rebuilt head pending | P01-E, D-08a, the permission-matrix records step (#483) | medium / high |
| P01-F | ADM-008 | One normalised recurring-value contract shared by both surfaces (`core/recurring_revenue.py`); `plan_tier_code` mapping; fixture totals from section 2. **BUILT 19 Oct 2026** under D-06 (amended) and D-01 / D-01c: `PACKET_P01-F_ADM-008.md`; Codex APPROVED `9c7a108`, merged `5bccfb6`, **Founder accepted 19 Oct (D-23)** | ADM-007, D-06, D-01, D-01c | medium / money |
| P01-G | ADM-009 | Failed queries show unavailable/partial; configured is distinct from observed in integrations | ADM-001 | medium / medium |
| P01-I (F-P01A-1) | ADM-002 follow-up | Horse-view minor-owner flag and audit classification correct (owner lookup gains `minor_status`); secrets still excluded | P01-A merged; required before APG-01 closes and before ADM-011 | small / minors + audit |
| P03-GRANT (proposed; owner D-14) | new APG-03 row, or ADM-017 extension per D-14 | Restore a revoked horse-ledger grant through a grant policy (who may restore, owner consent) on the ADM-016 action contract | ADM-013, ADM-016, D-14 | medium / access |
| P01-H | ADM-006 follow-through | Server-enforced section map; legacy billing double gate removed; route lock extended to all platform routes | D-02 | medium / access |
| PM-D02 | ADM-005 entry / ADM-006 | Records step: `APG-01_PERMISSION_MATRIX_D02_D05.csv` (136 rows) + `.md`: the 77 D-08a routes' permission notes reconciled into the D-02 / D-04 / D-05 target per route, the P01-H change list (61 rows), findings F-PM-1 … 4, invariant test `test_permission_matrix_records.py`. **PRODUCED 22 Oct 2026**; Codex REWORK R-483-01..04 applied the same day; delta review pending; P01-E2 may start after it | D-02, D-04, D-05, D-08a | records / none |

The first dependency-ready build packet is **P01-A**. Its full packet text is in `PACKET_P01-A_ADM-002.md`.
