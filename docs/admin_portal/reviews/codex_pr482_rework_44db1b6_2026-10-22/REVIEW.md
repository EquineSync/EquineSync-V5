# PR #482 — Codex records review at 44db1b6

Review date: 22 October 2026 (America/Chicago). Reviewer: Codex.

**REWORK at `44db1b68b123351b40f7b5a012f9b01e75e2a263`.** Two records corrections are required. No runtime change, new Founder decision or reopening of the P01-D implementation is requested. Keep auto-merge off and return the corrected records head for a narrow delta review.

| Identity | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/482 |
| Reviewed head | `44db1b68b123351b40f7b5a012f9b01e75e2a263` |
| Parent / current main | `314842eeaa7a92d60b8830b6de3047f4d1b8ccb8` |
| Scope | 65 files under `docs/admin_portal/`; no backend/frontend change |
| GitHub | OPEN, REVIEW_REQUIRED, auto-merge null; five listed checks successful, backend non-regression gate running at final snapshot |

## R-482-01 — P2: reconcile current status with D-25

The new decision, backlog and gate row record P01-D acceptance and ADM-003 completion. Several maintained current-state summaries still contradict that result:

| Location | Contradiction |
|---|---|
| `PACKET_P01-D_ADM-003.md:12–16` | The packet's Status still awaits Codex review, says auto-merge off, and says Founder acceptance and ADM-003 completion are not established. The appended merge paragraph at 664–671 records both. |
| `HANDOFF.md:5` | Earlier in the current-state paragraph, P01-D “is pending implementation and acceptance,” and the 19 October remaining-work clause still says ADM-003 and ADM-005. Later clauses in that same paragraph record D-25 and ADM-005 alone. |
| `HANDOFF.md:93` | The current Founder next-action item still lists ADM-003 part 2 among the work remaining before APG-01 closes. |
| `evidence/P01-D/P01-D_BUILD_RECORD_2026-10-19.md:3,88` | The opening still describes the branch as awaiting review without clearly limiting that statement to its historical snapshot; the closing “What this is not” explicitly says “Not Founder acceptance of P01-D, not ADM-003 completion,” immediately after the new acceptance section at 82–84. |

These are not objections to preserving history. They are unqualified current-status statements in the documents used to choose the next packet and assess acceptance.

**Repair:** make the top/current summaries state that #465 merged as `314842e` and P01-D was accepted under D-25, with ADM-003 complete within that recorded scope. Keep earlier outcomes as explicitly dated historical snapshots. Scope the build record's closing limitations to what remains unestablished: APG-01 closure, D-02/D-05 enforcement, staging verification and production authorization. Preserve ADM-005 and its permission-matrix/E2/H/E3–E6 work, the gate's IN_PROGRESS/NOT_RUN states, and unrecorded gate/release acceptance.

Keep the distinction between Codex's approvals of `c81f918` / `d90c924` and the later unreviewed merged head `7b6a422`; do not resolve the status contradiction by implying a Codex approval that did not happen. Refresh the build-record checksum after its authored text changes. Archived packs remain unchanged.

## R-482-02 — P2: limit the recovery-claim epoch assertion to its actual caller

`APG_DECISION_LOG.md:42` describes recovery as an “atomic claim bound to factor generation and session epoch.” This is broader than the implementation being accepted.

The shared helper in `backend/core/mfa.py:88–111` always applies its factor-generation conditions; its extra `bind` equality conditions are optional. The three production callers in this tree differ:

| Caller | Source | Claim conditions supplied |
|---|---|---|
| MFA sign-in verification | `backend/routes/auth.py:907–909` | Factor generation **and** `bind=epoch_query(user)` |
| Privileged step-up | `backend/routes/auth.py:953,961` | Factor generation; no `bind` argument |
| MFA disable | `backend/routes/auth.py:1072–1073` | Factor generation; no `bind` argument |

The separate privileged-session checks do not make every recovery-code database claim epoch-bound. This is a correction to the acceptance record's description, not a new runtime vulnerability finding or a request to alter the approved design.

**Suggested replacement:** “recovery by vault code, with atomic claims bound to the factor generation; the MFA sign-in claim also binds the session-epoch snapshot, while privileged access remains subject to the separate session/epoch checks.” Preserve the actual Founder quotes and D-25's acceptance scope. No new code or policy decision is needed for this wording fix.

## Verified merge history and preserved boundaries

- #465 is merged as `314842eeaa7a92d60b8830b6de3047f4d1b8ccb8`, sole parent `cfeae7942fd773dbc9f1c0b2a4d61cf43eb1b94b`.
- The squash tree is `38127ac9f36049b4c50e13c9ad4a97e484d036ce`, identical to `7b6a42230d9bc1c05ed1455a0c2f44082ad6c4bb`; their source diff is empty.
- Independently composing `d90c924` with main `cfeae79` produces that same tree. The 14 inherited paths have no changed-path overlap with the P01-D changes. This establishes tree identity/preservation; it does not retroactively supply the omitted final-head integration review.
- D-25 explicitly says Codex's identity check of `7b6a422` was not awaited. That disclosure must remain. The approval packs accurately cover `c81f918` and `d90c924` only.
- GitHub shows the final #465 checks successful. The builder's explanation of the earlier scheduler-related failure and the larger local test totals were not independently reproduced in this records review.
- D-25's Founder quotes agree with the supplied handoff. The original external builder-session transcript was not independently inspected.
- APG-01 remains IN_PROGRESS, its test status NOT_RUN, and gate acceptance/release authorization remain unrecorded. ADM-005 remains open. This review does not dispute the supplied Founder acceptance merely because the final integration check was not awaited.

## Integrity and focused checks

| Check | Result |
|---|---|
| Stored c81f918 pack | **30/30** checksums; all 31 members equal resident originals |
| Stored d90c924 pack | **25/25** checksums; all 26 members equal resident originals; nested frontend 9/9 also verifies |
| Build-record checksum | **1/1** verifies |
| Documentation guards | **6 passed**, one subprocess CLI guard deliberately deselected under the network/process fence; zero network/process attempts |
| CSV structure | BOM and CRLF retained; 54 unique tasks / 27 columns, 10 gates / 26 columns; complete task-to-gate membership |
| CSV mutation scope | Only ADM-003 (seven fields) and APG-01 (three fields) changed |
| Runtime diff / source hygiene | Backend/frontend diff empty; authored whitespace clean; disposable source tracked-clean |

Handoff-only arithmetic note: the 65-file change is **8 maintained files plus 57 archive members**. The archives have 55 checksummed payload files and two top-level manifests. The stated 10 + 55 split is inaccurate; no evidence is missing. Correct the next handoff rather than manufacturing extra repository changes for that count.

No application tests, real database calls, provider actions, staging or production operations were run for this records-only change. Existing dependencies were used read-only. Resident archive members were compared without attempting to hydrate old iCloud ZIPs.

## Return for delta review

Apply R-482-01 and R-482-02 in the maintained records, update the affected checksum, rerun the focused guards/structure checks, and return the new head/base plus its exact delta. Preserve the approval archives, Founder quotes, missing-final-head-review disclosure, acceptance limits and open gate work. Auto-merge stays off until the corrected head is technically reviewed and the standing checks/approval conditions are met.

This review does not change the already merged #465 source, grant retrospective technical approval to `7b6a422`, close APG-01, or authorize staging/production action. No repository source, GitHub approval, branch setting or merge was changed by the reviewer.
