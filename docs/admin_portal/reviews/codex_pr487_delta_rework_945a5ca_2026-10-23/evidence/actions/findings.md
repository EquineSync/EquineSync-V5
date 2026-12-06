# Handler integration review — PR487 945a5ca

Source read-only: `/private/tmp/equinesync-pr487-945a5ca/source`. All evidence is synthetic in-memory service state through actual FastAPI routers, actual `claims.run`, actual audit functions, and actual seed/rewrap services. No application lifespan, shared Mongo, environment file, external provider, staging or production request. Claims use the intentionally supported APP_ENV=test memory store; domain fake implements predicate/update mechanics relevant to the traces. `probe_handlers.py` ran with repository venv Python, exit 0; `probe_results.json` contains eight asserted cases. Root independently checks core claims and real Mongo.

## Confirmed findings

### A1 — preserve original input and actor when settling sibling claims (P2)
`core/admin_action_claims.py:581-582` calls `_settle(ctx, held, sibling)` using the current request callback/context. `routes/admin_billing_actions.py:1504-1534` reconstructs the old fee assignment from current request `tier`, `body.reason`, `user`, despite the old action_id and plan. Trace: actor A's standard→pro write lands, ack is lost, then actor B submits new-key standard with reason-B. Before B acts, A's ledger and success resolution are written as standard/reason-B/actor-B. The ledger is irrevocably keyed to A, so later retries cannot correct it. Same structure in KYC review, barn fee and webhook note completion warrants a sweep. Completion needs original immutable execution inputs and initiating actor, with any resolving actor distinguished; a new request must not invent old facts.
Evidence key `sibling_settlement_uses_other_input`.

### A2 — delayed set writes overwrite later state (P2, consolidate with root real Mongo)
`routes/admin_portal/support.py:235-236` stamps but does not predicate on proof absence. Same for assignment at 288-289; users 220-221; facilities 440/556; fee tier 1491-1502; webhook note and KYC override. Trace: A in_progress request stays in flight then raises; retry A applies, B resolves ticket, late original A matches and reopens it. This is same-key duplicate effect, not merely unspecified ordering between independent keys. Support-note append and barn-fee history correctly include `attempt.absent()` and provide repair precedent.
Evidence `late_set_write_overwrites_new_action`.

### A3 — completed suspend replay skips current permission and revokes new sessions (P1)
`users.py:209-211` moved `_check_user_mutation_allowed` into prepare; claims.run at443-454 replays/reconciles before prepare. `users.py:508-514` revokes sessions after the helper regardless of replay. Actual-router trace: SA suspends user, user is legitimately reactivated and obtains a new refresh row, same actor is demoted to support_admin. Reusing old key gives200 and revokes new refresh, while fresh-key attempt by demoted actor gives403. Current target remains active, so this is an unauthorized new effect by replay. Current action/target authorization must always precede replay/reconciliation; revoke operation must be in the action's once-only effect/completion boundary and must not affect later sessions. Review other user actions for moved target gates too.
Evidence `suspend_replay_bypasses_authority_and_revokes_again`.

### A4 — completed KYC replay mutates current pointer (P2)
`admin_billing_actions.py:1778-1780` unconditionally writes `last_admin_action_id` in complete(); `_replay` calls complete again. Actual-router trace: review A, later review B, replay A returns200 replayed and resets latest-action pointer from B to A. There remain only2 review rows, so deduplicating inserts alone is insufficient. Return receipt without mutations on completed replay; any recoverable remainder needs original-state or sequence predicate.
Evidence `completed_kyc_replay_reverts_pointer`.

### A5 — uncertain reset retry deletes post-reset data (P2, dev-only route)
`admin.py:103-121` calls full destructive run_seed anew for uncertain retries (`landed=None`). Actual-seeder trace: reset completes domain deletion then loses final barn-write ack (503); new horse is created; same-key retry runs reset again and deletes new horse. Same action has one intent but two destructive domains. Fix uses confirmed fixed reset membership/generation or blocks uncertain retry pending reconciliation. R-487-02's original intent-deletion defect IS repaired: intent and previous audit rows survive.
Evidence `seed_retry_deletes_new_records`.

### Advisory — rewrap replay pagination and mutable rederivation
`retention.py:145-153` stores counts/truncated only, so a completed page replay loses `next_after`; actual runner first response has truncated=true,next_after=draft-1 and replay only truncated=true. Persist sanitized pagination receipt too. Actual runner also rotates same row again on uncertain retry when active key configuration changes between attempts; first attempt's key configuration is not fixed on the claim, unlike a strict same-operation retry. Seed has the directly harmful instance; pinning derivation inputs deserves explicit treatment across the 5 rederivation routes. Crypto wrap/unwrap were synthetic functions; service loop/CAS actual.
Evidence `rewrap_replay_drops_pagination`, `rewrap_retry_uses_changed_configuration`.

### Advisory — user note copied into permanent claim plan
`users.py:202-215` puts arbitrary review_note into set_doc then stored plan. Actual request-info probe confirms `plan.set.review_note`. Contradicts module/handoff statements 'no free text' / 'never a note body', and adds an unretained plaintext duplicate of customer review text. Support/webhook note implementation avoids body persistence. No claim of exposure to unauthorized users from this probe.
Evidence `review_note_persisted_in_claim`.

## Coverage

- Users: approve, reject, request-info, reactivate and existing suspend share claims helper reviewed; replay permission and suspension side effects proven; note minimization proven. Top-level step-up remains before helper where present.
- Facilities: edit and reenable plans/proof/completion reviewed; absence predicate missing on effects; safe serializer excludes proofs. Existing disable remains outside new claims scope.
- Support: status/assign/notes reviewed; status delayed-write trace reproduced; note append atomic proof-absence correctly implemented; assignee privilege validation remains outside claims.
- Billing: both fee-tier forms share helper, original ledger corruption proven. Barn fee once-only push good, but completion current-request metadata sibling risk. KYC review pointer replay proven; override set proof lacks absence. Webhook note body outside claim, effect lacks absence; completion returns request body during sibling settlement. Both resyncs and payout backfill reviewed for provider read/rederive/completion/replay; top authority/step-up gates remain before run. No provider request made, no claim of full end-to-end replay validation for these three services. Resync ledger keyed insert avoids duplicates; payout replay filters stored ids against current list and may differ with current list window/state, not promoted without separate repro.
- Retention rewrap actual-service synthetic probes above. Nested counter allowlist now correctly preserves integer values and omits bool/other fields. Existing legal holds/retention-run unchanged by this delta.
- Seed actual service exercised, dev access/step-up gates retained, audit-log delete removed and guard present.
- Editor aliases: `core/admin_editor_commands.py:87-110` runs explicit preflight and source-version check before canonical callback, passes alias receipt id with ContextVar and resets in finally. GuardedDB retains full-row CAS and audit-bound proof. This is stricter than direct canonical invocation; findings A2/A3 are canonical reproductions. No speculative claim that alias bypasses those CAS/preflight checks.
- Core required_action: stable intent IDs and uncertain identity envelopes reviewed; root owns deeper store/lease/outcome review and real-Mongo confirmation.
