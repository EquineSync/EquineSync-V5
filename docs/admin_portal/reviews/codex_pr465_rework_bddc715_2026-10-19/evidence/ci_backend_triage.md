# PR465 current-head backend CI triage

Read-only observation, 19 October 2026. No rerun, repository change, gate change or GitHub mutation.

Run `39285889865`, job `118171633453`, `Backend known-failure non-regression gate`, is **FAILURE** at exact head `bddc7152bed8bed366f8c913bcb69f187ee8b1b2`. Job ran 16:29:56–16:51:33 UTC. The pytest step reports **5437 passed, 18 failed, 0 errors, 0 skipped, 1327 live tests deselected**, 1006.45 seconds. The gate explicitly reports **18 NEW failures**, 0 known failures, against its configured baseline commit `eebcc2d7784938f2dca1d2254f4ee067743a540c`; exit code 1. This is a separate CI hold, not a green suite or accepted pre-existing failures.

## Source-supported clusters

1. **Unmigrated fabricated authentication users (11 cases).** Six tests in `test_admin_editor_recovery.py`, two in `test_notification_editor_recovery.py`, two in `test_private_attachments_custody.py`, one in `test_recovery_disposition.py`. The dependencies return bare platform-user dictionaries; e.g. `test_admin_editor_recovery.py:10-12,23` has no `_privileged_session`. Logs show the new `Privileged session required: sign in again` refusal; the resulting missing `review` key in one notification test is downstream of the refusal. Fix test authentication setup to represent the intended real-session conditions while preserving denial cases, rather than exempting production gates.
2. **Import-time proof becoming stale (6 cases, source-supported explanation).** `test_provider_kyc_eligibility.py::test_deadline_reminders_fire_once_per_offset_and_respect_the_flag`, `test_provider_practice_payee.py::test_refunds_reverse_from_the_stored_payee`, the two retention-route tests, the tenant-reset role-scoping test and the store-subscription remedy test. The changed files create module-global `proven_verdict()` dictionaries at import (`test_provider_kyc_eligibility.py:218-219`, `test_retention_job.py:41-44`, `test_role_scoping_audit_batch1.py:36-38`, `test_store_subscriptions_admin.py:38`); provider-practice imports the KYC dictionary. `privileged_session_support.py:31-34` stamps the current wall clock once, while production `step_up_fresh` later compares it against a ten-minute lifetime. CI's full run lasts over sixteen minutes, and the relevant request logs occur after minute ten; several assertions include the explicit `Step-up verification required` response. This is a deterministic fixture-age hazard, not evidence of an infrastructure outage. Refresh the fabricated verdict per test/request or use a deliberate controlled clock for these tests, while retaining explicit expired-proof tests. No runtime exemption or wider step-up lifetime is warranted. This triage did not rerun CI or conduct a separate clock-injection reproduction.
3. **Obsolete literal source assertion (1 case).** `test_build_next_13a_role_routing.py:120` requires the exact string `return await user_safe_with_context(db, user)`. The new auth/me implementation obtains that result, adds the safe privileged-session summary, then returns it. The existing helper and setup-context fields remain. Update this test to validate preserved payload behavior; the literal mismatch does not prove missing setup data.

The full 18 node IDs and messages are preserved in `ci_backend_failures.json` and the GitHub gate summary. Categories explain triage priorities; no separate ninth source vulnerability is inferred from the red gate. The builder must repair the applicable fixture/assertion issues and rerun the full required gate on the resulting reviewed head. Do not add these failures to the accepted baseline or claim focused tests substitute for the full gate.

## Retained primary evidence

- `ci_backend_run39285889865.json`: exact head and job identity/status.
- `ci_backend_job118171633453.log`: complete job log fetched with `gh run view ... --job ... --log`.
- `ci_backend_artifact_inventory.json`: artifact metadata; `backend-test-report` artifact id `12205122478`.
- `ci_backend_report.zip`: downloaded GitHub report artifact; ZIP CRC test clean; members listed in `ci_backend_failures.json`.
- `ci_backend_ci_known_failure_gate_summary.md`, `ci_backend_junit_backend.xml`, `ci_backend_pytest_exit_code.txt`: selected artifact members extracted without executing any content.
- `ci_backend_failures.json`: parsed failing cases, provenance and archive member inventory.

This review does not assert a fresh checkout test of the configured old baseline; the 'new' label is the current gate's comparison result. It does not attribute any failure to a local standalone Mongo or invent unmeasured environment equivalence.
