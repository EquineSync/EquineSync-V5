The barn-fee tests patched the process-wide audit writer, allowing unrelated audit events into router-specific expectations. This test-only repair captures every record call through a forwarding proxy local to the admin billing router. Other audit APIs remain real, with their writes confined to an in-memory test store.

Validation: all 32 tests in the module pass in a network-blocked local runner excluding the shared application lifespan. The six original consumers and every original assertion remain unchanged. New cases cover 1/1/2/3 router counts, a synthetic job through the real audit writer, refund audit isolation, teardown restoration, API forwarding and rejection of missing/duplicate/unexpected router records.

The inherited interference mechanism is reproduced; the origin of the actual CI third row remains unidentified. Fresh required CI remains separate evidence.

Scope: CI-ADMIN-AUDIT-01; one test file; base `65b550e8affae2f99d3e55cdf04797b611efa783`. PR #465 and its privileged-session fixtures are untouched. G3 owns integration and release; auto-merge remains off.

A separate independent reviewer approved exact head `37505118a9ff5f75ae371958cf7556226c41ba5d` before push. Fresh [CI run 39610154120](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39610154120) has **all 32 audit-module tests passing**. Overall backend: **5,442 passed, 1 failed, 0 skipped**. Its only failure is the unchanged recurring-revenue resync clock test, fixed separately by #477; the remaining three CI jobs pass. The backend gate remains failed with no waiver. G3 must compose the repairs, review the resulting head and obtain fresh required CI.
