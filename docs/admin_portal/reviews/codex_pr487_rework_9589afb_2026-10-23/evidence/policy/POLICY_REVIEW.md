# PR #487 policy, inventory and records review

Head: `9589afbc8c91e5f5ce094033a7551a32180bfb02`; base: `e19b538`.
Read-only source review in extracted head. No provider, staging, production, application lifespan or `.env` access.

## Blocking finding: retain the seed intent through the reset (P2)

Changed location: `backend/routes/admin.py:101-107`, especially `result = await run_seed(db)` at line 106. Related existing implementation: `backend/seed_data.py:21-31`.

The new fail-closed seed wrapper acknowledges `admin.seed.intent`, then calls the real seeder, which includes `audit_log` in its reset list and deletes that intent (and the preceding attempt row). The successful reply nevertheless states `audit_intent_recorded: true`; only the final `admin.seed` outcome survives. This does not meet D-08a's durable linked intent/outcome contract for the newly classified seed action, and a stop after deleting the audit collection can leave no record of an already-started destructive reset.

Reproduced by the real endpoint function, actual `required_action` and actual `seed_data.run_seed`, on a synthetic acknowledging DB and a synthetic super-admin with fresh step-up. The route was explicitly enabled in a non-production probe; production remains disabled and no production reachability is claimed. Trace: insert attempt, insert intent, delete all audit rows, insert outcome. Control with an unavailable audit store returns 503 and performs no reset effects.

Repair: preserve the durable intent and audit history outside the reset deletion set (or use a protected durable store the reset cannot clear), and test the actual seed implementation for retained linked intent/outcome plus a fault immediately after the audit-deletion boundary. Merely restoring an intent afterward cannot protect an interrupted reset.

Evidence: `probe_seed_route.py`, `probe_seed_route.json`, `probe_seed_route_stderr.txt`; lower-level corroboration in `probe_seed_intent.py` / `.json`.

## Non-blocking record / evidence correction

`PACKET_P01-E2_ADM-005.md:39-41` says 18 canonical actions and 11 aliases. The approved 29-row action set actually has **20 canonical routes and 9 aliases**. AE-5's request table covers 18 canonical routes, omitting `PUT /api/admin/billing/practices/{practice_id}/fee-tier` (shared helper) and `POST /api/seed`. Therefore the packet's claims that the tests cover every action need correction and/or the two missing cases. The seed omission matters to the blocking finding above. `test_admin_audit_p01e2.py:230` and the build record's AE-5 row also need precise coverage wording. Distinguish canonical routes from shared helper count if that was the intended grain.

The read tests similarly exercise all 45 templates but only twenty named success routes are required; many detail/receipt cases intentionally use absent placeholder IDs. This is bounded by the test docstring but the build record's phrase “every fail-closed read is 503” overstates it: the test only requires eight named routes to return 503 and otherwise rejects 200. Do not describe refusal-only placeholder coverage as positive-path durable receipt proof for all 45. No separate read-wrapper defect established here; parent owns detailed wrapper review.

## Confirmed coverage and integrity

- D-08a set equals the previous 77 `UNRESOLVED` keys exactly: 45 reads, 29 actions, 3 routine reads; action subtypes exactly match the accepted table.
- Prior P01-E's four Assist reads, eighteen actions, thirteen routine reads and action classes are unchanged; union is 112, sets disjoint, new `UNRESOLVED` empty.
- Five outside-router routes unchanged and excluded from `ALL_CLASSIFIED`; D-08b authority and E3–E6 packet boundaries correctly described.
- Sixteen F-PM-4 routes exactly match the accepted permission matrix, classified `uncovered`, outside `ALL_CLASSIFIED`; Founder proposals are visibly unapproved and behavior unchanged.
- Accepted classification CSV, permission matrix CSV, decision log, `core/permissions.py`, `core/privileged_session.py` byte-identical to base; no new permission enforcement or expansion inferred.
- Hash verification: controlling Founder decision pack 9/9, newly archived #483 final-head approval 11/11, P01-E2 build record 1/1. See `policy_records_verification.json` and reproducible `verify_policy_records.py`.
- No app-wide test run was performed by this reviewer. The two seed probes and pure Python inventory/hash assertions ran successfully. Parent owns CI and broader tests.
