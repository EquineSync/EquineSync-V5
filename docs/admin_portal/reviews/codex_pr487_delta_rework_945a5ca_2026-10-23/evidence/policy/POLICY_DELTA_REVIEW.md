# PR #487 rework policy / claim review at 945a5ca

Read-only extracted head `945a5cafaf92a6c305540413a747f5f55f858500`. Synthetic probes; no lifespan, provider, staging, production or `.env` access.

## Blocking: stale lease owners can execute a different, unpersisted plan

Locations: `backend/core/admin_action_claims.py:363-368`, `469-485`; actual impacted independently-generated ids: `backend/routes/admin_billing_actions.py:1743-1764`.

`_set` returns True even when its `{_id, lease}` conditional update matched zero rows. `run` treats that as confirmation that the plan was persisted and proceeds to the effect without fencing against a replacement lease. If request A pauses during `prepare`, then its lease expires and same-key request B takes over and saves a newly prepared plan, A can resume and execute its unpersisted plan. For KYC review, each prepare generates a distinct review and ledger id; the effects therefore do not collide and the same identity produces two reviews. B's deterministic intent can be the sole persisted intent even though A's different plan also executed.

Actual `claims.run` and `audit.required_action` probe (`probe_stale_prepare.py/.json`): same actor/action/target/key/payload; A prepares `review_A`, B takes expired lease and prepares `review_B`, A resumes and both effects commit. Both return success and the **same action id**, two review records exist, the claim's only stored plan is B, and the only intent describes B. Callback plan ids model the real KYC prepare's generated ids; no real DB or provider used.

Repair: require acknowledged, matched lease ownership for plan/state persistence; establish one durable first plan before effect and reuse it on takeover; fence stale attempts at effect/completion boundaries. Add a true overlapping-owner regression (pause during prepare, expire/take over, then resume both). A test that only inserts a pre-expired inactive row does not establish this behavior.

## Record / privacy note

The packet at line 95 and the build record's rework row promise that claim plans never contain a note body. `routes/admin_portal/users.py:203-216` puts the request's review note in `set_doc["review_note"]` and returns that dictionary as the plan; `claims.run:472-474` persists it wholesale. Facility edit plans likewise contain changed contact values. No new response exposure was demonstrated, but the new indefinite-retention claims collection is not text-free as described. Either minimize protected plan values or explicitly document its actual data/retention contract; keep support/webhook-specific exclusions distinct from a blanket promise.

## Verified corrections / integrity

- Prior R-487-02 seed deletion corrected: actual seeder over synthetic DB retains preexisting history, seed intent and outcome and makes no audit-log deletion (`probe_seed_retention.py/.json`).
- Packet now states 20 canonical routes + 9 aliases and bounded read success/refusal evidence. The earlier build-record rows remain historical under the original run table; later rework row records new coverage.
- Policy module, permission matrix, controlling class table and decision log are byte-identical to prior reviewed head. The exact 77 approved class mappings remain intact, including F-PM-4 boundaries.
- Prior review archive: **34/34** sums, **35/35** stored members byte-identical to resident original pack. Founder decision pack **9/9**; refreshed build record **1/1**. See `verify_records.py` / `records_verification.json`.
- New deterministic audit ids prevent repeated identical intent inserts, but they do not fence competing claim owners or establish that competing plans were identical; the lease probe demonstrates this distinction.

Parent review owns sibling reconciliation, handler completion and re-derivation concerns; those are not duplicated here.
