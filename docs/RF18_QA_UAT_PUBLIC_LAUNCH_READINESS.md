# RF18: QA, UAT, migration and public-launch re-readiness

Status: Codex-reviewed and locked.

RF18 is the evidence phase that sits between engineering completion and public launch. It is not a launch approval. In V5 it certifies from the readiness rubric (`backend/core/readiness_rubric.py`, rendered to `docs/READINESS_EVALUATION_REPORT.md`, FD-2026-09-09-29), which supersedes the RF4 certification and references every RF proof module; the V4 phase documents, reports and packages RF18 once read stay in the V4 archive and are not required in this repository (G1 close-out A2, 19 September 2026).

| Row | State |
| --- | --- |
| Locked RF evidence matrix | derived from the rubric: each of RF1 to RF17 is ready when its proof module exists, at least one rubric line item references it, and the rubric has no findings |
| Launch-critical source evidence | derived from the rubric line items for RF1, RF2, RF5, RF7, RF9, RF10, RF12, RF13, RF14, RF15, RF16, RF17 |
| Overclaim guards | the rubric must not be launch-ready, and the store, full-offline and provider-delivery claims must not be marked launch-ready |
| Staging UAT | required |
| Public launch | no-go until UAT acceptance |

Under FD-2026-09-11-01 the seven UAT rows are pilot evidence: the staging rehearsal (`docs/STAGING_REHEARSAL_RECORD_2026-09-17.md`) covered the four FD-2026-09-09-33 trainer scenarios, and the closed production pilot supplies the rest; the founder accepts, fails, defers or reruns each row at the close-of-pilot review. RF19 reads this document and the generated RF18 report and package (`backend/scripts/build_rf18_qa_uat_public_launch_readiness.py`).
