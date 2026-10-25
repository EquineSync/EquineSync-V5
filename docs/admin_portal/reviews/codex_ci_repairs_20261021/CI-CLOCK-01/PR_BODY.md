The recurring-revenue resync test used a fixed October 2026 coupon expiry while the producer read the current date, making the expected discount fail after that expiry. This test-only change calls the real producer with the fixture timestamp through a local wrapper. Fixed expiry values, explicit timestamp support and all original assertions remain unchanged.

Validation: four targeted tests pass in a network-blocked local runner that excludes the shared application lifespan. A separate source-body probe reproduces the old failure, passes the candidate at simulated 2035, and verifies before/at/after-expiry behavior. These bounded results are separate from required CI.

Scope: CI-CLOCK-01; one test file; base `65b550e8affae2f99d3e55cdf04797b611efa783`. PR #465 and its privileged-session fixtures are untouched. G3 owns integration and release; auto-merge remains off.

Independent technical review approved exact head `045fea2cf8798a12058a50b920b9630504f234ab` before push. Fresh [CI run 39610046712](https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39610046712) passed all four jobs: backend **5,437 passed, 0 failed, 0 skipped**. This is technical evidence, not merge or release authorization.
