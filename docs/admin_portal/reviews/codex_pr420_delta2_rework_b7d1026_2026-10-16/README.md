# PR #420 Codex review pack — b7d1026

Start with `REVIEW.md`; `CLAUDE_FOLLOWUP.md` is ready to paste to the builder. `SHA256SUMS` covers every other file. Review verdict: **REWORK**, exact head only.

Evidence includes the focused backend log/XML and sanitized environment metadata, real-Mongo ownership probes, six money-path probes, primitive/classification probes, actual frontend consumer test and Jest log, unknown-audit recovery and reconciliation-audit probes, exact rebase/pack integrity checks, and a timestamped GitHub read. Historical failed harness output is retained beside the corrected run, not counted as a product regression.

All money-provider behavior was synthetic. Mongo work used localhost and disposable test databases. No staging/provider mutation, production action or GitHub write occurred. The full builder checkout is not included; copy the exact Git commit to a disposable directory to reproduce. Raw logs are preserved and can contain trailing whitespace.

## Reproduction

The original isolated source directory was `/tmp/equinesync-pr420-b7d1026/source`; its exact head is in `evidence/source_identity.json`. The installed Python runtime was `/Users/rianray/EquineSync-V5/.venv/bin/python`. MongoDB was 8.3.4 on loopback port 27017. `evidence/run_backend_checks.py` records the sanitized environment and executable pytest invocation; its paths can be adjusted to a new isolated copy.

After restoring the exact source and copying this pack's evidence into `/tmp/equinesync-pr420-b7d1026/evidence`, the runner can execute the two ownership probes or the money probes:

```bash
/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr420-b7d1026/evidence/run_backend_checks.py lease_recheck /tmp/equinesync-pr420-b7d1026/evidence/test_lease_review.py -s
/Users/rianray/EquineSync-V5/.venv/bin/python /tmp/equinesync-pr420-b7d1026/evidence/run_backend_checks.py money_recheck /tmp/equinesync-pr420-b7d1026/evidence/actions/test_followup_actions.py -s
```

The 21-module regression command is preserved in `backend_focused_metadata.json`. The independent actual-consumer JSX belongs at `frontend/src/pages/admin/AdminAuditConsumer.review.test.jsx` in the isolated copy; `evidence/ui/jest.log` records the three-suite CI command. Reuse installed project dependencies without changing the builder checkout. The standalone audit probes document their imports and loopback-only Mongo setup; review and adjust their paths before running in another environment.

These are diagnostic assets. Tests asserting a defect are expected to pass on the reviewed broken behavior; they are not shipping acceptance tests. Corrected regressions should assert the intended behavior.
