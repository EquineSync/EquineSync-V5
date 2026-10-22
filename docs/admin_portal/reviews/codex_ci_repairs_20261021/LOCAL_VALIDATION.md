# Admin CI test repairs — local validation

Two separate leases, separate branches and single-file commits start from `65b550e8affae2f99d3e55cdf04797b611efa783`. The named implementer is Codex in the existing Admin chat. G3 retains integration and release authority.

| Lease | Commit | Bounded local result |
|---|---|---|
| CI-CLOCK-01 | `045fea2cf8798a12058a50b920b9630504f234ab` | Four selected pytest tests pass; original assertion failure reproduced after coupon expiry; candidate succeeds at simulated 2035. Real producer and explicit wrapper timestamps preserve before/at/after-expiry behavior. |
| CI-ADMIN-AUDIT-01 | `37505118a9ff5f75ae371958cf7556226c41ba5d` | All 32 module cases pass: 26 original cases plus six added parameterized cases. Original six audit-helper consumers retained. Router counts/order, synthetic job, refund, forwarding, teardown and audit-fault rejection verified. |

## Isolation and limits

The runner deliberately passes `--noconftest`, because the shared session-autouse fixture otherwise starts the production application lifespan. It supplies synthetic test environment values, blocks network connections and child processes, and imports the actual target test modules. Both runs recorded zero network/process attempts. No local real database, provider, staging or production operation ran. The first runner attempt required an unavailable, unnecessary pytest-asyncio plugin; that option was removed before the recorded passing runs. One new refund assertion initially omitted the checkout audit and was corrected before the immutable audit commit; every pre-existing assertion remained unchanged.

The clock probe separately executes selected source bodies with memory collaborators. It substitutes only a locally imported clock in isolated function namespaces, never host/global time. It is not a full application or CI run. The source snapshots were taken from the exact base and candidate.

Subsequent fresh CI completed after independent reviews and normal publication: #477 passed all four jobs; #478 passed its 32 audit tests but its backend gate failed solely on the unchanged clock test repaired in #477. See `CI_FINAL_STATUS.json`; the combined candidate still needs fresh review and required CI under G3. Passing local tests do not establish full CI, PR #465 approval, P01-D acceptance, or release authorization. The actual CI third audit row remains unidentified; the inherited global-capture interference mechanism is independently reproducible.

## Later integration into PR #465

Preserve all P01-D `proven_verdict` imports and privileged-session fixture fields. For the clock file, replace PR #465's real-time expiry workaround with the approved fixed-expiry test-local clock wrapper; do not duplicate the wrapper or retain an unused future-expiry helper. The audit overlap is confined to its P01-D import and platform actor fixture. Neither existing PR #465 file was edited under these leases.
