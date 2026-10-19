# PR #464 records review

Reviewed exact extracted head `8b340900acf3f64c087393edf41cb282207ceffd` against the supplied authored delta from `5bccfb62364ec4c9e3d41bde605de7b0a491707a`, with the resident PR #461 delta-2 review at `9c7a108ccfdf061668b7fa902d51ffb5c876c36c` as the disposition baseline. Repository files were not edited. Root review owns runtime verification, checksums, and independent Git/GitHub identity checks.

## Finding

**R-464-01 / P2 — Reconcile current acceptance and remaining-task statements.** Primary changed location: `docs/admin_portal/HANDOFF.md:93`; related current-state paragraph at line 5 and `docs/admin_portal/APG_GATE_REGISTER.csv:3`.

The handoff's current Founder action now says P01-E and P01-F are accepted under D-22 / D-23, but the same paragraph still says “P01-E's packet acceptance is not recorded.” Its opening current-state paragraph also retains “APG-01 stays open on ADM-003 (part 2), ADM-005 and ADM-008” before later saying ADM-008 is complete and listing only ADM-003 / ADM-005. The APG-01 gate row still omits the P01-E / P01-F approvals and acceptances and lists ADM-008 among the tasks remaining before the gate closes. These conflict with the acceptance decisions this PR introduces, both packet headers, and the revised backlog. Readers following the active gate register or next-action instructions receive a different completion state from the canonical log.

Reconcile these current records with D-22 / D-23: P01-E accepted only for part 1, ADM-005 still in progress; P01-F / ADM-008 complete only within its reviewed scope; APG-01 still IN_PROGRESS because ADM-003 part 2 and ADM-005 remain. Add the E/F review and evidence references to the APG-01 row without marking the gate reviewed, accepted, passed, deployed, or released. This is one bounded records defect, not an authorization or runtime defect.

## Acceptance provenance and scope

- `APG_DECISION_LOG.md:39` binds D-22 to P01-E at reviewed `8cb55cd`, merged `d77dac9`, and retains P01-E2, P01-E3 through E6, and P01-H. It explicitly excludes ADM-005 completion and staging/production authority. The P01-E packet header and ADM-005 backlog cells agree.
- `APG_DECISION_LOG.md:40` binds D-23 to P01-F at reviewed `9c7a108`, merged `5bccfb6`, and closes ADM-008 only within the reviewed scope. It preserves ADM-054, D-06(7) publication requirements, resync/backfill boundaries, item-discount limits, and the gross-amount limitation. The P01-F header and revised backlog cells agree.
- Both decisions quote the 19 October builder-session statement “Founder accepts items Codex has approved” and expressly enumerate the two then-reviewed, merged packets. The user's supplied handoff provides that attribution for this review; this delegate did not independently retrieve the original builder conversation. The record does not convert the statement into a future blanket acceptance or permission to execute customer/provider/staging/production actions.
- The new producer change remains subject to the current PR review. The handoff at line 92 identifies it as a bounded change and retains review plus GitHub approval before auto-merge. It does not claim the old PR #461 approval covers the new head.

## PR #461 non-blocking-note dispositions

| Note | Records/static-source disposition |
|---|---|
| N-461-D2-01 | Applied in the authored producer branch and PR-17: absent subscription-level discounts require observed customer scope; item plus nonempty customer discount returns `unknown:item_and_customer_unresolved`; item with observed-empty customer remains valued; unobserved customer returns `unknown:customer_discounts_unobserved`. The packet at lines 226–235 describes the same boundary and explicitly says no general stacking was implemented. Root owns execution of the controls. |
| N-461-D2-02 | Corrected to six persistence sites in the packet at lines 190–196 and build record at line 67. Source inventory finds normalized writes at handler lines 748, 812, 901, 952, 1070, and 1171, matching the prior review. The payment-intent branch is not counted as a seventh persistence write. |
| N-461-D2-03 | `APG-00_FIXTURES.md:127` now identifies the 23/2/2 population coverage as 27 subscription rows classified through billing workspaces, expressly not a workspace/customer count. Values are unchanged. |

No additional blocking records defect was established. The packet's older item-override explanation is narrowed by its explicit later N-461-D2-01 disposition, so it is not a separate finding. The backlog's older pending-review/acceptance text is introduced as History. The archived PR #461 review correctly retains its then-current “not Founder acceptance” boundary; it should not be rewritten to reflect a later decision. The build record's final “What this is not” language continues to distinguish test/build evidence from acceptance authority, which is now separately recorded under D-23.
