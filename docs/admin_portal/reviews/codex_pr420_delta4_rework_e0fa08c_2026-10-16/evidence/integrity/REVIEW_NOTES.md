# PR #420 e0fa08c: integrity, records and brand-guard review

Exact head: `e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a`; review base `799ad7ee747024ecc43840abfb7991921e7324f1`. No repository/source edits or external service actions. Evidence scripts and synthetic fixtures are confined to this evidence directory.

## R-420-D10 resolved

At `scripts/check_brand_spelling.py:81`, the exception now requires the entire value to match a multi-segment colon-namespaced machine key. The previous four reproduced Python/React display-copy cases are all flagged; the added `equinesync:report` single-segment display literal is flagged too. Legitimate dynamic `equinesync:{action}:{operation_id}` and static `equinesync:horseops:draft:v2` keys remain allowed.

Independent reproduction compared the old 8e12688 guard and this head over six source fixtures: old guard reports zero findings; new guard reports exactly five findings, all display-copy fixtures. The sixth file contains the two legitimate keys. See `probe_brand_resolution.py` and `brand_resolution_repro.json`.

The unchanged 14-test function count is truthful: one existing test expanded. Independent unit run: 14/14 pass; active-source scan: 734 files, zero violations. Raw output in `brand_suite.txt` and `brand_scan.txt`.

## Rebase and scope confirmed

`git diff --binary 5612d7e 839c318` is byte-identical to `git diff --binary 799ad7e e0fa08c`, SHA-256 `c260792266b414211ebdf9fb2df61dca2003cc6b5be0655c4465ac97d21b3ee0`, stable patch-id `2658dff7780cde6edf225663e9d80799770125ed`.

The previous-head rebase is likewise exact: `5612d7e..8e12688` equals `799ad7e..3bdaec1`. All four branch frontend files remain byte-identical to b7d1026. `backend/core/audit_policy.py` also remains byte-identical to b7d1026, preserving earlier route-classification corrections and stated unresolved boundaries. See `rebase_and_scope.json`.

The CSV delta `3bdaec1..e0fa08c` preserves 52 data rows and all headers; only ADM-005 changes, in the three expected fields (`status`, `technical_review_status`, `verification_status`). Both snapshots use LF rather than CRLF. See `backlog_cell_diff.json`.

## N-D4-01: nonblocking pack-membership wording correction

The stored prior review pack is intact: exactly 58 files, including SHA256SUMS; all 57 checksum entries verify. It is byte-identical in membership and content to the resident original `/tmp/equinesync-pr420-8e12688/review_pack`, including its manifest, and REVIEW.md equals the resident delivered markdown. The prior delivery verification records 58 ZIP members and 57 checksums, matching this comparison. No output ZIP cloud rehydration was attempted.

The handoff's assertion that `evidence/actions/.pytest_cache/README.md` is the "58th" file "outside the sums" is false. That file is explicitly covered by line 4 of SHA256SUMS. The 58th member outside the 57 checksum entries is SHA256SUMS itself. There is no integrity defect; correct the explanatory wording on the next substantive records touch without altering the stored pack. See `pack_integrity.json`.

## Full-suite failure: source-supported mechanism, measured attribution remains builder-reported

The claimed retention interference is plausible directly from unchanged code: test_barn_platform_fee.py:80-87 globally replaces core.audit.record and captures all events, then :482 and :499 assert exact event lists/counts. tests/conftest.py:409-435 holds an autouse session app client open. core/lifespan.py:764-788 enables a background retention loop by default, sleeps 300 seconds, then runs it; core/retention.py:488-494 records `retention.dry_run_completed` through that same audit function. The test file, conftest, and retention implementation have no branch diff against 799ad7e.

This worker did not reproduce the whole 12-minute suite or inspect its original captured failure log. Keep the exact 3475/1/309 result and observed extra event attributed to the builder; do not promote source consistency into independent reproduction. See `retention_failure_scope.json`.

## Fresh base required

Root reported concurrent #435 main `fd0b28a3dfa65c2eaadff014c5c7853c70769c04`. Local git comparison confirms three files overlap this branch: `backend/core/editor_commands.py`, `backend/tests/test_refund_void_credit_authority.py`, and `frontend/src/hooks/useRegisteredEditor.js`. This review remains pinned to e0fa08c / 799ad7e; an eventual rebased head needs review and approval independently of this content assessment.
