# Role-scoping audit, 2 October 2026

Why this exists: on 2 October the riders list was found to return every rider
in a barn to any signed-in member (F-28-1, fixed in #305). That is one instance
of a pattern, so every route under `backend/routes` was read for the same
question: who can call this, and whose records does it return or change?

Method: a read-only pass over the route files, then each high-severity finding
re-read in the code before it was accepted. Two files outside `backend/routes` (`task_engine.py`, `notifications.py`) were
read afterwards as batch 3.

**Hard stop: no real barn is invited, and the pilot does not open, until
batches 1 and 2 are live in production.**

## Status

| Id | Route or area | What was wrong | Batch | Status |
|---|---|---|---|---|
| X1 | `POST /admin/tenant-reset` | Any barn's `admin` could delete setup data for every barn (no barn filter) | 1 | Fixed: platform `super_admin` only, refused in production; panel hidden |
| X2 | `POST /admin/users/{id}/grant-facility-access` | Any barn's `admin` could grant facility access to any user in any barn | 1 | Fixed: `super_admin`, `platform_admin` |
| X3 | `GET /admin/billing/*`, `GET /admin/barns`, `POST /admin/subscriptions/email-pass` | Any barn's `admin` read every barn's subscriptions and barn list | 1 | Fixed: platform billing roles; legacy page redirects to the portal |
| X4 | `/admin/review-queue*` | Any barn manager could list, approve or reject signups for every barn; two reads returned secret fields other than the password hash | 1 | Fixed: `super_admin`, `platform_admin`, `support_admin`; secret fields projected out (SR-01) |
| A0 | Every route | `role_status` of `pending_review` or `rejected` was never enforced; a public signup lands in barn `primary` with its role's full powers | 1 | Fixed: blocked at `get_current_user` outside sign-in, intake, account, support, subscription and notification paths |
| 1 | `PATCH /horses/{id}` | Free-form body from any barn member; `owner_id` writable | 1 | Fixed: management, trainer or the horse's owner; named fields; assignments for management; ownership never |
| 10 | `POST /invoices` | No role gate: any member could raise an invoice against any owner | 1 | Fixed: barn staff only |
| 2 | `GET /messages`, read receipt, attachment download | Barn-wide read of every message | 2 | Fixed: sender, addressee, participant or role audience; barn-wide notices; `staff_only` to staff; management reads the barn's inbox |
| 3, 4 | Lessons read and write | Any member reads all lessons; write not limited to staff | 2 | Fixed: non-staff read the lessons of riders they may act for; every write needs `training:write` |
| 5 | Incidents, emergency contacts | Barn-wide read, minors' contacts included | 2 | Fixed: staff read the barn; others the incidents they reported or on their own horse, without evidence or contacts |
| 6 | `GET /feature-modules/{key}` | Owners, parents and care providers read the barn's whole collection (emergency contacts, group messages, other owners' media) | 2 | Fixed: staff only; owners keep `/owner-portal/*` |
| 7 | Push preview | Owners and parents could list every queued message and its recipients | 2 | Fixed: `communication:write` |
| 8 | `GET /horse-ledger/{id}` | Non-owner, non-staff falls through to the staff view | 2 | Fixed: staff view for staff; owner view for the ownership set; 404 otherwise |
| 9 | Owners list and create | Barn-wide read of owner contact details; anyone could add an owner | 2 | Fixed: management and trainers read; others only their own linked record; management creates |
| 11 | `GET /dashboard/barn-board` | Barn-wide operational board to any member | 2 | Fixed: staff only |
| 12, 13 | Care records read and write | Not limited to staff and the horse's own people | 2 | Fixed: non-staff read only their own horses' records (`care_read_filter`); writes are staff only |
| 14 | Training records | Same | 2 | Fixed: non-staff read sessions shared with owners on their own horses; writes need `training:write` |
| 15 | Service requests list | Barn-wide | 2 | Fixed: management and trainers see the barn's; everyone else their own |
| 16 | Staff invites | Not limited to management | 2 | Fixed: setup roles on list and delete |
| 17 | Owner portal, vet branch | Vet role reads beyond its horses | 2 | Fixed: the branch is removed; providers read through grants |
| 18 | Care-plan changes | Not limited to staff | 2 | Fixed: full rows for staff; owner projection; 404 otherwise |
| 23 | Onboarding setup writes | Any member can add or hard-delete locations, feed templates, inventory, recurring schedules | 2 | Fixed: setup roles on every write (reads unchanged) |
| 26 | `prepare-payment` | No minor-account check | 2 | Fixed: `require_not_minor` |
| 19 | `POST /horses` | Who may add a horse | n/a | Fixed (FD-2026-10-02-43): management, a trainer or an owner; the owner is named at creation |
| 20 | `GET /safety-stops` | Owners and parents read the names of stopped riders and the reason | n/a | Fixed (FD-43): management and trainers only |
| 21 | `POST /incidents` | Who may file an incident | n/a | Decided (FD-43): open reporting stays |
| 22 | `POST /service-requests` | Who may request a service | n/a | Fixed (FD-43): own-horse rule for every non-staff role |
| 24 | Billing usage, `subscriptions/me` | Which roles see the barn's plan and usage | n/a | Fixed (FD-43): management, or the holder of a standalone subscription |
| 27 | `GET /horses`, `GET /horses/{id}` | Barn-wide by design, but the full horse document (owner, insurance, emergency notes) goes to riders and other owners | n/a | Fixed (FD-43): the owner chooses what fellow members see (`core/horse_sharing.py`); off by default |
| 28 | Lesson and training writes by a trainer | A trainer may change another trainer's lessons (the role gate is in; own-lessons-only is not) | n/a | Fixed (FD-43): own lessons only, plus those of a trainer whose cover offer they accepted; revocable |
| 25 | Trainer invoice authority | Whether a trainer invoices in the barn's name | n/a | Fixed (FD-43): a trainer over their own program (invoices they raised); the facility's invoices for management by role and for named staff or trainers while the grant is active (`core/barn_grants.py`) |
| T1 | `task_engine.py`: every `/tasks*`, `/task-templates*`, `/staff/{id}/activity`, analytics | No role check on any of the 18 routes: any member could read the barn's task board and complete, skip, void or reassign tasks | 3 | Fixed: staff for the board and completions; management or a trainer for templates, reassignment and materialising; your own activity or management's view |
| T2 | `GET /horses/{id}/timeline` | Only `horse_owner` was narrowed; a rider or parent read the staff timeline of any horse | 3 | Fixed: non-staff get the owner view of their own horse, 404 otherwise |
| N1 | `POST /notifications/sms/proof-send`, `POST /notifications/drain` | Any barn's admin could send a text to any number through the platform's Twilio account, or run the platform-wide dispatch | 3 | Fixed: platform roles only. The rest of `notifications.py` is scoped to the caller's own id |

## Batch 1 (this change)

- `core/auth.py`: `pending_account_blocked`; `get_current_user` refuses a pending
  or rejected account outside the short allowlist, after the verification check.
- `routes/admin_billing.py`, `routes/subscription_emails.py`, `routes/admin.py`,
  `routes/admin_review.py`: `require_platform_role` in place of the barn
  capability checks. A barn `admin` holds no platform role (FD-2026-09-20-28).
- `routes/horses.py`: role gate and field allowlist on the edit route. `barn_id`
  and `id` are still dropped silently, as before; any other unknown field is 422.
- `routes/billing.py`: invoice creation is staff only.
- Frontend: `/admin/review-queue` and `/admin/billing` redirect to the admin
  portal's Approvals and Billing; the reset panel in Settings shows only to the
  platform super admin.
- Tests: `backend/tests/test_role_scoping_audit_batch1.py`.

Production exposure for X1 to X4 and A0 is being sized by Cowork (finding
series F-30: counts of users in barn `primary`, of pending accounts and of
barn `admin` accounts; counts and role labels only).

## Batch 2 (inside one barn)

The shared rule is in `core/barn_scope.py`: staff (`admin`, `barn_owner`,
`barn_manager`, `trainer`, `groom`, `working_student`) see the barn; everyone
else sees what is theirs. "Theirs" for a horse is the owner portal's existing
rule (owner, co-owner, guardian, rider or lessee); for a rider it is
`rider_access.riders_visible_to`.

- Care reads narrow at one point, `core/horse_scope.care_read_filter`; care
  writes at one point, `_reject_provider_care_write` in `routes/care.py`.
- Lesson and training writes carry `training:write` at the route decorator.
- Messages: `barn_scope.message_visibility_clause` for the list,
  `message_visible_to` for the read receipt and attachment download.
- Tests: `backend/tests/test_role_scoping_audit_batch2.py` (two families in one
  barn; what one can read or change of the other's).

One residual, recorded so it is not lost: an approved account that
self-registered still sits in barn `primary` until the platform grants it a
facility. Batch 1 blocks it while pending; once approved it holds its role in
`primary`. Whether `primary` holds real data is Cowork's sizing read (F-30).

## F-30: production sizing (Cowork, read-only, 2 Oct 2026)

Counts, ids and role labels only. The founder confirms every account on
production is hers, staff, UAT-seeded or from a proof run: no outside users.

- **X1 to X4**: three barn `admin` accounts exist, two UAT-seeded and one
  suspended proof account. No tenant reset, facility-access grant or review
  decision appears in the audit log. From code: the reset writes
  `admin.tenant_reset` and the grant writes `admin.grant_facility_access`, so
  their absence means neither ran. Review decisions wrote only to
  `review_decisions`, never to the audit log (fixed below).
- **A0**: no pending and no rejected accounts, so the unenforced gate let nothing through.
- **Barn `primary`**: nine users and no barn records of any kind.

| Id | Cowork's observation | Status |
|---|---|---|
| F-30-1 | No `barns` row has id `primary`; every public signup joins one shared tenant with no barn record | Fixed forward (FD-2026-10-02-44). Existing non-suspended accounts move out under FD-2026-10-04-46 (`scripts/move_shared_barn_accounts.py`, Directive 32) |
| F-30-2 | A suspended proof account is the only `admin` in `primary`; no audit row for how it became admin; on 21 Aug it used the support portal with no platform role | Portal closed since FD-2026-09-20-28 (#168): every portal route calls `require_platform_role`. Account removal is Directive 31 |
| F-30-3 | A trainer created by invite has no `role_status` | By design an invited or legacy account has none and is active. Hardened: a marketplace signup in a reviewed role with no `role_status` is treated as pending |
| F-30-4 | Memberships disagree with user records (three cases) | (b) Fixed in the projection: the mirror yields `is_primary` to an accepted invite's own row, so the next startup leaves one primary per person per barn. Also fixed: a private workspace is mirrored as a personal account with no barn, not as a facility. (a) and (c) follow from accounts in `primary` and close with Directive 32 (FD-2026-10-04-46): the move puts each account in the standalone workspace its user id derives, which is the same id as the individual-owner account it already owns |
| F-30-5 | System and command-line audit rows default to barn `primary` | Fixed forward: a row with no user and no named barn is filed under `platform`. Existing rows stay as they are |
| F-30-6 | Staff and platform accounts share `primary` with public signups | Closes with Directive 32: each non-suspended account gets its own private workspace; platform roles are untouched |
| F-30-7 | Proof runs do not mark every account they create | Open: Directive 31 lists and removes the leftovers on the founder's approval |
| F-30-8 | Review-queue approve and reject wrote no audit row | Fixed: `admin.review_queue.approved` / `.rejected` |

## Standing rule SR-05 (accepted 3 Oct 2026, FD-2026-10-03-45)

Every operator write to a production datastore carries its own `audit_log`
row in the same change list, written in the same apply, with before and after
values. A script under SR-04 writes its rows itself (`core/barn_unification.py`
after F-29-1 is the pattern); a hand-run write uses
`operator.user_record_changed` or an action the directive names, with
`actor_role: "(operator)"` and the evidence path in metadata. A directive that
asks for a write without naming its audit row is incomplete.
| F-28-2 | (closed 4 Oct) | Cowork's re-read after promotion 49: every authenticated request line carries the account, barn and role; the only empty lines are preflights, token refreshes and refused requests |
| F-29-1 | The one-barn-record script's marker-only path wrote no audit row (four production rows, 2 Oct) | Closed 4 Oct: #325; Directive 29 step 29.7 recorded the four rows after the fact |
| F-30-9 | Two proof accounts were suspended before SR-04 and SR-05, with no audit row | Closed 5 Oct: dated by `support_proof_suspended_at 2026-08-21T14:39:00Z` on both rows; two after-the-fact audit rows written on the founder's apply, with `before: unknown` |
| F-30-10 | 31.8 at promotion 57: the mirror row for `3ef9e12e` was still `is_primary: true` beside the invite row | The #330 fix matched the invite row on `account_id`; production's row (repaired under F-25-2) has `account_id: primary` and `barn_id: bn12_uat_facility`. Fixed: match on either (#334, live promotion 58). Code half closed 6 Oct: Cowork's 32.9 re-read on `8ff5ba8` shows exactly one `is_primary: true` row for `3ef9e12e` in bn12, the invite row. The stale `account_id` on that row is repaired by Directive 32 step 32.8 (applied 6 Oct 06:16:42Z, read back: `account_id bn12_uat_facility`, one `operator.membership_record_changed` audit row). |
| F-30-11 | Cowork, 32.8 read-back 6 Oct: the trainer's invite membership row still carries `compatibility_key` `invite:primary:…:trainer`, embedding the account id the row no longer has | `upsert_invite_membership` matched only on that derived key, so a later invite acceptance for the same user, barn and role would have computed the current key, found nothing, and inserted a twin row. Fixed: the upsert matches on what the row is (`source`, `user_id`, `barn_id`, `role`), refreshes the key, and keeps the row's id (`$setOnInsert`). Closed 6 Oct: code half in #352; data half by Directive 32 step 32.10 at 06:27:56Z (key rewritten from the row's own fields, id kept, audit row; no twin existed on production). 32.8 (`account_id`) landed at 06:16:42Z the same morning, so F-30-10 is closed on both halves too |
| F-35-1 | Directive 35 A.1, 7 Oct: the one horse in bn12 has an assigned trainer (`9ecb73b8`, the BN13 role-smoke trainer), so community-help alerts route to the trainer at creation, not to management | Not a defect; the directive's cast assumed no trainer. Run as written with `route: trainer` recorded as the deviation; escalation ignores the route. Corrects the Directive 34 cast note: bn12 has two trainers (`9ecb73b8` BN13, `3ef9e12e` Directive 25); Part D withdrawn because neither has a production login |
| F-35-2 | The directive expected `route: admin`; the code constant is `barn_admin` | Directive text corrected |
| F-35-3 | `medication_logs`, `injuries` and `incidents` do not exist on production; `vet_records` exists at 0 | B.5's "no row written" reads as absence before and after |
| F-35-4 | Cowork's SR-04 pre-flight compared against a stale `origin/release/production` (promotion 62) from 5 Oct 17:02 until 7 Oct; 32.8 and 32.10 ran from `4fac94b` (promotion 58, deployed) while production was at promotion 64 | SR-04 held (a deployed `release/production` commit). Consequence checked: the F-30-10 guard change between the two commits would have altered nothing; one row touched on 6 Oct, 32.10's target. Runner now fetches before comparing and records the live promotion beside the checkout's (Cowork standing rules) |
| F-35-5 | UAT-R8 `ce7f0448` holds two `is_primary: true` `users_mirror` rows for one `account_id`: the seed's keyless row (`standalone_owner_membership_from_user`, own id, no `compatibility_key`) and the rebuild's keyed row inserted beside it on 30 Jun | Code: the rebuild adopts a keyless mirror row for the same user (keeps its id) instead of inserting beside it, counts and logs a twin when both exist, never deletes; mirror rows keep their id; the three seed scripts write the rebuild's row shape and give a barnless owner a private workspace on the user row. Data: Directive 32 step 32.11 deletes the seed row with its audit row on the founder's apply |
| F-35-6 | Founder, 7 Oct: a barn manager can describe meals in the setup wizard but cannot put a horse on one; no feed task ever appears | The wizard's `feed_templates` were never connected to the task engine, which builds feed tasks from `task_templates` (an Onboarding.jsx comment from the founder beta already said the scheduler was unwired). Built: `core/feed_schedule.py` and `routes/horse_feed.py`; the horse profile's Feed tab (`HorseFeedPanel`) lists the barn's meals and management or a trainer switches each on or off for the horse; on writes one daily `feed` task template linked to the horse at the meal's clock time in the barn's zone and materializes today's task at once; off deactivates it and drops future occurrences; deleting a meal in the wizard retires its templates. Directive 35 A.2 rewritten to use it |
| F-35-7 | Cowork, 7 Oct (its own number; the session's F-35-6 is the feed schedule): Directive 35 C.1(b) assumed the readiness body lists the Stripe catalog as validated; it does not | The catalog is validated at startup (`ensure_stripe_catalog`, lifespan 15.A) and witnessed by the startup log, not the readiness body. C.1(b) reads the startup log line of the current deploy instead. Directive text corrected |
| F-35-8 | Cowork, 7 Oct, at Directive 35 A.2: switching a meal on materialized fifteen feed tasks (today plus the engine's fourteen-day horizon), and a facility move (Directive 34) did not touch the engine's `tasks` or `task_templates`, so a horse that left would stay on the old barn's board for two weeks | Built: a completed facility move releases the old barn's schedule (`horse_moves._release_schedule`): a template that was only this horse's is deactivated and its future scheduled tasks removed; a shared template drops the horse, as do its future tasks; started or completed work stays as the barn's record; the move row carries `schedule_release` counts. The new barn puts the horse on its own meals |
| F-35-9 | Cowork, 7 Oct, Directive 35 A.4: `/community-help` renders a white page for an opted-in member (`ReferenceError: load is not defined`); the manager's view of the same route works | `MemberBoard` in `pages/CommunityHelp.jsx` passed the parent's loader `load` to `MyActivity` where it only had `onChange`, so every member's view of the board has thrown since the page was written (#52, 8 Sep; live since cutover). No member had ever rendered the board on staging or production. Fixed: `onChange={onChange}`; a page test renders the board as an opted-in owner. Promotion 68 carries it; Directive 35 Part A resumes at A.4 on that commit |
| F-35-10 | Directive 35 A.8, 8 Oct: the UAT manager completed the feed task from Today while the owner's community-help report sat pending; approval would have attached the report to the staff completion, rejection would have told the member a done feed was not approved, and an untouched report stayed pending forever | Founder decision FD-2026-10-09-52 (option A): the staff completion stands; the report closes as `superseded_by_staff` with no credit and no reviewer action, the member is told staff recorded it as done. Built: `core/community_help.supersede_pending_reports` from the engine's post-completion hook; `reconcile_stale_pending_reports` on queue and board reads closes reports left pending before the rule (production's `bf42ab9e…` closes on the first queue read after promotion 69); status pill "Recorded by staff" |
| F-35-11 | Cowork, 9 Oct, Directive 35 A.11: the Community Help page tells the manager that "a barn manager runs it manually" while the escalation loop is off, but no control calls `POST /community-help/escalations/run`; with `DISABLE_COMMUNITY_HELP_ESCALATION=true` nothing escalated by either path | Built: a "Run escalation check" control on the facility card for management (`barn:manage`), reporting how many open alerts were checked and how many escalated; the manual route and its audit row were already there. Promotion 69 brought forward to 9 Oct so Part B (B.1 at 15:26Z on 10 Oct) runs it for real |
| F-35-12 | Founder, 8 Oct (the FD-48 residual): a `barn_owner` could not open Add People. Cause: the capability map's `SETUP_ROLES` (`barn:manage`) held only `admin` and `barn_manager`, so a facility owner could not run setup, invite anyone, describe meals or switch community help on, although `core/barn_scope.BARN_MANAGEMENT_ROLES` already counted the owner as management (FD-2026-10-02-43 item 6) | Fixed 10 Oct: `barn_owner` joins `SETUP_ROLES` and the front end's `ADMIN_ROLES`; Add People admits the role; the owner's menu gains Add People and Move a Horse. Promotion 70 |
| F-32-1 | Cowork, 5 Oct: twelve of 33 `billing_events` not `ok`; a retryable `payment_intent.succeeded` beside a permanently failed `checkout.session.completed` for every live one-time checkout (27 Sep, 1, 2 and 5 Oct), all with no barn | The subscriptions endpoint also receives the events of one-time Connect payments (barn invoices, lesson packages), which their own endpoints handle. It refused the payment intent with 503 as "not synced yet", so Stripe retried for days, and recorded the session as a metadata failure. Fixed: both are acknowledged and recorded as `not_subscription_event`. The payments themselves were reconciled by their own endpoints (to be confirmed per event by Directive 33). The admin dashboard's two webhook counts tested statuses this ledger never writes; corrected |

