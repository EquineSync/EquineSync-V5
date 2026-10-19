# PR420 delta review pack

Verdict REWORK, exact head1a48bc365730c73cf12b0f6604d24782b7e07f72. Read REVIEW.md then CLAUDE_FOLLOWUP.md. SHA256SUMS covers every other file; the separately supplied Markdown equals REVIEW.md byte-for-byte. Logs retain their original bytes.

Source was extracted from git into /tmp/equinesync-pr420-1a48bc3/source. No application checkout was changed. The source archive is not included; authored_delta.patch and source_identity.json identify the review. Scripts refer to that scratch path; adapt only those paths for another machine.

Use local disposable Mongo and the project's Python dependencies. The runner sets a synthetic, nonfunctional Stripe placeholder consistent with project tests; provider calls in probes are fakes. Never point these scripts at staging or production. The real-Mongo scripts create named synthetic databases and drop them in finally.

To repeat the backend checks, use run_backend_checks.py with a label and the module list in the corresponding metadata JSON. For example, with the source archive at the recorded path:

```sh
PY=/Users/rianray/EquineSync-V5/.venv/bin/python
"$PY" evidence/run_backend_checks.py reviewer_probes "$PWD/evidence/test_operation_claim_review.py" "$PWD/evidence/actions/test_delta_actions.py" "$PWD/evidence/primitives/test_delta_primitives.py" -s
```

The test environment and exact commands are recorded in the metadata. The first focused run's empty-key failure is retained; the project-placeholder run supersedes that harness result. The 14 reviewer probes include ten assertions of current defects and four checks of corrected behavior; their passing result is not product acceptance.

For frontend reproduction, use an isolated frontend copy with its existing dependencies. Copy evidence/ui/useRegisteredEditor.audit.review.test.jsx to src/hooks/useRegisteredEditor.audit.test.jsx in that copy, then run the two paths in evidence/ui/jest.log with CI=true and --runInBand. The last hook case is the added regression; it is expected to fail at this reviewed head. The nine earlier authored cases pass. The two Python editor probes use local Mongo and the real router with injected faults; they perform no provider request.

The stored priorpack integrity evidence compares original archive members (27, including its checksum file). A raw scratch-tree file count may also include generated Python cache files from executing stored test modules; those are not extra tracked archive members. No cache files or whole frontend copy are included in this pack.
