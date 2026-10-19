# Editor audit-recovery review at f906789

Head: `f90678981fa43d7e9f7bde7a743207aa8a21e813`. Base: `a97a1c0`. Source snapshot: `/tmp/equinesync-pr420-f906789/source`.

## R-420-D11 [P2] Keep an absent in-flight editor outcome unknown and re-readable

Primary location: `backend/core/admin_editor_commands.py:113–117`. Companion location: `backend/core/editor_commands.py:113–119`.

The domain proof establishes that a privileged editor action happened and identifies its audit action. It does not establish that the outcome audit write has finished. The adapter copies `audit.outcome_status`'s `False` for a presently absent row into a completed receipt. The generic recovery path makes the same conversion when a previously unknown verification becomes readable but the outcome still has not landed. Once either path stores `False`, subsequent GETs do not revisit that identity because only `None` is re-read.

There is a reachable schedule requiring **no failed write**:

1. Start an admin-user suspend through the real editor route. Its domain update and atomic proof finish; pause only the outcome audit insert before it stores the row.
2. GET that operation's pending receipt. The adapter finds the proof and current audit identity, sees no outcome row yet, and completes the receipt with `audit_outcome_recorded: false`.
3. Let the outcome insert succeed. The original command's final receipt write filters on `state: pending` (`editor_commands.py:183`), so it does not replace the now-completed receipt. Its readback accepts the completed row and returns the stale false value.
4. The original POST, later receipt GET and same-ID replay all return HTTP 200 with false, despite the successful outcome row existing under the same audit action ID. Subsequent GET/replay perform zero audit reads.

A second schedule starts with a temporarily unreadable audit store: the first proof recovery correctly stores `None`; a second GET while the outcome insert is still paused uses the added generic recovery block to replace `None` with `False`; the same permanent false result follows after the write succeeds.

Both schedules were reproduced against the real admin router with one small disposable local Mongo database for domain/proof/receipt storage, and an acknowledged in-process audit store whose insert was paused and then successfully completed. Each schedule produced exactly one suspended target, one atomic effect proof, one successful audit outcome with the same ID, and no replayed effect. No summary-write failure was injected. The UI's audit notice interprets this receipt as an unconfirmed outcome and a recorded audit gap (`frontend/src/hooks/useRegisteredEditor.js:79–94`), so the stale negative remains visible after persistence has succeeded.

### Source origin and packet scope

This is not merely inherited #406 behavior. `git diff a97a1c0 f906789` adds all of these semantics in P01-E:

- `admin_editor_commands.py:24–29`: stamping the current audit ID into the domain proof;
- `admin_editor_commands.py:106–117`: carrying audit fields in the acknowledgement and reading them during proof recovery;
- `editor_commands.py:64–70`: retaining the three audit fields;
- `editor_commands.py:109–119`: re-reading and persisting unknown audit verification.

The base adapter recovered the effect proof without claiming an audit verification. The problem belongs to this packet's added receipt-truth behavior (R-420-03 / R-420-D06, analogous to the money GET correction), rather than an unrelated base-code follow-up. `editor_vs_base.patch` preserves the comparison.

### Minimal required correction

Keep a proof-derived absent/unreadable audit result unknown (`None`) and eligible for a later read; only a found outcome row should settle read-back verification as true. Do the same in the generic completed-receipt recovery block. Preserve an authoritative false delivered by an action handle that actually observed its outcome write fail. Ensure an early recovery cannot permanently supersede the final truthful audit result, either through later read-back or a suitably guarded merge.

Retain AD-26's checks for the direct handle's confirmed failure, but revise its artificial proof-recovery assertion: a lost receipt recovered only from an effect proof and an absent outcome row cannot itself prove that the outcome write failed. Add the two paused-insert schedules above.

Update the unknown-verification notice as part of this correction: `frontend/src/hooks/useRegisteredEditor.js:93` currently says the audit store could not be read. After preserving `None` for a readable-but-not-yet-visible outcome, that explanation would be false for this schedule. Use pending/unverified wording that covers both causes, or carry the cause separately without claiming it was established by the receipt.

## #435 rebase preservation

No regression found in the manual-payment no-effect composition by source comparison. AST-normalized hashes of `ManualPaymentNotApplied`, `receipt_view` including rejected-receipt behavior, and the complete exact no-effect `try`/`except` block match base `a97a1c0` byte-for-byte at the AST level. P01-E's `AUDIT_RECEIPT_FIELDS` definition and projection remain present alongside it. Results and hashes are in `no_effect_rebase_comparison.json`. This is a source comparison, not a new execution of the manual-payment suite; the parent reviewer owns that regression run.

## Verification and boundaries

- Reviewer probe: `test_editor_inflight_outcome.py`.
- Result: **1 test passed, covering 2 defect schedules**, 5.61 seconds, zero skips. The assertions intentionally demonstrate the current defect; this is not a passing regression for a fix.
- Output: `editor_probe_pytest.txt`; per-schedule statuses/counts and cleanup: `editor_probe_results.jsonl` / `editor_probe_summary.json`.
- One disposable local Mongo database was dropped and independently checked against `list_database_names`: no leftover database remained.
- No source edits, provider calls, staging/production requests, mail or customer actions. Only synthetic local rows were changed. No money-operation or full-suite rerun was performed here.
- Unknown pytest-mark warnings arise from importing repository helpers from a reviewer file outside the repository test configuration; the local Mongo probe ran and did not skip.

```sh
cd /tmp/equinesync-pr420-f906789/source/backend
PYTHONPATH=/tmp/equinesync-pr420-f906789/source/backend:/tmp/equinesync-pr420-f906789/source/backend/tests /Users/rianray/EquineSync-V5/.venv/bin/python -m pytest -q -s /tmp/equinesync-pr420-f906789/evidence/editor/test_editor_inflight_outcome.py
```
