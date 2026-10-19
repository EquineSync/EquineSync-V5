# PR #420 review pack — e0fa08c

Verdict: REWORK. One P2 correction, R-420-D08, remains. See REVIEW.md for the evidence, exact scope, limits and live-base change. CLAUDE_FOLLOWUP.md is ready to paste to the builder.

This pack contains review records, independent reproduction programs/results, focused regression output, source identity, the authored delta, integrity checks and a GitHub-state snapshot. No application source patch is proposed.

Verify every file against SHA256SUMS. The manifest itself is the only member without a checksum entry. Temporary Python/pytest cache folders are excluded from this new pack; previously delivered archives remain unchanged.

Reproduction programs refer to the isolated review source at `/tmp/equinesync-pr420-e0fa08c/source`. To reproduce elsewhere, use an archive of exact head `e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a`, adapt those local paths, and retain isolated loopback Mongo and synthetic provider configuration. The runner and metadata record the commands used. Do not point these probes at staging or production.

Dates use America/Chicago for the review label; evidence timestamps are UTC and may fall on 17 October.
