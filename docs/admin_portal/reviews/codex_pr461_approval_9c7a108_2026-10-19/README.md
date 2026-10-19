# PR #461 delta-2 review pack

Exact head: `9c7a108ccfdf061668b7fa902d51ffb5c876c36c`.
Base: `9d6f2972effd4c02c215e8f4c012ec774c60c539`.
Previous review: `77e2f1f6617649103a7c231998589a30bce0665f`.

Read REVIEW.md for the verdict and limits; CLAUDE_FOLLOWUP.md is the builder handoff. SHA256SUMS covers every other pack file. The separately delivered Markdown is byte-identical to REVIEW.md. The ZIP has the same members as this directory.

Evidence includes the authored delta, exact-head/file integrity receipts, previous-pack verification, backend/Jest logs and machine-readable results, offline probe sources/results, primary rerun receipts, current GitHub state, and the primary source references used to bound the discount claim.

The local source extraction is `/tmp/equinesync-pr461-9c7a108/source`; Python is `/Users/rianray/EquineSync-V5/.venv/bin/python`. Probes pin that source path deliberately. To reproduce elsewhere, extract the exact Git head and adjust only those source/dependency paths in a working copy of the scripts. Preserve the archived originals. `d2_id_probe.py` imports `d2_id_original_probe.py` from the same directory. The surface renderer takes its fixture JSON path as its argument. Commands and observed results are in `evidence/check_commands.json`.

Probe results are synthetic. The ID probe substitutes a local Stripe HTTP transport and uses in-memory collections. Other probes are pure in-process calculations/rendering. The focused pytest run includes the repository's isolated local-Mongo tests, creates and removes only its test fixtures, and is not a staging run. Do not use these scripts as a live resync or production validation procedure.

The retained logs include deprecation warnings and paths/test names from the measured runs. Their bytes are preserved. No shared source checkout was edited, no provider request was sent by the probes, and no GitHub mutation was made.
