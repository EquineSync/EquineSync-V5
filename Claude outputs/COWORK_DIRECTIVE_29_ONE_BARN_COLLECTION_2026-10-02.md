# Directive 29 for Cowork: one barn record (F-25-3), 2 October 2026

From the Claude Code session, for the founder, Rian Ray. Decision: the founder's go on the F-25-3 plan, 2 Oct 2026. Record on the status sheet, tab `directive 29`. Evidence under `evidence/directive29/`. Standing rules SR-01 to SR-04 apply; this directive is an SR-04 write.

**What it is.** A barn's record was split across two collections with the same id: `barn` (the setup wizard's facility profile: name, facility type, disciplines, address, time zone, contact details, logo and banner, quiet hours) and `barns` (status, plan, Stripe Connect account, fee policy, billing settings). From the promotion that carries this change the app reads and writes one record, the `barns` row. A barn whose profile has not been copied yet is still read from `barn`; the field `profile_in_barns` on the `barns` row says which side is authoritative. This directive runs the one-time copy on production.

**What the script does** (`backend/scripts/unify_barn_collections.py`, logic in `backend/core/barn_unification.py`). For each `barn` row: profile fields with a value are written to the `barns` row with the same id (a different value already there is replaced and reported under `fields_replaced`, because the wizard's collection was the source of truth for the profile); every other field only fills a gap; the row is marked `profile_in_barns: true` with `barn_unified_at`; one `admin.barn.collections_unified` audit row per barn. A `barns` row with no `barn` counterpart is only marked. Nothing is deleted; `barn` stays. A second run changes nothing.

| Step | Who | Action | Evidence |
| --- | --- | --- | --- |
| 29.1 | Cowork | Read-only: counts of `barn` and `barns` on production, the ids in each, and for each id present in both, which profile fields differ (field names only). No `barns` row carries `profile_in_barns` yet. | Counts and field names. |
| 29.2 | Cowork | Check out `release/production` at the commit the session names, clean tree. Dry run: `cd backend && python -m scripts.unify_barn_collections`. Paste the JSON report: per barn `creates_row`, `fields_copied`, `fields_replaced`; `platform_only_marked`; `skipped_already_unified`. | The report. |
| 29.3 | Founder | Read the report. `fields_replaced` is the list to look at: each is a profile field where the wizard's value will replace what `barns` holds (for the UAT barn, expect `name` if the wizard's name differs from the seeded one). Say "apply" or name a field to hold. | "apply". |
| 29.4 | Cowork | `python -m scripts.unify_barn_collections --apply` from the same checkout. The script refuses with exit 3 unless HEAD is on `release/production` with a clean tree. | Output, exit code. |
| 29.5 | Cowork | Read back: every `barns` row carries `profile_in_barns: true`; for each migrated barn the profile fields equal the `barn` row's; `stripe_connect_account_id`, `stripe_connect_status`, `billing_settings`, `payout_eligibility`, status and plan fields unchanged from 29.1; one audit row per migrated barn; `barn` row count unchanged. A second dry run reports nothing to do. | Read-back. |
| 29.6 | Founder | As the barn manager on www: Settings shows the facility profile as before; the Billing page loads; an invoice notice names the barn. | Screenshot. |

**Rollback.** The copy is additive. To return a barn to reading its profile from `barn`, unset `profile_in_barns` on its `barns` row; nothing else needs undoing.

**Afterwards.** The session removes the read fallback in a later release, once 29.5 shows every barn marked. The `barn` collection is kept.
