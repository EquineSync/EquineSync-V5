# PR #487 at 10216db — test delta and seed refusal review

Exact reviewed head: `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`. Source remained read-only. No new blocking test/caller defect found in this subreview. The known D07 receipt recovery issue remains open; this is not whole-PR approval.

## Measured results

- The prior 22-suite/node isolated regression selection: **421 passed, 20 skipped, 1 live deselected in 37.49 seconds**. Runner, socket-blocked isolation plugin, log and JUnit are retained here. This includes the original six fixture-repair suites, their imported fixture suites and bounded audit/admin/provider/records regressions.
- Independent seed gate and no-domain-access probe: **11 passed in 0.73 seconds**. Uses the real `routes.admin.build_router` and in-process HTTP requests, a fresh acknowledging audit store (or injected audit outage), a domain database that raises on every attribute/subscript access, and forbidden seeder/analytics callbacks. No external server, database, provider, application lifespan or scheduler ran.
- Parent reviewer owns the private real-Mongo cases, D02 settlement probes and source identity checks. Those results are not counted above.

The independent cases retain exact gate behavior: production and disabled routes 404; missing credentials 401; invalid credentials/non-admin 403; missing explicit confirmation 400; missing privileged verdict or stale step-up 403; otherwise eligible barn admin or platform admin 409 `starter_reset_unavailable`. Every case touched zero domain database attributes and called neither `run_seed` nor `track`. Missing Idempotency-Key does not reach a claim because this route always refuses before any claim or effect.

## Attempt evidence is bounded

Each healthy-store request persisted one `admin.seed.attempt` row with `outcome=denied` and the returned status. The injected audit outage still returned the same safe 409, persisted zero rows, and never touched domain data. This is the existing fail-open denial-audit policy: a refused action remains refused even if recording that refusal fails. A 409 alone does not establish durable attempt-row persistence. The builder's AE5b performs its healthy-store case first; its final stored-row assertion establishes the healthy attempt, not that the later down-store attempt persisted.

## Test delta is consistent with the new behavior

Retiring AC10/AC10b reset execution/retry cases is justified because the accepted alternative is to refuse execution until there is a writer-enforced maintenance boundary. AC9 now checks both existing domain records and prior history survive, no seed claim/intent/outcome exists, and a healthy denied attempt is recorded. AE5b covers store-up/store-down refusal. D06 inserts a preallocated-ID row after the refused request and checks both records survive; it no longer claims to exercise a delayed delete. The independent `NoDomainAccess` probe here supplies a direct zero-domain-call check.

The D02 test addition preserves both scheduled-override and default-policy modes and changes defaults/time between uncertain write and settlement. Parent's runtime review checks those semantics independently.

No existing business assertion in the prior 22-suite selection was weakened by this delta. D08's keyed fixture wrapper and raw-client missing-key/retry tests are unchanged; affected active UI callers remain editor aliases carrying their receipt identity. The source change in `users.py` only corrects the stale minted-key docstring noted at 37788f2.

## Startup caller: precise base boundary

`core/lifespan.py` and `core/config.py` are byte-identical to actual PR base `e19b538`; SHA-256 evidence is in `startup_identity.json`, with empty base diffs. The existing startup handler calls `run_seed` only when `auto_seed_enabled()` and `users.count_documents({}) == 0`. Auto-seed is disabled by default everywhere, production hard-disables it, and non-production requires explicit `ALLOW_AUTO_SEED` opt-in.

Base `run_seed` already used unrestricted `delete_many({})` on the listed collections. Current head removes the intermediate speculative ObjectId membership filter and retains the PR's exclusion of `audit_log`. No new startup invocation or permission was introduced relative to base. No frontend or operator-script call to `/api/seed` was found in the examined active source; `server.py` retains dependency injection of `run_seed`, while the only production-code invocation found is the pre-existing startup handler. Source-search output is retained.

A zero users count does not prove the whole database is empty, exclude delayed writers, or establish startup quiescence. That is a retained opt-in startup limitation, not a newly introduced HTTP reset bypass. This review did not run startup, change startup flags, or assert that the startup clear is safe with concurrent writers.

## Non-blocking wording

`backend/seed_data.py:37–39` still says a reset intent precedes execution and an outcome follows it. After this delta only startup calls `run_seed`, and that caller writes neither required intent nor linked outcome. Preserve the audit-log exclusion, but describe this comment as a preservation invariant or historical route behavior at the next substantive touch. Likewise “records the attempt” should be understood as an attempted fail-open audit write, with persistence confirmed only when the store acknowledges.

## Isolation and limits

All runs used `--noconftest` with only source classification hooks, blocked socket connects, disabled schedulers and an explicit skip for `_require_mongo`. The isolated regression selection is not full CI. The synthetic audit store validates call/order and retained rows only; it does not establish storage durability. There were no source edits, provider calls, shared/local service changes, GitHub mutations, staging actions or production actions.
