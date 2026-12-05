# Exact-head review pack: PR #487 at 37788f2

Verdict REWORK, three P2 findings: R-487-D02, R-487-D06, R-487-D07. D08 is resolved within known repository callers. Read REVIEW.md and CLAUDE_FOLLOWUP.md. SHA256SUMS covers every other member; the delivered Markdown is byte-identical to REVIEW.md.

The 47-pass focused application run and the 421-pass isolated regression selection overlap and must not be added as a unique total. The six root tests deliberately assert three passing controls and three observed defect schedules; their pass result is not approval. Seven additional wrapper tests examine a recorder, with no HTTP/database requests. D07 proposal review is source/design analysis, not an implemented runtime test.

Evidence paths retain the measured scratch root /private/tmp/equinesync-pr487-37788f2. Reproduce by archiving exact Git head 37788f201517209a20ee8a4184107a517bdd1192 into a disposable source folder and adjusting only scratch/source/output paths in copied harnesses. root/run_remaining.py and run_p01e2_isolated.py require the project's Python dependencies and an empty private loopback Mongo on port 27187. They clear inherited environment, suppress dotenv and application lifespan, use synthetic JWT secrets, and block other network connections. Run with the project's Python. Never point these destructive reset probes at a shared, staging or production database. This review's private Mongo was stopped; private_service_shutdown.json records the check.

The separate tests/run_regressions.py and review_plugin.py disable normal conftest loading, block all sockets, disable scheduler/lifespan work and skip database-required fixtures. All measured commands/scripts, logs, JUnit and result JSONs are included. No live provider service is required. This is not a full local CI, frontend or browser run.

verify_source.py and source_identity.json verify every tracked source blob; policy/verify_records.py and JSON verify decisions/archives and unchanged shared code. github_final.json, remote_final.txt and final_observation.json are point-in-time read-only state, not future guarantees. REVIEW.md governs the final verdict; subreview notes preserve evidence boundaries. The incomplete optional actions subreview is excluded and contributes no test or finding count.

REDACTIONS.json describes diagnostic-copy redactions of synthetic tokens/fixture representations. No production secrets or private live customer records are included. Builder source was not edited. This packet grants no merge, Founder acceptance, deployment or cross-thread messaging authority.
