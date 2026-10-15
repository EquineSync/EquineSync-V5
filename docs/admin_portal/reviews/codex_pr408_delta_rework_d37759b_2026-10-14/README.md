**PR #408 delta review pack — d37759b — 14 October 2026**

Start with REVIEW.md; CLAUDE_FOLLOWUP.md is the concise builder handoff. Verdict: REWORK for two remaining cases. R-V01/R-V04 are resolved. Source identities, GitHub state and verification boundaries are in review_evidence.json. The original capture script remains unchanged.

focused.xml and focused_metadata.json record the independent 101-test run. Three standalone programs reproduce the additional local checks against the reviewed checkout:

```bash
/Users/rianray/EquineSync-V5/.venv/bin/python -B session_probes.py
/Users/rianray/EquineSync-V5/.venv/bin/python -B signal_probes.py
/Users/rianray/EquineSync-V5/.venv/bin/python -B reproduce_redaction_probes.py
```

Run from a disposable extracted directory if reproducing, with the worktree pinned to the reviewed source. Programs write local JSON beside themselves. They use fake database/HTTP services; the signal program sends actual Unix signals only to its own child processes. Its production 20-second deferral case takes roughly 20 seconds, and its late-insert case uses a local thread to simulate an independent server completing after cancellation. Do not run the staging verifier itself for reproduction.

The session evidence's token hashes and the error probe's secret-looking strings are synthetic. They are not live credentials. Fifteen signal scenarios include the reproduced late-insert defect and the nonblocking recovery exit discrepancy; do not characterize all as desired-behavior passes.

review_pack_integrity.json checks the prior stored review against its original ZIP and confirms older records remain unchanged. SHA256SUMS covers every other file in this pack; verify with `shasum -a 256 -c SHA256SUMS`.

No application source, role, deployment, vault, staging data or GitHub setting was modified. This review does not reopen accepted P01-A/ADM-002 or close APG-01. No staging run is authorized by this REWORK verdict.
