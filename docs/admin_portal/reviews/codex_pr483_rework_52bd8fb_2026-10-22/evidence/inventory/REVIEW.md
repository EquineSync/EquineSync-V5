# PR #483 inventory review — exact head 52bd8fb7e73691cffb3a1ff9e8a3aafb8863ce9d

Read-only static review. No application imports, database/provider calls, or repository edits. The attached check script AST-parses and evaluates only named inventory assignment expressions with empty builtins and `frozenset` supplied. It checks the resulting sets against the CSV.

## Verified

- 136 rows / 136 unique method-path pairs.
- All 100 APG-00 rows carried.
- All 77 D-08a rows carried; their approved audit classes match and all permission notes are verbatim.
- All 112 `audit_policy.ALL_CLASSIFIED` routes carried.
- All 41 D-03 ordinary step-up routes plus both apply-only routes carried with correct step-up labels.
- Existing P01-E fail-closed/read/routine labels match the source sets.
- Editor adapter roles in `core/recovery_admin_editors.py:16` match the CSV adapter descriptions; sources retain live-role/target checks, and receipts are looked up by actor/barn/adapter/action/request identity before authorization (`editor_commands.py:55-56,141-147`).
- The 4 user-action aliases also call `_check_user_mutation_allowed` before effects (`admin_editor_commands.py:74-77,89-102`); SUP cannot execute approve/reject/reactivate/suspend now (`admin_portal/users.py:127-129`). Thus F-PM-2 describes adapter versus target roles, not a demonstrated current privilege bypass.

## Blocking finding: inventory absence is falsely called a nonprivileged route

CSV lines 49–55 and 57–60 set `d08_audit_class` to `not a privileged route (outside the audit inventory)` for eleven real platform-gated legacy billing / review-queue endpoints. In particular grant-facility-access (line 55) and review approve/reject (59–60) are sensitive access-changing actions and already carry D-03 step-up labels in the same rows. They are not customer-domain exemptions.

Source evidence:
- `backend/routes/admin_billing.py:199-209`: legacy router retains barn `admin:access` plus `_PLATFORM_BILLING_READ` / `require_platform_role`; `:483-491` grant is SA/PA with step-up before its effect.
- `backend/routes/admin_review.py:45-60`: read routes require SA/PA/SUP; `:68-72` and `:98-102` actions require the same platform roles and step-up.
- Neither of these router factories uses `AuditedRoute`. Their omission from `core/audit_policy.ALL_CLASSIFIED` does not establish that their audit protection is unnecessary.
- CSV lines 95–96 repeat the false nonprivileged label for provider invoice automation and trainer purchase repair. Those handlers explicitly enforce platform role and privileged-session/step-up (`service_provider_payments.py:731-738`, `trainer_billing_packages.py:868-883`); `audit_policy.OUTSIDE_P01E_ROUTERS` explicitly names them as outside follow-ups.

Impact: P01-E2's entry matrix treats existing unclassified protected routes as outside the privilege boundary, while its only explicit newly-discovered audit gap is F-PM-1's three notification routes. That can permit audit-completion work to skip customer data reads and privileged access mutations.

Repair: distinguish platform-only, platform branch, and customer-domain routes from audit inventory membership. For genuinely unclassified privileged rows, say unclassified / not covered by current P01-E wiring, name a follow-up owner/packet and classification prerequisite (without inventing Founder approval). Preserve E3/E5 explicit outside-packet ownership and their approved policy. An explicit unresolved record is sufficient here; no runtime change requested.

## Nonblocking accuracy note: change descriptions parse punctuation as roles

CSV line 49 current roles already include SA and AUD, yet `p01h_change_from_current` says `add SA AUD`; line 56 already includes SA and BA, yet says `add SA BA`. The parenthetical current-role tokens appear to be parsed as literal `(SA` / `AUD)` or `BA)`. Use normalized explicit role sets to produce change descriptions and validate before/after set membership. The target sets themselves remain clear. Also distinguish adapter entry roles from effective execution roles for user-action aliases: the SUP adapter role is already refused by the canonical preflight for four actions.

## Scope limits

The explicit verdict-only platform branch `/api/notifications/push-proof/send-me` is absent from this matrix. This is not a failure of the specific claim that the complete step-up inventory is covered, and is not promoted to a separate blocker here. No broad full-route security audit was performed.
