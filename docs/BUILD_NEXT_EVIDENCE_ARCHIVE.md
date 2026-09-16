# Build-Next, RF18, and RF19 evidence packages: where they live

Status: `RECORDED` (FD-2026-09-14-02, decision D-15(a), 14 September 2026).

EquineSync-V5 was created on 1 September 2026 as a clean working repository; EquineSync-V4 remains the historical archive. The Build-Next closure packages (`BUILD_NEXT_*_README.md` at the repository root, the `outputs/` screenshot folders, the founder-acceptance and go/no-go ledgers) and the RF18 / RF19 QA, UAT, and staging evidence bundles were produced in V4 and were **not** imported into V5, by design: the reconciliation note in `backend/tests/ci_known_failure_baseline.json` records that V5 imported only current operating reference docs and active governance pointers.

## What that means for the test suite

Sixty-six `backend/tests/test_build_next_*.py` modules plus `test_rf18_*` and `test_rf19_*` were carried across with the source. Most of their tests check product behaviour and stay in the CI-selected set. The tests that instead assert that a V4 closure package exists and reads a given status (`ready`, `accepted_for_web_first_pilot`, `go_for_web_first_client_pilot`) cannot pass in V5 without either importing the archive or fabricating the ledger, and the second would be exactly the overclaim the baseline policy forbids. Those tests are listed in `backend/tests/live_test_allowlist.txt` under "Archived-evidence suites", so the non-live gate measures product behaviour rather than the presence of archived evidence.

The scripts behind them (`backend/scripts/build_next_*.py`, `rf18_*`, `rf19_*`) are unchanged. They still run and still report `blocked` until the inputs exist, which is the truthful answer.

## Where the evidence is

- EquineSync-V4 repository, root `BUILD_NEXT_*` READMEs and `outputs/` folders, at the commits the V5 initial import was reconciled from.
- The V5 launch record is `docs/READINESS_EVALUATION_REPORT.md` and the readiness rubric it renders; evidence produced in V5 (for example the HorseOps mobile screenshots under `docs/mobile/`) is committed beside the docs and pinned by non-live tests.

## Bringing a suite back

When an evidence capture is repeated in V5 for real (a staging UAT run, a role screenshot pass, a founder acceptance ledger), commit its package where the corresponding test reads it, remove that module or those tests from the archived-evidence section of the allowlist in the same PR, and let the gate select them again. Adjust the baseline counts in that PR as the README describes.

Nothing in this note approves launch, production, pilot, store, or UAT readiness.
