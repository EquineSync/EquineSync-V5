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
