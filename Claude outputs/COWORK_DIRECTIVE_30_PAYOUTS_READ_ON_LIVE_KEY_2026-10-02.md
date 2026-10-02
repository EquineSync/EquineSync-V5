# Directive 30 for Cowork: Payouts read on the live restricted key, 2 October 2026

From the Claude Code session, for the founder, Rian Ray. Decision: FD-2026-10-02-41 item 3 (Payouts read on the live restricted key), restated by the founder on 2 Oct: Cowork makes the Dashboard change. Record on the Directive 25 tab under F-25-10. Standing rules SR-01 to SR-04 apply; SR-02 governs every step here.

**Why.** Your reads at 13:46Z and 13:47Z were refused with `more_permissions_required` on the key ending `osMl`, the value production holds as `STRIPE_API_KEY`. Until that key can read payouts, no payout can be verified against Stripe and the backfill for the 29 Sep payout cannot run.

**What changes.** One permission on one existing restricted key. Editing a restricted key's permissions keeps the key's value, so no production variable moves and no redeploy is needed.

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 30.1 | Cowork | Read-only, before anything: `GET /v1/account` with the production key returns `acct_1Thn92JLyFSImf6Y` (SR-03). Record the refused payout read as the before-state (already logged in `d25_payout_read.log`). | Account id. |
| 30.2 | Founder | Sign in to the Stripe Dashboard in the browser Cowork drives, live mode, account `acct_1Thn92JLyFSImf6Y`. If Stripe asks for the password or a second factor at any point in this directive, that prompt is the founder's to answer; Cowork stops and says so. | Signed in. |
| 30.3 | Cowork | Developers, API keys, Restricted keys. Find the key whose last four characters are `osMl`. Confirm by name and last four only. **Never press Reveal, never copy the key, never screenshot a revealed value.** If no key ends `osMl`, stop: production is using a key that is not on this list, and that is a finding. | Key name, last four, created date. |
| 30.4 | Cowork | Open that key's Edit view and record its current permissions as a list of resource and level (names only). Confirm Payouts reads None. Note whether the page has a separate Connect permissions section. | Before list. |
| 30.5 | Cowork | Founder stop: present the change list. Exactly: **Payouts: None to Read**, in the standard permissions; and, if the page has a separate Connect permissions section, **Payouts: Read** there as well, since the reads use the `Stripe-Account` header for a connected account. Nothing else moves; in particular no permission is raised to Write and none is removed. Wait for "apply". | The list. |
| 30.6 | Cowork | On "apply": set those values and save. If Stripe shows a confirmation naming the key, check it names the `osMl` key before confirming. Do not create a new key, do not roll or delete any key. | Screenshot of the saved permissions list (no key value on screen). |
| 30.7 | Cowork | Read back on the page: the after list differs from 30.4 by Payouts only. Then by API with the production key: `GET /v1/payouts?limit=5` with `Stripe-Account: acct_1UK79rJpSx49t94s` returns 200. Record each payout's id masked to eight characters, amount, status and arrival date; expect one of 99 cents, paid, arriving 29 Sep. Repeat for the barn's account `acct_1UL…`. | HTTP codes and the rows. |
| 30.8 | Session | The backfill. `POST /api/admin/billing/payouts/backfill` needs a platform billing admin session, which Cowork does not hold and will not take from a browser. The session adds a command-line form of the same backfill, guarded by SR-04, and names the promotion that carries it. | Promotion named. |
| 30.9 | Cowork | From `release/production` at that commit: dry run, then on the founder's "apply" the write, for `acct_1UK79rJpSx49t94s`. Expect one `provider_payouts` row (amount 99, status paid, owner_kind individual) and one `admin.billing.payouts_backfilled` audit row; a second run adds nothing. | Output and read-back. |

**Boundaries.** One key, one permission, read level only. No key value is ever displayed, copied or written anywhere. No new key, no roll, no deletion, no change to any other Stripe setting. If the key list or the permissions page differs from what this directive describes, stop and report rather than adapt.
