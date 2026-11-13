# Launch migrations and backfills (FD-2026-09-09-02, FD-2026-09-09-25)

Status: `BUILT` — the six migration and backfill categories RF18 listed are launch scope by founder decision (9 Sep 2026). This document is the operating reference for sizing them against production, rehearsing them on restored data, and applying them at cutover. The code is `backend/core/launch_migrations.py`; the runner is `backend/scripts/launch_migrations.py`; the read-only sizing script is `scripts/launch_migration_sizing_audit.js`; tests are `backend/tests/test_launch_migrations.py`.

## The rule

Every function is idempotent and additive. A legacy row is migrated once and then carries `migrated_to` (target collection, id, time); the canonical row records its legacy source (`legacy_source`, `legacy_record_id`, or the task payload's `legacy_source`); nothing is deleted. Migrated legacy rows are archived (`archived_reason: migrated_to_canonical`) so the superseded surfaces stop listing them. Rows the migration cannot place safely are left untouched and listed as unresolved for the founder; they are never guessed at.

| # | Category | From | To | Rule | Unresolved when |
| --- | --- | --- | --- | --- | --- |
| 1 | `staff_tasks` | `staff_task_assignments` (Staff Tasks feature module) | Task Engine `tasks` + a `task.created` event | One ad-hoc task per assignment, category `custom`, scheduled at the legacy due time (else creation time), assignee from the stable staff id when present, status `complete` → `completed`, every other legacy status → `scheduled` with the legacy status kept in the payload. | no title |
| 2 | `supply_inventory` | `supply_inventory_items` (Supply Inventory feature module) | `inventory` | One inventory row per item; category mapped onto the canonical set (`feed`, `hay`, `bedding`, `supplement`, `medical`, `other`); location and legacy status folded into notes. | no name |
| 3 | `owner_media_updates` | `owner_media_updates` (Photo & Video Updates feature module) | `owner_updates` | One published `routine` owner update per record, body from the caption with the media URL appended, `owner_only` → `owner_facing`, everything else `internal`; the horse is resolved by exact name within the barn. | no horse name, or the name matches zero or several horses |
| 4 | `staff_identity` | `staff_shifts`, `staff_task_assignments`, `shift_handoff_reports`, `time_clock_entries` rows carrying a staff name but no stable staff id (RF8's identity fields) | the same rows, stamped with `staff_user_id` / `assigned_user_id` / `outgoing_staff_user_id` / `incoming_staff_user_id` and the trusted display name | The name (or email) must match exactly one same-barn staff user. | zero or several matches |
| 5 | `leasee_access` | sizing only | — | No leasee data model exists before FD-08 (the leasee grant and revocation model), so there is nothing to migrate; sign-ups declaring a lessee relationship are counted for sizing. | — |
| 6 | `limited_trial` | `users` created through `limited_individual_owner_trial` | the same rows, stamped with `limited_trial_expires_at` (creation time plus seven days) | Enforcement lives in `core/limited_trial.py`; the stamp makes the window explicit for accounts created before the rule. | — |

Order matters in one place: `staff_identity` runs before `staff_tasks`, so migrated tasks carry stable assignee ids.

## Limited-trial enforcement (category 6)

RF5 documented the limited seven-day individual-owner trial for riders, guardians, and staff who have no invite; RF7 recorded that nothing enforced it server-side. The rule now:

- A limited-trial account is a `horse_owner` created through the `limited_individual_owner_trial` enrollment path (FD-06 stores the path at sign-up).
- The window is seven days from account creation; `limited_trial_expires_at` is stamped at sign-up and backfilled by category 6.
- While the window is open the account may hold one horse (`409 limited_trial_horse_cap`). A horse the trial account creates is owned by that account.
- After the window closes, and until the account converts, creating or editing a horse is refused with `402 limited_trial_expired`. Reads continue: the horse-owner data-continuity carve-out that governs dunning applies here too.
- Converted is `core.paywall_gate.has_paid` for the account's own workspace (13 Nov 2026): a paid plan in force there, or a payment once collected and kept. The user row's `subscription_status` and `membership_tier` are not read: Checkout and its webhooks do not write them (only sign-up and the legacy membership routes do). A converted account has no horse cap and no expiry.
- If the plan cannot be read, the guards answer `503 plan_check_unavailable` with `Retry-After`: the limits are not lifted and nobody is told their trial has ended. A Quick Add form's attempt is released, so it can be sent again.
- `/auth/me` carries `limited_trial` (`expires_at`, `expired`, `converted`, `horse_cap`, `days_remaining`), the same state the guards enforce. When the plan cannot be read it carries `unavailable: true` with `expired` and `converted` null.

## Payroll staff-name filter (FD-25)

The founder retires the admin payroll staff-name filter after backfill verification. The runner reports `payroll_name_filter_retirement_ready` as true only when no `time_clock_entries` row is name-only after category 4 has run, and an **applied** run records that value in the `launch_signals` collection (audit `launch_migration.signal_recorded`); a dry run only projects it.

The payroll export (`POST /staff-portal/payroll-export`, `routes/backlog.py`) reads the recorded signal on every call:

| Signal recorded | `staff_name` in the request | Manifest `filters.staff_name_filter` |
| --- | --- | --- |
| none, or `false` | applied as the legacy exact-name filter | `legacy_until_backfill_verified` |
| `true` | refused with 410 and a message naming `staff_user_id` | `retired` |

Nothing is removed by hand: applying the backfill on production is the retirement, and a later applied run that finds new name-only rows records `false` and reopens the filter until they are resolved. `staff_user_id` is the selector in both states.

## Superseded surfaces (FD-25)

The three feature-module pages already redirect to their canonical surfaces: `/staff-tasks` → `/today`, `/supply-inventory` → `/inventory`, `/owner-updates` → `/review-queue` (RF17). The migrations move the data those pages held into the canonical collections, so nothing is left behind the redirects. Readiness and integration pages stay visible only as labelled readiness or status surfaces; RF17's rows hold that line and report `ready`.

## Running it

1. **Size on production, read-only.** Paste `scripts/launch_migration_sizing_audit.js` into `mongosh` against production (founder-run, like the `barn_id` audit). Record the counts in the founder decisions log; they sequence the work.
2. **Dry run on the restored-data rehearsal environment** (cutover plan §3):

   ```bash
   cd backend && python scripts/launch_migrations.py --json launch-migrations-dry-run.json
   ```

   Review every unresolved row. Fix the source data (a horse renamed, a staff name corrected) or accept that the row stays in its legacy collection.
3. **Apply on the rehearsal environment**, then re-run the dry run: it must report zero pending rows and the same unresolved list.

   ```bash
   cd backend && python scripts/launch_migrations.py --apply --json launch-migrations-applied.json
   ```

4. **Apply on production on cutover day** (cutover plan §5), after the rehearsal has passed, using the same command. Every applied category writes an audit entry (`launch_migration.<category>`).

The runner never runs at boot and never runs itself; a category is applied only when someone passes `--apply`.
