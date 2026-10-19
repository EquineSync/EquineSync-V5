# Codex review — PR #457 at 1d31fa2

**Verdict: REWORK.** Technical review of records only, 19 October 2026. Two required records corrections; no new Founder policy decision is needed to address them. Do not arm auto-merge on this head.

| Identity | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/457 |
| Reviewed head | `1d31fa204f4ee5bdcb780a8c67119ce517cf725c` |
| Base and head parent | `f1490cfae604912636d7c4ea3e43b6d68e1c1deb` |
| Head tree | `af7ea202b7282d8df605bb0359f432e3307a9052` |
| Scope | 48 files under `docs/admin_portal/`: five maintained records, ten decision-pack members, 33 prior approval-pack members |
| Final GitHub observation | Same head/base; OPEN; auto-merge null; REVIEW_REQUIRED / BLOCKED; all six reported checks successful |

## Required corrections

### R-457-01 — [P2] Include both new tasks in the gate register

**Locations:** `docs/admin_portal/APG_BACKLOG.csv:54–55`; `docs/admin_portal/APG_GATE_REGISTER.csv:5` and `:8`.

The backlog assigns ADM-053 to APG-03 and ADM-054 to APG-06, but neither appears in that gate's `task_ids`. A closure checklist built from the register would omit the newly assigned grant-restoration and population-field requirements. Checking all 54 backlog rows found exactly these two membership mismatches.

**Fix:** add ADM-053 to APG-03 and ADM-054 to APG-06 in the gate register, with any directly needed deliverable reference. Preserve existing gate states, review states, acceptance and release-authorization limits. Verify every backlog task is listed in its assigned gate; this is a records change, not gate completion.

### R-457-02 — [P2] Make the matrix-design prerequisite explicit before P01-E2

**Locations:** `docs/admin_portal/PACKET_P01-E_ADM-005.md:628–633`; `docs/admin_portal/HANDOFF.md:94`; corresponding ADM-005/ADM-006 backlog status cells.

The controlling approved record requires the route permission notes to be reconciled into the D-02/D-05 matrix before implementation. The new packet associates reconciliation with P01-H, while the new schedule places P01-E2 before P01-H. The plan does not establish when that pre-implementation requirement is met, so a builder following the schedule can defer it until after P01-E2.

**Fix:** explicitly assign and review the permission-matrix design/reconciliation as an entry requirement before P01-E2 implementation. P01-H may still perform runtime role enforcement later. State this split in the packet, handoff and relevant backlog cells. This resolves the dependency without changing the accepted P01-E → P01-F → P01-D order or treating an audit class as a permission grant. This is a documentation dependency defect, not a finding of a new runtime bypass.

## Non-blocking wording notes

These can accompany the required records delta; they do not call for separate commits or additional Founder decisions.

- **N-457-01 — Current versus historical status.** `HANDOFF.md:5` still describes #420 as awaiting final-head review, despite the correct merge entry at line 92. ADM-005's status retains “each awaiting a Founder classification” before appending D-08a approval. Mark the old review/classification clauses historical, and distinguish the runtime `UNRESOLVED` set from approved policy awaiting P01-E2. Use “to be implemented” for P01-H in ADM-006. C-04/C-06 in the decision log can point to the new decisions while retaining their history.
- **N-457-02 — Ownership is not yet a packet identifier.** `PACKET_P01-E_ADM-005.md:637–639` says each outside route has its owning packet named in the appendix. The preserved appendix names domain ownership roles and separate scoped work, not concrete packet IDs. Bound the maintained wording to “ownership roles identified; scoped packet IDs remain to be assigned,” or explicitly assign those IDs. Preserve the received pack byte-for-byte and the open protective-create review.
- **N-457-03 — Preserve the strength of D-14's wording.** `APG_DECISION_LOG.md:49` and ADM-053's acceptance text turn “prefer a new linked grant” into an unconditional requirement. Restore “prefer,” or distinguish a later implementation choice from the Founder's exact policy. The full controlling approved record already retains the correct preference, so this is not a policy-fidelity blocker.

## Verified independently

- The nine A2 rows preserve the approved policies and their limitations. D-09 is partially resolved: Founder-only staffing/no named backup, with hours, time zone and response commitments outstanding. The accepted D-03/D-06/D-08 rows are unchanged. The quoted original approval is by reference; the full policy is correctly identified as a restatement. The builder-session instruction is supported by the supplied handoff/shareable wording, not independently retrieved from that other session.
- Both stored packs match their resident copies **and the actual local ZIP members byte-for-byte**. All **41 checksums** verify: decision pack 9/9, prior #420 approval pack 32/32. ZIP integrity and exact membership pass.
- The 77 approved route tuples match `UNRESOLVED` at this head exactly, with the approved 3 routine / 45 fail-closed read / 29 fail-closed action split. The five outside-router entries match their separate source inventory. Audit classes do not expand permissions; guardian and facility-context boundaries remain.
- #420 merge `d77dac9250a908d187d63b98ca1925b13ac68c80` has sole parent `d93b644…` and the same tree as approved `8cb55cd…`: `31a89aacd124aacede5854f84e84a08a7df837df`; the diff is empty. GitHub confirms the merge at `2026-10-19T03:25:57Z` and approval on the approved head. In America/Chicago that merge was 18 October at 10:25:57 p.m.; the stored UTC timestamp is correct.
- The records rebase from `8409dde` to this head retains stable patch ID `c7c51c5b603454446553dfecc90364e5ee8d9eb5`.
- **7 document/source guard tests passed, zero skips**, with four existing FastAPI deprecation warnings. Authored whitespace check passes with the CRLF allowance and review archives excluded. Backlog CSV shape, unique IDs and CRLF are valid. No runtime/test source changes are present; no broader local application suite was needed for this records review.
- Final GitHub read confirms the reviewed head and base are unchanged, auto-merge remains off, and six reported checks pass. The protection snapshot lists three required status contexts; all pass. CI results do not replace the records findings.

## Return path and limits

Correct the required items in a records-only delta, preserve both received packs, rerun the document guards and membership/consistency checks, then return the exact resulting head for Codex review. Do not arm auto-merge based on this REWORK report. No need to re-ask the approved Founder policy questions.

This review does not accept P01-E, complete ADM-005, close APG-01, claim enforcement of newly approved policies, or authorize a staging/production action. No repository edits, PR comments/reviews, merges, policy execution or deployment were performed by this review.
