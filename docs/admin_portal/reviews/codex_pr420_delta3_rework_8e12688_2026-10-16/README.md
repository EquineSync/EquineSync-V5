# PR #420 review pack — exact head 8e12688

Verdict: **REWORK**, three P2 blockers. Start with `REVIEW.md`; `CLAUDE_FOLLOWUP.md` is ready to paste to the builder. `SHA256SUMS` covers every other member.

Evidence contains the 419-test focused backend run, independent ownership and preservation tests, money corrections/currency reproduction, repeated-audit and concurrent-GET reproductions, branding suite and extra fixtures, source/pack/rebase identity, parsed backlog changes and a timestamped read-only GitHub snapshot. Raw logs are retained, including the corrected reviewer harness expectation failure. Reproductions asserting defective behavior are diagnostic evidence, not shipping acceptance tests.

Tests ran in `/tmp/equinesync-pr420-8e12688/source` archived from the exact Git commit. Python: `/Users/rianray/EquineSync-V5/.venv/bin/python`; MongoDB 8.3.4 on localhost. The runner in `evidence/run_backend_checks.py` records sanitized environment settings and exact subprocess commands. The main regression module list and command are preserved in `module_list.json` and `backend_focused_metadata.json`.

To repeat the independent ownership/preservation probes, restore that exact source in an isolated directory, copy this evidence into the matching evidence path, and run:

```bash
/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr420-8e12688/evidence/run_backend_checks.py owner_recheck /tmp/equinesync-pr420-8e12688/evidence/test_owner_fencing_review.py -s
/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr420-8e12688/evidence/run_backend_checks.py preservation_recheck /tmp/equinesync-pr420-8e12688/evidence/test_preservation_review.py -s
```

Other probe files document their imports and local-only setup. Adjust hardcoded snapshot/evidence paths when reproducing elsewhere. The branding probe compares the base/head scripts against synthetic source fixtures; these intentional invalid-brand fixtures are not product copy. Do not run any probe against a staging or production database or load real provider credentials. Review work made no provider/GitHub/staging changes and did not edit the builder checkout.
