# PR #487 review pack

Exact head: 9589afbc8c91e5f5ce094033a7551a32180bfb02. Verdict REWORK.

Read REVIEW.md, then CLAUDE_FOLLOWUP.md. SHA256SUMS authenticates all other files. Evidence contains Git identity/CI, full and repair diffs, source checksums, independent reports, regression logs, negative-control output and synthetic probes. Intentional negative-control failures are evidence, not an unexplained baseline failure.

The scripts retain their measured local paths. To reproduce elsewhere, extract the exact commit to an isolated source directory and adjust only the source/evidence paths. Use synthetic configuration and no live .env. The P01-E2 launcher expects its dedicated local Mongo at 127.0.0.1:27187 and disables application lifespan/external sockets. Do not run these against staging or production. No source or GitHub mutation is included.
