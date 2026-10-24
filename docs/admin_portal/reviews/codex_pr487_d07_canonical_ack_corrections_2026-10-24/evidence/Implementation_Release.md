# D07 shared implementation release and canonical handoff

24 October 2026. G3 releases the existing Care owner's four-path **local implementation** reservation against the unchanged accepted Care contract. The canonical ACK supplies the required field representations, bounded uniqueness lookup, source binding, test paths and canonical integration plan. Its two conflicting canonical details must follow `Canonical_Implementation_Clarifications.md` before canonical opt-in or joint implementation approval. They do not block independently safe default-off shared work and do not require another Founder product decision.

## Exact working baseline and publication dependency

Care starts a separate candidate from G3 integration commit `0aec343d297675acc2b979badab387bb145a98f9`, tree `4ac5708d519106936c03b7ee5873b6a8d896e0b8`, in `/Users/rianray/LocalDev/EquineSync-family-integration-20261024`. Use an isolated checkout and retain the root checkout unchanged. Its shared source still exactly matches Care's reviewed packet:

| Shared file | Git blob | SHA256 |
|---|---|---|
| backend/core/editor_commands.py | 5390ae0a1cad7b599593d0d5f3201363462dcd7e | d84589a9a1a6c9520862525329f4a55efcc70b85c496a0ba386ca86ecf623b6a |
| frontend/src/hooks/useRegisteredEditor.js | 83967b143aa2affa2208545922445d29837099fd | 4b19700f8593cf714d7454279f8e6519dc5521ae7d2349023a78f65a70145ca9 |

Published main remains `e19b538c7907c6d3d770d3162ea94e00f8db482b`; #487 remains `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`. Their shared blobs are older than this local composition. This release does **not** approve or silently publish the intervening shared changes. G3 must qualify and publish the required predecessor changes, or obtain a separately reviewed transplant onto published main, before a main-target D07 PR is ready. A four-file delta against the local baseline is not automatically a four-file isolated PR against main.

Return both the exact local delta and its predecessor dependency list. Canonical P01-E2 consumes only the shared change that actually merges to main; no unpublished source is copied into #487.

## Sole shared writer: existing Care chat

1. `backend/core/editor_commands.py`: the reviewed opt-in exception/witness, readonly observation before terminal transitions, exact rejection/completion CAS and readback, validated presentation. Default is off.
2. New `backend/tests/test_editor_command_not_applied.py`: isolated shared-contract cases.
3. `frontend/src/hooks/useRegisteredEditor.js`: strict legacy-only rejection branch, actual attempt/baseline association, generation and protected-save guards.
4. New `frontend/src/hooks/useRegisteredEditor.notApplied.test.jsx`: focused hook cases.

The new test paths remain the existing Care reservations; they are absent at the checked root/main. All other regression inputs remain read-only. Preserve the separate sealed W1 seven-file candidate and commit `deafd96649000198471f9aab6a3b836981e7e920`. Serialize Care's shared file work. No recovery storage, stylesheet, navigation, provider, authority, audit, schema/index or canonical adapter edits are included. If a protected-save ordering problem requires another seam, return its exact scope before editing that file.

Use the immutable Care amendment and its acceptance plan. Keep every unexecuted case Not run. Inspect the admitted synthetic harness and exact inventory before execution; do not invoke application startup or real DB/provider connections inadvertently. Return the exact candidate commit/tree, four-file diff, pre/post hashes, collected case inventory, raw results, regression boundaries and independent source/test review. Synthetic tests do not establish real-driver race exclusion or runtime acceptance.

## Sole canonical writer: existing Claude P01-E2 builder

Retain `backend/core/admin_action_claims.py`, `backend/core/admin_editor_commands.py`, the existing #487 evidence pack and these supplied canonical test paths:

- `backend/tests/test_admin_action_claims_d07_p01e2.py`
- `backend/tests/test_admin_editor_not_applied_p01e2.py`

The narrow `backend/routes/admin_portal/facilities.py::disable_facility` seam remains within Claude's existing #487 ownership. Current collision inspection found that path only in #487 among the nonrestricted open PR set; G3 assigns no second writer. Preserve step-up, critical action class, validation, already-disabled conflict, audit and receipt semantics. Test the direct-key requirement and all eleven aliases.

Implement D07-ACK-01 (classify and validate before declaring no seal) and D07-ACK-02 (hold an unbound alias before any canonical call) from the clarification document. Keep true direct-key behavior separate. The existing reviewer receives the exact integrated head/base after Care's published shared change is merged into #487 by its existing owner. Normal CI, required human review and deployment decisions remain separate. Auto-merge stays off.

## Gate state

Shared contract/source plan: accepted unchanged. Care local implementation: released. Canonical side: corrections and implementation evidence owed. D07 finding: open. Shared/admin integration, actual-driver exclusion proof, browser/device acceptance, merge and deployment: not established by this handoff. The authored 15 shared-backend, 10 frontend and seven canonical scenario groups remain Not run until supported by actual execution evidence; they are not collected-test counts.
