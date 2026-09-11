# Readiness evaluation rubric and guide

Status: `IN_FORCE` — founder decision FD-2026-09-09-29 (10 Sep 2026). This rubric supersedes RF4 feature completion certification (`backend/core/rf4_feature_completion_certification.py`), which is now its predecessor and remains only as the source of the feature-module classifications. The rubric is at least as strict as RF4: every readiness claim must be backed by a test, an evaluation, or another proof in the repository, and every item that is not launch-ready must carry a straightforward outline of what reaches launch-ready.

The rules and the line items are code: `backend/core/readiness_rubric.py`. The report is generated from them: `docs/READINESS_EVALUATION_REPORT.md`, written by `backend/scripts/build_readiness_evaluation.py`. The tests in `backend/tests/test_readiness_rubric.py` fail on any rule violation and on a stale report, so the report in the repository is always the evaluation of the tree it sits in.

## 1. Statuses

| Status | Meaning | Required |
| --- | --- | --- |
| `launch_ready` | Built, proven, nothing left to do for launch. | At least one test proof that exists in the tree and is not in the CI known-failure baseline; every other reference resolves; no outline. |
| `gated` | Built and proven; activation waits on a founder gate or an external proof (a live key, a store build, a legal review, a storage proof). | The proofs for what is built, plus an outline naming the gate and the steps to clear it. |
| `not_ready` | Launch scope with engineering work left. | An outline of the work, in order. Proofs are optional and must resolve. |
| `deferred` | Outside launch scope by founder decision. | An outline of what it would take, so the decision can be revisited with the cost known. |

Overall launch readiness is `yes` only when the rubric is valid and no item is `not_ready` or `gated`. Deferred items do not block launch; they are the founder's recorded scope decisions.

## 2. Proof kinds

| Kind | Form | Rule |
| --- | --- | --- |
| `test` | `backend/tests/<file>.py::<test_function>` | The file and the function must exist. A node in `backend/tests/ci_known_failure_baseline.json` cannot prove a launch-ready claim; it may be cited on a gap with the "known failing" mark. |
| `doc` | repository path | Must exist. |
| `module` | repository path | Must exist. |
| `decision` | an `FD-…` id | Must appear in `docs/FOUNDER_DECISIONS_2026-09-09.md`. A decision alone never proves readiness; it records why an item has the status it has. |

A test cited as proof must actually pin the claim. Reviewers read the cited test when they read the row; a test that merely touches the area is not proof, and a claim broader than its tests is a finding to raise in review.

## 3. Coverage rules

- Every launch area in `AREAS` has at least one line item.
- Every RF proof module (`rf1` through `rf19`) is referenced by at least one item, so nothing the RF series evaluates falls outside this rubric.
- Line item keys are unique.

## 4. How to change the rubric

1. Add or edit a `LineItem` in `backend/core/readiness_rubric.py`. Cite the tests that pin the claim; for a gap, write the outline as the ordered steps a colleague could follow.
2. Regenerate the report: `python backend/scripts/build_readiness_evaluation.py`.
3. Run `python -m pytest backend/tests/test_readiness_rubric.py`. Any finding names the item and the rule it breaks.
4. Commit the module and the report together.

A status may move to `launch_ready` only in the change that adds the passing tests, never ahead of them. When a PR that carries an item's tests merges, the follow-up is to re-evaluate that item and drop its outline.

## 5. Relationship to RF4 and the RF series

RF4 certified feature labels and inventory (`live`, `pilot beta`, `readiness`, `scaffold`, `hidden`, `deprecated`) and its tests still run; the rubric inherits those classifications and cites RF4's test as proof of the inventory. The RF proof modules keep producing their own reports; the rubric references each and states, per launch area, whether the area is launch-ready and what remains. Where an RF row and a rubric row disagree, the rubric row is the readiness truth and the RF row is updated to match.

## 6. What the rubric does not do

- It does not approve launch. The founder's go decision (FD-2026-09-09-01, re-shaped by FD-2026-09-11-01 into a closed production pilot and a hard launch) stands on the rehearsal, the pilot evidence and close-of-pilot review, and the founder's own review of this report.
- It does not run tests. CI runs them; the rubric checks that the cited tests exist and are not known failures, and the report says which are cited.
- It does not replace the founder-decisions log. It cites it.
