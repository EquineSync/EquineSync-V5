# Codex technical review: PR #420 — REWORK

Reviewed head: `cfe76c441df75365e88e5f2e2cc3fda907ff000c`  
Base: `7bbcf8bac5a0914dd521a1d46f39b7a5984f602a`  
PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/420  
Review date: 15 October 2026, America/Chicago. Evidence timestamps retain UTC; some are 16 October UTC.

**REWORK: five blocking findings. Keep auto-merge off.** This reviews P01-E against accepted amended D-08, including its integration with the #406 base. It does not approve the earlier head, accept the packet, complete ADM-005, close APG-01, or authorize staging or production work.

The intent-before-action and required Assist-read boundaries work in the supplied tests. The remaining failures concern retry safety, truthful mutation outcomes, editor-command integration, and classification completeness. Passing CI does not cover these fault cases.

## Blocking findings

### R-420-01 — P1: an uncertain credit can be issued again without a stable operation identity

Primary: `backend/routes/admin_billing_actions.py:529-535`. Supporting: `backend/core/audit.py:400-420`; `backend/routes/subscriptions_webhook_handlers.py:1086-1100`; packet lines 64–69.

The credit call sends neither provider idempotency options nor action metadata. `required_action` generates a fresh action UUID for each request. If the provider commits the credit but its reply is lost, the first request returns a generic HTTP 500, with no reconciliation ID in the response and no local ledger entry. Retrying the same intended operation sends another credit under a new audit ID. Existing resync accepts subscription, invoice and payment-intent objects; it does not reconcile customer balance transactions or consume this action ID. The packet's assertion that the existing resync routes implement safe retry is therefore unsupported.

**Reproduced:** a fake provider committed then raised on the first call. First request: 500; retry: 200; two identical credit calls, two audit intent IDs, only one local ledger row. No provider network request was made. Evidence: `evidence/actions/test_action_faults.py`, `action_faults_pytest.txt`.

**Required correction:** persist a stable identity for the logical operation across attempts, carry it into provider idempotency/correlation where supported, and expose a safe uncertain receipt with a reconciliation path. Reconcile or refuse replay while the first outcome is unknown. Cover provider-response loss and local-ledger failure after provider success; verify a retry cannot create a second effect. Do not collapse two intentionally separate credits merely because their amounts match. Apply the same reasoning to the other external actions the packet claims are safely retryable, or explicitly leave unsupported reconciliation work open without claiming D-08 is satisfied for it.

This is an unmet requirement of the newly claimed D-08 contract; the review does not claim this PR first introduced the older possibility of duplicate credits.

### R-420-02 — P2: a committed database mutation can be recorded as failed

Primary: `backend/routes/admin_portal/users.py:207-214`; sibling `backend/routes/admin_portal/facilities.py:512-518`. Supporting: `backend/core/audit.py:411-419`.

These required-action blocks omit the side-effect-start marker before the database update. When a write commits and its acknowledgement is lost, or a subsequent read fails, the context manager records `failed` because `external_started_at` is unset. The target may already have changed. The same source pattern appears in provider-invoice void and legal-hold place/lift; those siblings were inspected, not separately fault-injected.

**Reproduced:** the update wrapper applies the change then raises a synthetic timeout. User suspend and facility disable both return 500 with the target actually suspended/disabled, while the audit outcome is `failed` and started-at is null. Evidence: the two landed-update cases in `evidence/actions/test_action_faults.py` and their output.

**Required correction:** include potentially committing local database writes in the side-effect boundary. Preserve uncertainty until readback, atomic proof or a transaction establishes the outcome; keep pre-write validation failures distinct. Preserve known before-state and associate reconciliation with the operation. Add landed-write and post-write-read failure coverage for each affected wrapper family. An audit failure must not imply the domain operation did not occur.

### R-420-03 — P2: the actual editor-command flow discards the outcome-audit warning

Changed anchors: `backend/routes/admin_portal/users.py:214` and `backend/routes/admin_portal/facilities.py:518`. Integration: `backend/core/admin_editor_commands.py:93-108`, `backend/core/editor_commands.py:54-55`.

The raw endpoints append `act.summary()`, but the #406 editor adapter reduces their result to `{id, ok, note_id?}`. The generic receipt projection independently removes the audit fields, and domain-proof reconciliation retains only `{id, ok}`. The current admin web actions use these editor commands. Successful mutation with failed outcome-audit persistence therefore looks like an ordinary completed command, including when the stored receipt is fetched.

**Reproduced:** on a fresh local Mongo database, the real router/editor machinery performed suspend and disable. A synthetic audit store acknowledged intent and failed only the outcome write. Both POST responses and GET receipts returned 200/completed with `{id, ok:true}`; neither exposed the action ID or `audit_outcome_recorded:false`. The domain changes were present and only intent audit rows were captured. Evidence: `evidence/ui/repro_editor_audit_loss.py` and `.json`. This proves the integration behavior with real domain persistence and an injected audit failure, not live audit-store behavior.

**Required correction:** retain a narrowly allowed audit status and action identity through the admin adapter, receipt projection, stored receipt and reconciliation. Present the degraded result on the actual admin workflow. A proven domain effect and a persisted outcome audit are separate facts. Test ordinary completion, lost outcome audit and recovered receipts; do not replay a domain effect to repair its audit record or broadly expose private callback fields.

### R-420-04 — P2: 26 privileged editor routes escape the classification contract

Primary: `backend/tests/test_admin_audit_durability_p01e.py:463-467`; classification inventory `backend/core/audit_policy.py`. Supporting registration: `backend/core/admin_editor_commands.py:33-108`.

The new completeness check selects only `/api/admin/...` and `/api/seed`. The covered portal router also mounts 26 privileged editor method/path pairs from #406 under `/api/editor-sources/admin_*` and `/api/editor-commands/admin_*`. All 26 classify as `unclassified`; none appears in the 51 unresolved entries or the five named outside-router entries. These include the suspend/disable command aliases and four source reads whose review payload can contain customer email, support descriptions and internal notes. The source handlers do not write an audit row. The two retention routes were correctly identified after the rebase, but they are not the only relevant additions.

**Reproduced:** enumerate the same mounted router used by AD-19 and call `classify` for every admin editor route. Result: 26/26 unclassified, all mounted as `AuditedRoute`. Exact paths are in `evidence/ui/repro_admin_classification.json`; this inventory requires no database operation.

**Required correction:** include these administrative adapters in the explicit route inventory and completeness test. Preserve already-decided critical-action behavior on aliases; record genuinely unresolved source/receipt choices explicitly rather than inferring routine status from a URL. Update counts, packet, build record, backlog and handoff. Add a guard proving an administrative route cannot evade the inventory merely by using an editor URL. This does not require deciding every remaining Founder classification now, nor assert that this PR created the #406 routes.

### R-420-05 — P2: the alerts routine-read classification relies on an incorrect payload description

Primary: `backend/core/audit_policy.py:71`, with its premise at lines 11–14; packet lines 91–94. Supporting payload: `backend/routes/admin_portal/alerts.py:172-211`.

The routine category is justified as returning no per-customer records, yet alerts returns individual customer references, facility IDs/names, approval/payment/subscription status, and audit-derived actor email. The explicit D-08 requirement cautions against treating a list/report as routine automatically; a customer-specific alert list needs an accurate classification basis.

**Reproduced:** through the mounted router with audit inserts failing, alerts returned 200 with customer `cust_pending_123` and facility `b1` / `Barn One`, while zero audit rows persisted and policy was `routine_read`. Evidence: `evidence/primitives/test_alert_classification.py`, `alerts_repro.txt`.

**Required correction:** correct the payload description and move this classification to unresolved pending the appropriate explicit decision, or implement a specifically authorized classification supported by the actual payload. Do not assert that all customer-containing reads must automatically be Assist-style fail-closed; the issue is the unsupported routine classification and its false premise. Add payload-aware audit-failure coverage and reconcile inventory counts. This is a review of the new policy claim, not a claim of a newly introduced permission expansion.

## Non-blocking note

**N-420-01 — make audit-health text describe an observation.** `AdminLayout.jsx:38-44,54-66` silently hides an initial health-fetch failure, retains a previous count after failed refresh, and says all money/messaging/critical actions are refused while the banner shows. The flag actually describes a rolling ten-minute, process-local failure history; it is not a global disable switch, and a fresh successful required audit can permit an action while earlier failures remain in that window. Bound the copy to configured fail-closed operations and their own persistence checks. Prefer explicit unknown/stale state with observation time and process scope. A failed health request is not proof the audit store failed. No shared health service is requested. Three reviewer Jest probes document the current behavior; this note is not an additional approval blocker.

## Independent validation and limits

| Check | Reviewer result |
|---|---|
| Exact head/base and authored diff | Verified; 35 changed files; 1940 insertions / 231 deletions |
| Focused backend regression | 314 passed, zero skips, four deprecation warnings; 18 test files including P01-E, guards, existing audit, affected action families, Assist and role isolation |
| Additional fault reproductions | 4 passed in a combined rerun; these tests assert the defects, not the desired fixed behavior |
| Editor command integration | Two real local-Mongo domain-persistence scenarios with synthetic audit-outcome failure; responses and receipts captured |
| Classification inventory | 26 omitted privileged editor method/path pairs |
| Frontend focused suite | 6 passed in two suites: 3 submitted cases plus 3 reviewer observation probes |
| Authored whitespace | `git -c core.whitespace=cr-at-eol diff --check BASE HEAD -- . ':!docs/admin_portal/reviews'` exits 0 |
| GitHub state at final read | Exact head unchanged; OPEN, REVIEW_REQUIRED, auto-merge null; all six returned check/status entries successful |

Tests used isolated source archives. The focused backend runner verified the local Mongo server as **8.3.4** and removed its synthetic database. The editor probe uses a separate fresh synthetic database and drops it in `finally`. Existing application source and the builder's checkout were not edited. Provider calls were mocked; no staging, provider or production operation was performed.

The builder's full 3400-test backend result, whole-frontend isolated/full-run comparison, CI-mode build and pre-rebase mutation counts are not represented as independently rerun here. The two reported whole-suite frontend failures were not independently attributed to load; an isolated pass alone would not establish that cause. Current GitHub CI is green, which does not invalidate the reproduced failures above.

The read-before-disclosure projection restrictions, role boundaries and existing unresolved-policy limits remain part of the next review. The already documented 51 unresolved classifications, outside-router scope and process-local health are not independently treated as blockers merely because they remain unfinished; R-420-04 identifies additional omissions, and R-420-05 identifies a false classification premise.

Return a new exact head with dispositions, fault-path regression evidence and records matching the final implementation. If #419 or another change lands first, reconcile and return the rebased head. Keep auto-merge off until fresh technical review. No approval is granted by this report.
