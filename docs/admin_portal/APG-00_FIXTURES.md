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

### Subscriptions and billing (expected normalised MRR in cents; independent of code)

Inside the isolated harness, rows marked "eligible" below have `population: "customer"` (simulated). All amounts are USD. The harness catalog is a fixture row, not the production `plans` collection: `FX-PLAN-1` with `tier_code: "fx_plan_1"` and `monthly_price_cents: 4999`, `currency: "usd"`.

| Fixture | Cycle | Amount source | Status | Expected monthly-equivalent | Counted in proposed MRR |
|---|---|---|---|---|---|
| `FX-S-MONTHLY` | monthly | `amount_cents` 9999 | active | 9999 | yes |
| `FX-S-SIX` | six_month | `amount_cents` 74999 (Advanced Barn, FD-2026-09-14-01) | active | 12500 (74999/6 = 12499.83, rounded half-up) | yes |
| `FX-S-ANNUAL` | annual | `amount_cents` 149900 | active | 12492 (149900/12 = 12491.67) | yes |
| `FX-S-TRIAL` | monthly | 9999 | trialing | 9999 | **no** (trial excluded: plan Section 5) |
| `FX-S-PASTDUE` | monthly | 9999 | past_due | 9999 | shown **separately** as past-due recurring value |
| `FX-S-HALF` | six_month | `amount_cents` 74991 | active | 12499 under proposed half-up (74991/6 = 12498.5); current code `round()` gives 12498 (half-to-even, `admin_billing.py:124`) | yes; distinguishes the D-06 rounding policy from current behaviour |
| `FX-S-NOAMOUNT` | monthly | `amount_cents` absent; `plan_tier_code: "fx_plan_1"` → harness catalog `FX-PLAN-1` `monthly_price_cents` 4999 USD | active | 4999 (4999 ÷ 1), labelled "catalog fallback" | yes, flagged |
| `FX-S-UNKNOWNCYCLE` | missing | 5000 | active | **unknown**, not 0 | excluded and disclosed |
| `FX-S-CANCELLED` | monthly | 9999 | canceled | 0 | no |
| `FX-S-UAT` | monthly | 9999 | active, owner `FX-U-UAT` (`population: "uat"`) | 9999 | **no** (excluded population) |
| `FX-S-SYNTH` | monthly | 9999 | active, `population: "synthetic"` (as in a shared environment) | 9999 | **no** (excluded population; proves the shared-environment rule) |
| `FX-S-STORE-SANDBOX` | six_month | store, `store_environment: "Sandbox"` | active | 12500 | **no** (sandbox) |
| `FX-S-PAID-LOCKED` | monthly | provider says active; local `status: "canceled"` | mismatch | n/a | diagnostic fixture for ADM-018 |
| `FX-S-DUP` | two active rows for one `account_id` | | active ×2 | n/a | duplicate-plan fixture for ADM-018 |

**Independent expected totals** (proposed D-06 policy; harness only):

| Total | Members | Cents |
|---|---|---|
| Eligible explicit-amount MRR | MONTHLY 9999 + SIX 12500 + ANNUAL 12492 + HALF 12499 | **47,490** |
| Catalog-fallback contribution | NOAMOUNT 4999 | **4,999** |
| **Normalised active MRR (headline)** | 47,490 + 4,999 | **52,489** |
| of which flagged "catalog fallback" | NOAMOUNT | 4,999 (1 subscription) |
| Past-due recurring value (shown separately, not in headline) | PASTDUE | **9,999** |
| Excluded and disclosed as unknown | UNKNOWNCYCLE | count 1, value not summed |
| Excluded, not counted | TRIAL, CANCELLED, UAT, SYNTH, STORE-SANDBOX | 0 |
| Diagnostic only (not MRR inputs) | PAID-LOCKED, DUP | n/a |

Applying the current helper's half-to-even rounding (`admin_billing.py:124`) to this proposed eligible cohort yields 52,488 cents (FX-S-HALF gives 12498). This is a controlled calculation, not the output of any existing dashboard. The existing surfaces also differ in normalisation, status and exclusion rules, and were not exercised. The one-cent difference is intended: it shows which rounding policy an implementation applies.

**Exclusion tests (operational rule unchanged):** EX-1, in the harness, the same rows with `population: "synthetic"` contribute **0** to every total. EX-2, `FX-S-UAT` and `FX-S-SYNTH` contribute 0. EX-3, if the harness is started with a `DB_NAME` that is not a test database, it refuses before writing.

The rounding policy (half-up per subscription, then summed), the trial and past-due treatment, and the catalog-fallback flag are proposals within D-06.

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
| P01-D | ADM-003 (part 2) | Server-side: platform role requires MFA enrolment (D-03); step-up primitive | P01-C, D-03 | medium / high |
| P01-E | ADM-005 | Durable audit policy for privileged reads/actions; dunning tick and email-pass audited; denials audited | P01-A, D-08 | medium / high |
| P01-F | ADM-008 | One normalised MRR function shared by both surfaces; `plan_tier_code` mapping; fixture totals from section 2 | ADM-007, D-06 | medium / money |
| P01-G | ADM-009 | Failed queries show unavailable/partial; configured is distinct from observed in integrations | ADM-001 | medium / medium |
| P01-I (F-P01A-1) | ADM-002 follow-up | Horse-view minor-owner flag and audit classification correct (owner lookup gains `minor_status`); secrets still excluded | P01-A merged; required before APG-01 closes and before ADM-011 | small / minors + audit |
| P03-GRANT (proposed; owner D-14) | new APG-03 row, or ADM-017 extension per D-14 | Restore a revoked horse-ledger grant through a grant policy (who may restore, owner consent) on the ADM-016 action contract | ADM-013, ADM-016, D-14 | medium / access |
| P01-H | ADM-006 follow-through | Server-enforced section map; legacy billing double gate removed; route lock extended to all platform routes | D-02 | medium / access |

The first dependency-ready build packet is **P01-A**. Its full packet text is in `PACKET_P01-A_ADM-002.md`.
