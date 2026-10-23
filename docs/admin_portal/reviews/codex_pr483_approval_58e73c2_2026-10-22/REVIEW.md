# PR #483 — Codex delta approval at `58e73c2`

**APPROVED for the correction content at the exact head below. All four blocking findings are resolved. Merge readiness remains pending the main integration and final-head checks.**

22 October 2026 (America/Chicago). Technical records review only; no runtime enforcement, Founder decision, packet acceptance, ADM-005/ADM-006 completion or APG-01 closure is established.

| Identity | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/483 |
| Reviewed head | `58e73c2f447bdbd9ed3e58269ffcec0c2d74b72e` |
| Reviewed tree | `07f29e215e6e0fe765d81be5ec375f57b4b02489` |
| Compared parent | `20694cc666d688a18b74f831e23b05bcd94884c3` |
| Branch base | `a281c35b71ba2ad94a43d4071a6b96aeb3bd40d3` |
| Current main at final snapshot | `d741fb2f426d7dd157d74bf8c5ce8d7c2b359a02` |
| Published state | Exact reviewed head; BEHIND, REVIEW_REQUIRED, auto-merge off |

## Finding dispositions

| Finding | Disposition and evidence |
|---|---|
| **R-483-01 — financial repair / D-04** | **Resolved.** Both billing resync rows now limit initial execution to the Founder super-admin, record zero for all other roles until delegation, and require P01-H denial. Payouts backfill remains Founder-only. Rule 4 and F-PM-3 prohibit an execution window while later monetary controls are pending. Future eligibility is distinguished from current execution; ordinary annotations remain administrative. |
| **R-483-02 — legal-hold placement** | **Resolved.** CSV line 67 now makes placement critical, SA-only, with a D-05 procedure, and includes the P01-H role removals. The unsupported protective exception is withdrawn. |
| **R-483-03 — D-08b and outside-router prerequisites** | **Resolved.** E3/E5 explicitly require Founder-only execution enforced by P01-H before their audit packets; E3 includes its named batch procedure. E4 preserves facility-manager authority. E6 preserves active-guardian authority without platform override, confirmed atomic creation, pending central delivery, uncertainty/replay safeguards and stricter withdrawal. Historical policy-pending notes are distinguished from the accepted D-08b contract. Manual operator rules are not transferred to schedulers or customer workflows. |
| **R-483-04 — privilege versus inventory coverage** | **Resolved.** Sixteen platform-gated or platform-branch entries now identify explicit F-PM-4 coverage gaps; E3/E5 retain their separate packet ownership. No new audit classification is invented. These gaps remain an explicit P01-E2 planning/follow-up obligation rather than silently disappearing from coverage. |
| **N-483-01 — role normalization** | Parentheses and apply-only role comparisons are corrected, and adapter admission is distinguished from effective execution. A remaining count-label clarification is nonblocking; see below. |
| **N-483-02 — D-09** | Resolved: the document no longer claims that D-09 coverage remains an open decision. |

The accepted decision log, entire decisions subtree, D-08a classifications and notes, and existing E3–E6 packet files remain unchanged. The governing execution limits and domain safeguards are preserved. No application runtime file changes in this delta; the only added backend file is a records-invariant test.

## Independent verification

| Check | Result |
|---|---|
| New records invariants plus isolated documentation guards | **12 passed, 1 deselected**: six new cases plus six guards. The subprocess-dependent CLI case was excluded; shared conftest/lifespan excluded; no network or subprocess attempts |
| Inventory / matrix | 136 unique routes, 16 columns; all claimed audit/step-up inventories and the 77 approved D-08a entries preserved, with their approved classes/notes |
| Recorded coverage gaps | 16 explicit F-PM-4 entries; E3/E5 separately owned |
| Stored prior review | **16/16 checksums**, all **17 members byte-identical** to the resident rework pack |
| Earlier archives and policy sources | Unchanged |
| Backlog / gates | 54 tasks / 27 columns; 10 gates / 26 columns; complete membership; BOM/CRLF preserved. Only ADM-005/ADM-006 status cells changed; gate register unchanged |
| Authored whitespace / source | Clean with CRLF allowance and archive exclusion; tracked checkout clean |

The tests provide useful record invariants, not proof of implemented permissions, full audit coverage or every possible policy mutation. Manual review checked the corrected authority and prerequisite language against the controlling decisions. No application/provider test, staging capture, production action or live customer-data operation was performed.

## One nonblocking note: N-483-D01

The P01-H change heading says **61 rows plus the audit-log detail row**, while its table totals **62 plus detail**. The CSV has 61 role/gate changes, with two additional audit-list/detail scope updates. Clarify the counting basis, for example **61 role/gate changes plus two audit-list/detail scope updates**. The actual target scopes are clear; this is not a remaining permission-policy blocker.

Carry this note and this approval pack with the required main integration or next substantive records touch. No standalone wording-only or pack-only commit is requested.

## Main integration and merge handoff

At the final snapshot, retrieved **23 October 2026 03:57:51 UTC (22 October 22:57:51 CDT)**, the reviewed head was still published. Five listed checks were successful: backend collection, frontend tests, frontend build and both Vercel entries. The backend known-failure gate remained in progress; this report does not claim it passed.

Main advanced through #485 to `d741fb2`. Its changes since the branch base are confined to `backend/core/recovery_care_editors.py`, `backend/tests/conftest.py`, `backend/tests/test_care_authority_contract.py` and `backend/tests/test_dunning_test_environment.py`. None overlaps the PR's authored files. An independent `git merge-tree --write-tree 58e73c2 d741fb2` succeeds with preview tree:

`cba86635d495b7a6a42079735ec64a66aba4194c`

This preview is evidence of a conflict-free composition, not an executed merge or a passing test result on that future head. Keep auto-merge off. Integrate current main, carry the note/pack in the substantive records touch if appropriate, and return the resulting exact head with its tree and CI. If only the reviewed integration occurs, the preview makes the final check narrow; additional record edits must also be identified, and the final tree will differ from the bare preview. If main moves again, report the actual new delta.

After final-head approval and required checks, follow the standing pinned squash-merge process with Founder GitHub approval last and merged-tree verification. This content approval does not carry automatically to a changed head. P01-E2 can proceed using the reviewed canonical matrix after this records step lands; F-PM-4 still needs explicit classification/ownership handling in that work. ADM-005 and APG-01 remain open.
