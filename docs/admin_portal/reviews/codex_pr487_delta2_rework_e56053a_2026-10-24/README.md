# Exact-head review pack — PR #487 e56053a

Verdict REWORK, four P2 findings. Read REVIEW.md and CLAUDE_FOLLOWUP.md. SHA256SUMS covers every other member; the delivered Markdown is byte-identical to REVIEW.md.

The focused 43-pass private-Mongo run and the separate 421-pass isolated selection overlap; they are not a unique aggregate test count. The six root reviewer tests intentionally assert five observed defects and one passing control. The three alias tests are also positive reproduction/control assertions: their passing status does not imply approval.

Reproduction artifacts retain measured scratch paths under /private/tmp/equinesync-pr487-e56053a. Archive the exact Git head into a disposable source folder and adjust only source/output paths in copied harnesses. root/run_remaining.py and run_p01e2_isolated.py require the project's Python dependencies and a private, empty loopback Mongo on port27187. They clear the runtime environment, suppress app lifespan, use synthetic secrets and block other sockets. Source test conftest fixtures are reused with the lifecycle override. Never point these destructive reset probes at a shared, staging or production database. This review's dedicated Mongo has been stopped.

The separate tests/run_regressions.py uses tests/review_plugin.py, disables normal conftest loading, blocks all sockets and skips database fixtures. Handler and alias scripts use synthetic stores with real handlers. No new frontend/Jest or browser probe was run; client consequences are bounded source traces. All scripts are included, plus measured logs/JUnit and JSON results. No provider or external service call is needed.

Subreview notes distinguish controls, remaining defects and pre-existing advisories. REVIEW.md governs the final verdict. Stored pack checks verify the previous supplied review archive; source_identity.json checks all tracked source blobs. github_final.json and remote_final.txt are point-in-time read-only observations, not future guarantees.

REDACTIONS.json records any removed synthetic JWTs or fixture representations from copied diagnostics. No secret-bearing production evidence is included. Reviewer source is unchanged. This pack does not approve or merge the PR, arm auto-merge, record Founder acceptance or authorize deployment.
