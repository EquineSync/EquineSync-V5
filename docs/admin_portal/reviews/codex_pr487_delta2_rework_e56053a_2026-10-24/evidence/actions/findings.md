# PR487 e56053a handler delta review

Exact source `/private/tmp/equinesync-pr487-e56053a/source`. Source untouched. Real handlers, claims, audit, seed, rewrap service, and auth refresh helpers exercised through isolated synthetic collections and routers. No lifespan, shared Mongo, provider, staging or production calls. Wrap/unwrap and recovery key config are synthetic; service loop and CAS are real. Fake implements relevant Mongo predicate semantics including ObjectId type bracketing, existence, comparisons, sort and insert uniqueness. Parent owns real-Mongo validation.

## Verified resolved

`probe_handlers.py`, exit0, eight asserted control cases in `probe_results.json`:

1. D02: actor A's pro assignment lands/lost ack, actor B's standard request settles A. A ledger and resolution retain pro/reason-A/actor-A; resolution names initiator and resolver separately.
2. D03: status update late after retry and later resolved action matches0, resolved remains.
3. D01: demoted support_admin gets403 for completed suspend replay and new-key request. Same-key replay by SA after reactivation returns200 without touching new refresh row.
4. D06: actual seed finishes domain work then loses final barn ack. Same-key retry held409, newly inserted horse survives; one intent.
5. Nprivacy: real request-info note absent from full stored claim, present only on target as intended.
6. D01: KYC review A, B, replay A preserves B pointer and exactly2 reviews.
7. Nrewrap: actual rewrap service's first success and replay both retain truncated=true and next_after=draft-1.
8. D06: actual rewrap lost ack after rotation; changed key config before retry does not cause second effect; retry409 held.

Source sweep confirms proof-absence conditions on scalar writes in users, facilities, support status/assign, fee tier, webhook note and KYC override. Completed `receipt` callbacks reviewed across all converted handlers; no remaining intentional domain write in receipt. KYC pointer completion uses expected previous pointer CAS. Fee/barn/KYC ledger completion uses plan/initiating actor or stored review row. User authorize now executes before replay. Aliases keep preflight and GuardedDB full-row CAS; parent/test agent owns D07 release path.

## Remaining D06 — the reset's generation boundary is not a membership snapshot (P2)

`backend/seed_data.py:19-39,60-62` uses highest ObjectId per collection and missing-created-at fallback as membership. Three actual-run_seed schedules reproduced in `probe_remaining.py` / `probe_remaining_results.json`, exit0:

- A horse inserted after reset started with a same-second ObjectId from another process that sorts below the old maximum is deleted, even with explicit later created_at. IDs use equal timestamp and different 5-byte process-random portions; ObjectIds are ordered by bytes, not global insertion order. Handoff acknowledges the narrower same-second limit but source still promises only original records.
- A new owner inserted after `started` but before the sequential generation read for owners is picked as that collection's max and deleted. This requires no same-second ordering edge. A collection-by-collection scan is not a consistent start-time snapshot.
- A new row inserted after generation with a non-ObjectId id and no created_at is deleted by the unconditional fallback clause. An absent timestamp cannot prove that the row predates this operation.

Same-key uncertain reset HOLD is fixed; these are remaining late/ongoing first-attempt deletes, not repeated whole run_seed. A generation must be evidenced in the records being deleted (e.g. frozen member IDs/versions or an operation-specific marker established safely, or exclusive reset maintenance/fencing) rather than inferred from ObjectId order or missing timestamps. Include all three schedules in regression evidence. Scope remains explicitly enabled non-production reset.

## D02 residual — a resolution's `after` can be a different action's result (bounded audit note)

`routes/admin_portal/users.py:234-238` still reads current user to build original action's `after` while reconciling. Trace: reject A applies then loses ack; separate approve B succeeds; retry A resolves `admin.user.reject` success with metadata.after.role_status=`active`. The immutable plan still says A set `rejected`. Fields do not distinguish historical action result from current reconciliation observation. This is the parent-requested bounded note; no additional domain effect occurs. `facilities.py` reenable complete similarly reads live status for after_status. Prefer plan-derived proven result plus separately named current observation, or name/time-bound the current observation explicitly. The fee-tier D02 blocker itself is resolved.

## Suspend verification limitations (separate from repaired replay finding)

`routes/admin_portal/users.py:521-531` checks target's same suspended_at then revokes rows created_at<=handler-entry suspended_at. Additional actual issuer/consumer probe:

- A refresh token minted while the request is paused just before its user mutation has created_at later than the handler-entry cutoff. It gets no revoked_at even though it existed before actual suspension committed. After reactivation, real `consume_refresh_token` accepts it. This is a consequence of the new clock cutoff; it is not a replay permission bypass.
- Older real refresh row does receive revoked_at, but remains revoked=False and real consume accepts after reactivation too. This `revoked_at` vs `revoked` mismatch predates this rework; do not silently promote it into the required delta without a scope decision. Actual `auth_security.issue_refresh_token`/consume schema differs from synthetic new D01 fixtures. These tests only establish timestamp-field mutation, not actual credential invalidation.

Evidence prints no token or token hash, only timestamps, status flags and consumed-proof booleans. Current suspension itself still blocks refresh at the auth route via account_status; acceptance is demonstrated after legitimate reactivation. Parent can retain as explicit follow-up/advisory and avoid conflating it with D01 replay, which is resolved.

## Other boundaries

- Payout backfill and both resync paths: top role/step-up gates retained, stable ledger and read-only receipt inspected; no provider execution tested. Uncertain rederivations are now globally held before reexecution. Their comments still claiming same-key provider rederivation are stale (nonblocking wording).
- No assertion of complete interleaving coverage across independent action keys. Existing permission policies and production reset prohibition remain unchanged.
