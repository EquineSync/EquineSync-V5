# PR420 b7d1026 primitive, classification, records and integrity review

Exact head: b7d1026b518539e95e79734e7919b3c453eed4c1. No repository/source edits, provider calls or live-state mutations.

## Verified records finding (P2)

The build record claims a passing real-Mongo AD-33 regression for an editor receipt completed with `audit_outcome_recorded: null`, followed by a GET that rechecks the audit store and updates the receipt. That test is not in the submitted source.

Locations:
- `docs/admin_portal/evidence/P01-E/P01-E_BUILD_RECORD_2026-10-15.md:37`: AD-1..AD-33, 35 passed, AD-33 on real Mongo.
- Same file line73: AD-33 marked PASS.
- Same file line109: R-420-D06 cites AD-33 real Mongo.
- `docs/admin_portal/PACKET_P01-E_ADM-005.md:422`: acceptance case AD-33.
- Builder delta2 handoff repeats AD-33 among successful real-Mongo cases.

Both AST inspection and independent `pytest --collect-only` find exactly35 tests: AD1 through AD32 plus AD28b, AD29b and AD31b. The file ends at line1271 after AD32. There is no AD33 and no null-receipt refresh assertion elsewhere in that file. The numerical total35 is plausible; the specific claimed scenario is unsupported. Add and actually run the intended regression, or remove the claim and identify the scenario as not run. The UI reviewer independently owns the runtime implementation/reproduction for this path.

Evidence: `audit_collection.txt` and `audit_collection_metadata.json` (source SHA256 pinned).

## Preserved/fixed checks

- R-420-04 remains resolved: actual portal editor inventory26, two fail-closed aliases and24 unresolved; policy counts4/18/13/77/5.
- R-420-05 remains resolved: customer/facility alert payload is unresolved; failed write counted.
- `core/audit.py` is byte-identical to the previous reviewed head. Independent task-isolation, nested-context, cancellation and outcome-readback probes still pass.
- The prior nonblocking policy docstring scope correction is applied; AD-10 now says502.
- The prior receipt free-text issue is corrected: an actual credit route with a synthetic reason retains its existing initial action response, but its operation GET, stored receipt and replay omit the nested reason; the replay calls the fake provider zero additional times.

Five independent local probes pass (`test_delta_primitives.py`, `delta_primitives.txt`). Tests use real mounted routers with fake data/provider only. Pytest-mark warnings arise because the external probe imports the project test module without the project's pytest configuration; no test skips or failures.

## Rebase and pack identity

- The full binary diff7bbcf8b→1a48bc3 equals6e6e18b→893ace8 byte-for-byte, SHA25684e8c6263ff0e2b3b7eb90a326e29f80c50082410fbb0a8a3d1bc01bbaa5d979.
- Old head→rebased head equals old base→new base exactly. Only inherited `backend/core/care_editor_commands.py` and `backend/tests/test_care_editor_recovery.py` changed. No patch-content drift.
- New stored prior-review pack:35/35 checksums valid; all36files byte-identical to original ZIP; REVIEW.md equals delivered standalone review markdown.

Evidence: `rebase_proof.json`, `pack_integrity.json`.
