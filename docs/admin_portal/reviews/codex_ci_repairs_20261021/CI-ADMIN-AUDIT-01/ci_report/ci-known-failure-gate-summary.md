## Backend known-failure non-regression gate

**Non-regression gate:** FAIL

Baseline commit: `eebcc2d7784938f2dca1d2254f4ee067743a540c`
Raw pytest exit code: `1`

| Result | Count |
| --- | ---: |
| Total collected | 6770 |
| Selected non-live | 5443 |
| Deselected live | 1327 |
| Passed | 5442 |
| Failed | 1 |
| Errored | 0 |
| Skipped | 0 |

### KNOWN FAILURES REMAINING

Count: 0

_None._

### KNOWN ERRORS REMAINING

Count: 0

_None._

### NEW FAILURES

Count: 1

- `backend/tests/test_recurring_revenue_p01f.py::test_pr_rs_resync_resolves_the_pinned_shape_with_the_declared_expansions`

### NEW ERRORS

Count: 0

_None._

### RESOLVED SINCE BASELINE

Count: 0

_None._

### Gate Failure Reasons

- new failing node IDs appeared: 1

Known failures are retained as a reviewed baseline only. This gate does not release, accept, skip, xfail, or weaken the underlying behavior.
