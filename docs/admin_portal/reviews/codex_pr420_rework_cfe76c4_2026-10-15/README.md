# PR #420 review pack

Verdict: REWORK at cfe76c441df75365e88e5f2e2cc3fda907ff000c.

Read REVIEW.md, then CLAUDE_FOLLOWUP.md. SHA256SUMS covers every other file in this pack. The Markdown supplied beside the zip is byte-identical to REVIEW.md. Logs retain their original bytes and may contain whitespace from test reporters. Timestamps are UTC; the review date uses America/Chicago.

The source archive is not included. The reviewer extracted the exact git object into /tmp/equinesync-pr420-cfe76c4/source and never checked out or changed the builder's worktree. The evidence includes the authored base-to-head patch and exact identities. Paths in probes and run_backend_checks.py refer to that archive; adapt those scratch paths for a different machine, without modifying application source.

Reproduction prerequisites: the project Python test dependencies, local disposable MongoDB, and frontend dependencies for Jest. Never point these probes at staging or production. The billing provider is a fake. The editor integration uses real local Mongo domain persistence with a synthetic audit store that fails only outcome writes.

Commands used (PY denotes the project's Python interpreter):

```sh
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
PYTHONPATH=/tmp/equinesync-pr420-cfe76c4/source/backend:/tmp/equinesync-pr420-cfe76c4/source/backend/tests "$PY" -m pytest -q -s evidence/actions/test_action_faults.py evidence/primitives/test_alert_classification.py
"$PY" evidence/ui/repro_admin_classification.py
"$PY" evidence/ui/repro_editor_audit_loss.py
```

The standalone probe scripts set their local source path and loopback Mongo binding. The focused-suite metadata records the exact module list and invocation; run_backend_checks.py provides its sanitized environment, disabled background loops and isolated database cleanup. Copying the supplied reviewer JSX test into an isolated frontend archive beside AdminLayout is sufficient to run it with the existing AdminLayout.auditDegraded.test.jsx using `CI=true npm test -- --watchAll=false --runInBand --runTestsByPath ...`; see evidence/ui/jest.log. Do not modify the builder checkout just to run review probes.

The four fault tests and three additional Jest cases deliberately assert problematic current behavior. Their passing result demonstrates reproducibility, not correctness. The editor JSON and route inventory are separate observations, not additional pytest counts. The full backend/whole frontend suite, production services and live provider behavior were not independently exercised by this review.
