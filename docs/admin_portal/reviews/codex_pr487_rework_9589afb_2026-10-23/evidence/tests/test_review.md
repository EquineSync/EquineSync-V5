# Independent test and fixture review — PR #487 at 9589afb

Scope: repair 64ef710 -> 9589afb and the surrounding changed test harness. No repository source, test, .env, GitHub or deployed service was changed by this review.

## Verdict

No blocking finding in the six-suite CI repair. Each added fixture installs the existing acknowledging in-memory store at `core.audit.db`, function-scoped through pytest's `monkeypatch`. It does not patch `record_required`, the audit policy, a route guard or an assertion. Existing suite-local capture functions remain as before. The fixtures in `test_admin_portal_dunning` do not travel with a plain import of its client factory; the new lifecycle fixture addresses that dependency correctly.

The repaired tests still reach the actual fail-closed audit path. An independent negative control kept the new fixtures but made `FakeAuditColl.insert_one` throw. It reproduced exactly the reported 16 failures, with 40 passing tests in the six repaired suites. Failures by suite: webhook resolution 4, fee tiers 6, payouts 2, recovery disposition 1, store administration 2, store lifecycle 1. The control was applied only in its process through a review plugin; no source restoration was needed.

## Measured runs

1. Six repaired suites plus `test_provider_kyc_eligibility`, `test_input_recovery`, `test_admin_portal_dunning`: **169 passed, 1 skipped** in 6.12s. The skipped test is the explicit opt-in real-Mongo concurrency/discovery test.
2. `test_admin_audit_durability_p01e` plus the new P01-E2 AE-1 classification invariant: **39 passed, 9 skipped** in 5.52s. Nine tests explicitly require real Mongo and were skipped by the review harness; the original fake-store refusal cases pass, including fail-closed Assist, action intent failure, uncertain outcome and alerts-read refusal.
3. Independent refusal control on the six repaired suites: **16 failed, 40 passed** in 2.29s (expected control result, not a product regression).

## Isolation and limits

These are isolated in-process module tests, not a reproduction of the complete CI environment. The repository conftest contains a session-autouse assembled application lifespan. To honor the review's no full-lifespan/no database-write scope, the runs used `--noconftest` plus `review_plugin.py`: it reused the repository's environment defaults and classification hook, selected `not live`, blocked all socket connects, disabled schedulers and supplied an explicit real-Mongo skip fixture. The changed tests' own module fixtures and actual router implementations ran unchanged. No external service or database was contacted. This review does not establish real database acknowledgement semantics, app startup, real-Mongo concurrency, or a full CI pass.

The new P01-E2 AE-2 through AE-7 tests rely on the real assembled app and database; they were read but not run by this subreview. AE-2/AE-3 loop all 45 read templates but seed only selected targets: hard 200/503 assertions cover named paths while unseeded details can return ordinary refusals. Their test names should not be read as proof that all 45 routes successfully disclosed seeded content and independently failed closed. This is a coverage boundary, not a demonstrated runtime defect.

`fake_audit_store` resets global audit-health counters on setup using the existing helper. `monkeypatch` restores `audit.db` at teardown; the helper does not restore a previous health-counter snapshot. This behavior predates the repair. Dedicated durability tests use their own resetting store fixture, and all selected ordered suites passed together. No observed state-leak regression.

## Evidence

- `repaired_suites.log` / `.xml`: passing repaired-suite run
- `durability.log` / `.xml`: passing in-memory durability and AE-1 run, explicit Mongo skips
- `refusing_store.log` / `.xml`: expected negative-control failures
- `review_plugin.py`: isolation and classification harness
- `refusing_store_plugin.py`: in-memory negative control
