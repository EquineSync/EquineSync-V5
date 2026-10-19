# PR #420 f906789: integrity and rebase review

Exact head `f90678981fa43d7e9f7bde7a743207aa8a21e813`; base `a97a1c0`. This worker reviewed rebase preservation, records, archived pack integrity and branding. Root and the editor worker own runtime outcome-review conclusions. No repository/source changes, provider calls, or large copies were made.

## Rebase proofs confirmed

1. `799ad7e..e0fa08c` and `fd0b28a..09fe0a6`, excluding `frontend/src/hooks/useRegisteredEditor.js`, share stable patch-id `ef99c0b0a87a098a9ffe8fd1d76c25e74a1149f3`. The patches differ only in index lines and hunk positions caused by main's editor additions, confirmed by `first_rebase_patch_comparison.txt`. They are identical after those headers are normalized.
2. `fd0b28a..0440521` and `a97a1c0..f906789` are byte-identical full binary patches, SHA-256 `2bceda5d7753a2bfff8ffc4fc4fe03914188068e2f65978bb196dbcf190fb530`, stable patch-id `5341a38249c94fcae83d9cceed0e23720194ea5a`.
3. `fd0b28a..a97a1c0` is one commit changing 53 files. Its file overlap with this branch is empty.

See `rebase_proofs.json`.

## #435 overlap preservation confirmed

Source comparison confirms both changes survived in the three overlapping files:

- `backend/core/editor_commands.py`: main's ManualPaymentNotApplied class, rejected-receipt projection, and exact manual-payment no-effect exception handler are identical to main. P01-E's acknowledgement audit fields and unknown-audit reread remain present.
- `backend/tests/test_refund_void_credit_authority.py`: the AST of main's `_Collection.update_one` is identical, preserving acknowledged true on both matched and unmatched results; P01-E's operation/provider test support remains.
- `frontend/src/hooks/useRegisteredEditor.js`: main's rejected-payment flow, execute guard and `baseVersion === REVIEW_REQUIRED` disabled condition remain. The audit-notice block is byte-identical to e0fa08c and its exported field is retained. The diff against current main is exactly P01-E's audit notice additions. This is a preservation result, not a finding that the existing editor audit logic is correct under every interleaving.

See `overlap_preservation.json`. The editor worker independently investigates the audit behavior admitted in the handoff.

## Pack integrity and N-D4-01 resolved

The stored `reviews/codex_pr420_delta4_rework_e0fa08c_2026-10-16/` matches `/tmp/equinesync-pr420-e0fa08c/review_pack` exactly: 58 members, 57 checksummed files plus SHA256SUMS, all 57 hashes valid; no missing, extra or changed files. REVIEW.md equals the resident delivered markdown. This comparison uses the resident original and its delivery-verification receipt; no cloud ZIP rehydration was attempted.

The build record at line 151 now correctly explains that the earlier delta-3 pack's pytest-cache README was among its 57 checksummed files, plus the manifest. N-D4-01's requested correction is satisfied; archived bytes are intact. See `pack_integrity.json`.

## Records and guard checks

- The CSV delta changes only ADM-005, preserving the 52 data rows and headers. See `backlog_cell_diff.json` for exact changed cells.
- The authored P01-E test source has 46 named test functions, including new AD-42 and preserved AD-33. This is a source inventory, not a second pytest execution; root performs the runtime checks.
- Policy classification remains byte-identical to e0fa08c. The records retain 77 unresolved classifications, ADM-005 in progress, no Founder packet acceptance, no APG-01 closure, and no deployment authorization.
- The new build record explicitly discloses the editor proof-readback absence/false gap at line 161. Disclosure does not establish that deferral is acceptable; the runtime worker assesses it separately.
- The build record names the first rebase base fd0b28a; the supplied handoff accurately identifies the later a97a1c0 base and explains the historical record. No identity ambiguity affects this exact-head review.
- Brand guard scripts are unchanged from e0fa08c. Independent unit run: **14/14 pass**. Independent active-source scan: **737 files, zero violations**. Raw output is `brand_suite.txt` / `brand_scan.txt`.
- The builder's full-suite 3567/1/325 result and disk-error cause are not independently reproduced by this worker. Preserve that attribution rather than describing the full suite as green.

No new blocking finding was identified in this worker's assigned integrity scope.
