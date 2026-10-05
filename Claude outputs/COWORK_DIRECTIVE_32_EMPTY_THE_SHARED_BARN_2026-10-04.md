# Cowork Directive 32: move the non-suspended accounts out of `primary`

Issued 4 October 2026 by the engineering session. Decision:
FD-2026-10-04-46 ("Yes, move the non-suspended accounts out of primary").
Standing rules SR-01 to SR-05 apply; this is an SR-04 write, and the script
writes its own audit rows (SR-05). Ids, roles and counts only in every record.
Record on a new `directive 32` tab; evidence under `evidence/directive32/`.

## What it does

`backend/scripts/move_shared_barn_accounts.py` (logic in
`core/barn_joining.move_shared_barn_accounts`). For each user whose `barn_id`
is `primary`, null or empty, and who is not already in a private workspace:

- **suspended**: left exactly as it is, listed under `skipped_suspended`;
- **a staff role** (admin, barn manager, groom, working student): listed under
  `skipped_staff_role`, not moved;
- **everyone else**: `barn_id` becomes the standalone workspace id derived
  from the user id (`acct_owner_...`), `workspace: "private"`,
  `previous_workspace_id: "primary"`, `moved_from_shared_barn_at`. The update
  is guarded on the `barn_id` that was read. One audit row,
  `operator.user_moved_to_private_workspace`, with before and after values.
  The account's `account_memberships` mirror row is refreshed.

It moves nobody, and exits 2, if `primary` holds any horses, riders,
invoices, lessons, training, medications, owners or student profiles.
Platform roles are not touched. Nothing is deleted. A second run does nothing.

## Steps

| Step | Who | Action | Expect |
| --- | --- | --- | --- |
| 32.1 | Cowork | Read-only pre-state: users with `barn_id` `primary`, null or empty: ids, role, `account_status`, `platform_role`. Count of rows with `barn_id: "primary"` in each of the eight collections above | The nine accounts from F-30 (five suspended) plus UAT-R8 `ce7f0448` (null `barn_id`); all eight counts 0 |
| 32.2 | Cowork | Clean checkout of `release/production` at the commit the session names. Dry run: `cd backend && python -m scripts.move_shared_barn_accounts` | `blocked_by_barn_records: {}`; `skipped_suspended`: the five proof accounts; `moved`: the rest, each with its `to_workspace_id`. For `4b71fb1b` (suspended) nothing moves. For `9b083f21`, `to_workspace_id` should equal `acct_owner_e814b285653477df9a78b8ce`, the account it already owns |
| 32.3 | Founder | Read the list. Say "apply", or name an account to hold | "apply" |
| 32.4 | Cowork | `python -m scripts.move_shared_barn_accounts --apply` from the same checkout | Exit 0; same list; exit 3 if the tree is not clean `release/production` |
| 32.5 | Cowork | Read back | Each moved user: `barn_id` = its `to_workspace_id`, `workspace: private`, `previous_workspace_id: primary`; `platform_role` unchanged on `5c13fa5c`; the five suspended accounts unchanged; one audit row per moved account; each moved account's mirror row `account_type: individual_owner`, `barn_id: null`. Users still in `primary`: only the five suspended |
| 32.6 | Cowork | Second dry run | `moved: []` |
| 32.7 | Founder | Sign in on www as the platform super admin: the admin portal opens as before. Sign in with your personal account: it opens, and Settings offers "Create a barn or join one" | Both sign-ins work |

## Added 5 October: two hand writes, each on the founder's "apply" (SR-05)

- **32.8 Repair the invite membership row's stale account (F-30-10).** On
  `account_memberships` row `am_1daeca84bad485bb77c4f481` (user `3ef9e12e`,
  source `invite`): set `account_id: "bn12_uat_facility"`, guarded on the
  before-value `account_id: "primary"` and on `barn_id: "bn12_uat_facility"`.
  The F-25-2 repair corrected `barn_id` and left `account_id`. In the same
  apply, one audit row: `action: "operator.membership_record_changed"`,
  `resource_type: "account_membership"`, `resource_id` the membership id,
  `barn_id: "bn12_uat_facility"`, `actor_email: "(cowork)"`,
  `actor_role: "(operator)"`, metadata `{"directive": "32", "step": "32.8",
  "finding": "F-30-10", "fields": {"account_id": {"before": "primary",
  "after": "bn12_uat_facility"}}}`.
- **32.9 Re-read 31.8 check 3** after the promotion that carries the F-30-10
  code fix is live (the session names the commit): `3ef9e12e` holds exactly
  one `is_primary: true` row in bn12, the invite row; the `users_mirror` row
  reads `false`. The code fix matches the invite row on `barn_id` as well as
  `account_id`, so it holds whether or not 32.8 has run; 32.8 makes the row
  itself right.
- **F-30-9, the founder's choice.** If the founder says "apply": two
  `operator.user_record_changed` rows (one per account, covering
  `account_status` and `role_status` together), `ts 2026-08-21T14:39:00Z`,
  `ts_source: "support_proof_suspended_at"`, `after` as read today,
  `before: "unknown"` with `before_unknown: true`,
  `recorded_after_the_fact: true`, `finding: "F-30-9"`, actor `(operator)`.
  Never write `active` as the before-value. If the founder declines, the
  finding stands with the timestamp in the evidence file only.

## What to watch

- **`5c13fa5c` is the platform super admin.** Its platform role does not
  depend on its barn, so the portal is unaffected; 32.7 proves it. If the
  portal does not open after 32.4, roll that one account back first.
- **A signed-in session keeps working**: the barn is read from the user row on
  every request, not from the token.

## Rollback

Per account: set `barn_id` back to `primary` (or unset it for UAT-R8) and
unset `workspace`, `previous_workspace_id` and `moved_from_shared_barn_at`,
with its own audit row. The next startup rebuilds the mirror.
