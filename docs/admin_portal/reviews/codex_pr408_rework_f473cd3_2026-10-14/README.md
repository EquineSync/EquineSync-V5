**PR #408 Codex review pack — f473cd3 — 14 October 2026**

Start with REVIEW.md. CLAUDE_FOLLOWUP.md is the concise instruction to return to the builder. Verdict: REWORK. Nothing in this pack authorizes merge or staging execution of this version.

The review is tied to the exact head in review_evidence.json. source_hashes.json identifies the two added files and unchanged capture helper. The GitHub snapshot and validation scope are included. focused.xml and focused_metadata.json record the independent 77-test run. The latter omits only machine routing fields from the original metadata.

Three standalone local programs reproduce the additional probes against the pinned checkout. They use synthetic fakes, not the deployed service:

```bash
/Users/rianray/EquineSync-V5/.venv/bin/python -B signal_probes.py
/Users/rianray/EquineSync-V5/.venv/bin/python -B session_counterexamples.py
/Users/rianray/EquineSync-V5/.venv/bin/python -B reproduce_reliability_probes.py
```

Run from an extracted disposable directory if reproducing; they write local result JSON beside themselves. signal_probes.py sends actual Unix signals only to its own fake-service child processes. The programs point to the reviewed worktree; preserve/pin its reviewed source when reproducing historical results. The reliability program refuses a different head. Do not execute the staging verifier itself as part of reproduction.

The JSON results preserve injected conditions and expected failures. Synthetic token strings in the error reproduction are deliberately fake test sentinels. They are not credentials or evidence of a real leak. Other row identities are represented by descriptive labels.

SHA256SUMS covers every other file in this pack. Verify with `shasum -a 256 -c SHA256SUMS`. The four builder-reported mutation counts were not independently rerun. No application source, GitHub settings or live state was modified in this review.
