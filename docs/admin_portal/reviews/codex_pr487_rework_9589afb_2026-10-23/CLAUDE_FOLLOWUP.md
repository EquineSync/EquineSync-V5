PR #487 at 9589afbc8c91e5f5ce094033a7551a32180bfb02: REWORK, auto-merge stays off.

The CI fixture repair is valid and all six published checks pass. Two P2 runtime defects remain: R-487-01, direct canonical actions need stable identity and uncertainty reconciliation (duplicate support notes; landed fee-tier write skipped as noop without ledger completion), and R-487-02, the actual seed reset deletes its durable audit intent. See REVIEW.md for exact paths, reproductions and required regression cases.

Carry N-487-01 route-count/coverage wording and N-487-02 nested rewrap counters with the repair. Preserve permission/step-up restrictions, privacy, decisions and historical evidence. Return the new exact head/base for Codex review before arming. No Founder acceptance or gate completion is implied.
