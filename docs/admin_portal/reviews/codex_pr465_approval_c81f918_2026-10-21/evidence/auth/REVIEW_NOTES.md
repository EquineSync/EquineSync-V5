# R-465-M02 exact-head independent validation

Result: resolved in the reviewed delta at c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79. No blocking issue found in this narrow code path.

## Measured probes

The standalone probe executes the actual step-up endpoint body, actual recovery claim/restore helpers, actual privileged-session recording and reconciliation, and actual session evaluation and sensitive-action gates. Controlled in-memory collections model storage outcomes. All nine cases pass, with no attempted socket or child-process operations:

1. Landed write with lost acknowledgement: 200; code spent; session B cannot reuse it (401).
2. Generic transport exception before any visible write: 503 unknown; code spent; B refused (401).
3. Read-back failure: 503 unknown, failure audit metadata; code spent; B refused.
4. Pending write lands after the negative read-back: 503 unknown first; later A gets a valid step-up; B still cannot spend that code.
5. Landed write superseded by a later timestamp: 503 unknown; A remains stepped up; B refused.
6. No row visible after transport exception: 503 unknown; code spent; B refused.
7. Acknowledged update matches no open row: 403; code restored; A lacks a grant; B may consume it for its one grant.
8. Gate refuses before record_step_up's write: 403; zero step-up update attempts; code restored; only B may grant.
9. Acknowledged no-match with changed factor generation: 403 with unrestored-code warning; old code not restored; changed enrolment also denies old B's privileged session (403).

The valid restored-code cases grant only one session. Unknown cases never restore and allow at most the original uncertain grant. Audit assertions test kwargs passed to the writer, not durable audit storage.

## Counterfactual

The same repaired-safety assertions selected for delayed completion and superseded stamp were run against unchanged parent 3a6fdd8 source. Both fail because the parent restored the code. This is a separate counterfactual: 2 expected failures, 7 deselected, no network/process attempts. Neither source checkout was edited.

## Exception provenance

At this exact head, record_step_up (core/privileged_session.py:464-475) can directly generate HTTPException only via enforce before update, or _refuse after the acknowledged update reports zero matched rows. _refuse always raises HTTPException; its denial-record wrapper catches its own exceptions. The awaited data operation is the ordinary Mongo collection update; transport exceptions are PyMongo exceptions, modelled here by AutoReconnect, and therefore take the unknown branch. There is no handler-generated HTTPException after a successfully matched update. In this actual call graph, the HTTPException distinction in auth.py:984 is a valid distinction for confirmed refusal. A future storage facade must preserve that exception contract; this review does not claim all hypothetical HTTPExceptions prove no write.

## Commands

```sh
/Users/rianray/EquineSync-V5/.venv/bin/python /private/tmp/equinesync-pr465-c81f918/evidence/auth/run_isolated_pytest.py /private/tmp/equinesync-pr465-c81f918/source /private/tmp/equinesync-pr465-c81f918/evidence/auth/test_auth_delta_probe.py -s
PROBE_RESULT_PATH=/private/tmp/equinesync-pr465-c81f918/evidence/auth/parent_counterfactual_results.json /Users/rianray/EquineSync-V5/.venv/bin/python /private/tmp/equinesync-pr465-c81f918/evidence/auth/run_isolated_pytest.py /private/tmp/equinesync-pr465-3a6fdd8/source /private/tmp/equinesync-pr465-c81f918/evidence/auth/test_auth_delta_probe.py -k 'late or superseded'
```

## Limits and harness history

No real MongoDB wire timing, HTTP middleware/dependency chain, staging, provider, production, or durable audit-store exercise. This is a controlled fault model exercising actual production functions. Current source was not modified. The first development run had 8 passing cases and one bad harness expectation: it expected code-mismatch 401 after replacing the factor, but actual session evaluation correctly refused the old enrolment with 403. The expectation was narrowed to that observed security behavior and the final nine-case run passes. The development log is retained separately from final evidence.
