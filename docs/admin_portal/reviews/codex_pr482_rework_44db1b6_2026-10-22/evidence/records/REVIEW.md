# PR #482 records consistency at 44db1b6

Exact head: `44db1b68b123351b40f7b5a012f9b01e75e2a263`, parent `314842eeaa7a92d60b8830b6de3047f4d1b8ccb8`.

Recommended disposition: **REWORK for current-state consistency and a narrowly overstated recovery-binding description**. No runtime code change is requested. Source inspection and structural checks only; no application suite, live system or GitHub action was performed by this reviewer.

## R-482-01 — acceptance is simultaneously recorded and denied

The new decision D-25, backlog ADM-003 row and APG-01 register record P01-D acceptance and ADM-003 completion, leaving ADM-005 open. Several maintained locations still state the opposite as current text:

1. `PACKET_P01-D_ADM-003.md:12–16`: the initial `Status` still says it awaits Codex review, auto-merge off, and is not Founder acceptance or ADM-003 completion. This directly contradicts the new merge-and-acceptance paragraph at 664–671. Update the top status to the actual approval/merge/acceptance chain or explicitly date and label the old text as history, with the current status adjacent.
2. `HANDOFF.md:93`: the Founder next-action paragraph still says ADM-003 part 2 and ADM-005 remain before APG-01 closes. The changed current-state paragraph and register correctly say ADM-005 alone. Reconcile this sentence with D-25.
3. `evidence/P01-D/P01-D_BUILD_RECORD_2026-10-19.md:88`: the concluding `What this is not` still says not Founder acceptance of P01-D and not ADM-003 completion immediately after line84 records both. Scope that old disclaimer to the earlier build/test evidence, or retain only the still-current exclusions while naming the new D-25 outcome. Refresh this record's checksum after correction.
4. `HANDOFF.md:5`: earlier clauses in the same current-state line say P01-D is “pending implementation and acceptance” and that “since 19 Oct” ADM-003 part 2 and ADM-005 remain. Later clauses record completion and ADM-005 alone. Mark these earlier states as dated history or replace them with the D-25 state; the old 15 Oct clause is already labelled historical, but the 19 Oct clause is not.
5. `evidence/P01-D/P01-D_BUILD_RECORD_2026-10-19.md:3`: the opening currently says the rework is on the branch, auto-merge off, awaiting review. Explicitly scope that sentence to its historical snapshot and identify the current outcome.

These are a single records-integrity issue, not five separate blockers. A reader following the canonical status and next-action text should not have to decide which contradictory statement governs. Historical test counts and historical limitations need not be erased. The beginning of HANDOFF's next-action item1 still asks for the already-merged #465 review; it should likewise be labelled historical and lead with the actual next review/build action.

## R-482-02 candidate — recovery claim epoch binding description

The D-25 body at `APG_DECISION_LOG.md:42` summarizes vault-code recovery as an atomic claim bound to both factor generation and session epoch. In the actual source, the sign-in claim at `backend/routes/auth.py:907–909` passes the epoch snapshot as well as factor generation; step-up at line961 and disable at 1072–1073 pass factor generation only. Their privileged-access checks remain separate. The blanket wording should therefore be narrowed without changing runtime or acceptance scope: factor-generation-bound claims, with the sign-in claim additionally epoch-bound, and privileged access subject to the session checks. This review does not reopen the already-reviewed implementation or assert a newly reproduced security flaw; it identifies the precise implemented property that the new acceptance record may claim.

## Review provenance and retained boundaries

D-25 explicitly names Codex approval of c81f918 and d90c924 and discloses that the later merged head7b6a422 did not await Codex's identity check. It does not falsely claim an approval on7b6a422. Other summaries name the approved heads and describe the intervening main merges; a pointer to the explicit D-25 limitation would make them easier to read, but this is not an additional blocking finding.

Founder acceptance is recorded from the builder-session quotes supplied in the handoff; no independent builder-session transcript was retrieved. The review does not convert that acceptance into a Codex approval of the later runtime head. ADM-005, the permission-matrix entry requirement, P01-E2/H and the outside-router follow-ups remain open. No gate-level acceptance or release authority is added.

## Structural checks

- 54 backlog task IDs are unique and every task remains listed in its assigned gate; 10 gates.
- Only ADM-003 changes in the backlog (seven fields); only APG-01 changes in the register (technical review, Founder acceptance and evidence).
- APG-01 task membership stays intact; gate status IN_PROGRESS, test status NOT_RUN and release authorization NOT_RECORDED remain unchanged.
- Both CSV files retain UTF-8 BOM and CRLF with no bare LF; rows retain their expected field counts.
- D-25 has four table cells.
- Source remains tracked-clean. Detailed structural results and exact contradictory excerpts are preserved in the sibling JSON files.

Merge history, CI, approval-pack integrity and the remaining handoff claims are verified by the parent reviewer separately.
