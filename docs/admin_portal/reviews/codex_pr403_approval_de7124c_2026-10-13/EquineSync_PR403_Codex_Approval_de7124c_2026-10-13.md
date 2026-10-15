# Codex technical approval: PR #403 at de7124c — 13 October 2026

**Decision: APPROVED for the reviewed records delta. R-E01 is resolved. No blocking findings remain.** The previously accepted functional staging evidence stands; P01-A is ready for the Founder's packet-acceptance decision within its stated scope. No additional staging capture or script change is required by this review.

Reviewed [PR #403](https://github.com/rianray2012-coder/EquineSync-V5/pull/403) at `de7124c54b4c968863e46661467e4edadaae3783`, base `6a5c336b8159aa18b2423ce87c7a3f7486c72196`. All 21 changed files are records/evidence. Codex did not modify the repository, submit a GitHub approval, alter auto-merge, merge, deploy, retrieve credentials or contact a deployed datastore. This approval is technical; GitHub's required checks and approval still apply.

**Disposition of the requested corrections**

| Item | Result |
|---|---|
| R-E01: sender-evidence claim | Resolved. Current specimen, HANDOFF and ADM-002 records describe zero matching log lines in the specific service/window and zero fixture notifications. They expressly state that this does not prove no mail was attempted. |
| R-E01: supporting receipt | Accepted as builder-retrieved evidence. The timestamped addendum records service/workspace, retrieval at 19:10:07–19:10:18Z, five separate text filters, UTC windows, counts and `hasMore: false`. The seven sanitized Assist requests have statuses matching the saved run. Earlier inconclusive queries are distinguished. The original manifests retain their then-correct pending markers. |
| N-E01: current status | Substantively resolved. The backlog identifies staging build `3ae9b7f` and the environment actually exercised; capture and core review are complete, while Founder acceptance and APG-01 closure remain open. The handoff's obsolete merge/capture instructions are replaced. Two residual labels below are nonblocking. |
| N-E02: 401 cause | Resolved. Both failed sign-ins are recorded as 401 with the underlying cause unestablished. |
| N-E03: helper roles | Resolved. Capture launching, account provisioning/audit/role bootstrap, configuration lookup and the superseded log helper are distinguished. Archiving and source inspection are not represented as reusable provisioning approval. |

Source anchors: `docs/admin_portal/evidence/P01-A/P01-A_STAGING_LOG_RECEIPT_2026-10-13.md:9–47`; `P01-A_STAGING_SPECIMENS_2026-10-13.md:13–21,55–68`; `docs/admin_portal/HANDOFF.md:5–7,92–95`; `docs/admin_portal/APG_BACKLOG.csv:3`.

**Independent validation and limits**

- **14 tests passed**, four existing FastAPI lifecycle warnings, **17.77 seconds**, at unchanged `de7124c`. The document/service and platform-role guard modules used normal conftest, an isolated local MongoDB database and synthetic data; external providers, background senders and dotenv were disabled. The temporary database was cleaned afterward.
- All **86 checksum entries across 10 manifests** verify. All **80 preexisting pack/review/helper files** are unchanged. The newly stored PR402 pack matches all **16 original ZIP members byte-for-byte**, including its 15 payload entries and checksum file.
- All **three original staging manifests** are unchanged. Entire `backend/` and `frontend/` trees remain unchanged from approved `e21aed4`. The staging script retains SHA-256 `81204f49e5210b113f4bb053c2920aa401286bd2bc8c9c3fdaa9ca96cc302b4e`.
- The receipt's seven response statuses agree with the saved run: four 200s, one 422 and two 403s. This review did not repeat the Render queries or independently observe mail-provider activity. The bounded receipt and explicit limitation satisfy the prior records correction; they do not become universal no-send proof.
- GitHub confirms #402 approval at **19:06:39Z**, followed by merge at **19:09:15Z** as `6a5c336`. Its tree exactly equals reviewed `7d125f6`; no unreviewed runtime delta was introduced by that merge. Review delivery timing is not established by GitHub's metadata.
- The saved #403 snapshot is OPEN/REVIEW_REQUIRED with auto-merge **disabled**. Five checks/statuses were successful and the backend non-regression gate was still running at capture. This technical approval does not bypass that check or branch protection.

The earlier 13-check staging capture, 63-test tooling approval and 139-test P01-A review are preserved historical results; this turn did not rerun those suites or the staging capture. Audit remains API-readback evidence, not durable-audit proof. MFA and production remain outside this packet's verified scope.

**Nonblocking cleanup when recording this approval**

`P01-A_REVIEW.md:37` still opens with **“Staging specimens are pending”** despite its corrected remainder. Replace that with “Staging capture complete; technical evidence review approved; Founder packet acceptance pending.” `HANDOFF.md:4` still names the older branch; update it to the actual records branch or remove the stale branch pointer. These small pointer fixes do not require another implementation rework cycle. Preserve historical reviews and original evidence unchanged.

**Next step under existing authority**

Record this approval and the small label corrections, then use the established squash-auto-merge process after GitHub's required checks/approval permit it, pinned to the final reviewed or records-only head. If only this approval and pointer corrections are added, identify that delta and preserve source/manifests; any substantive change needs its own review.

The Founder can now accept or return **P01-A as a packet**. Keep **ADM-002 In progress** and **APG-01 open** until their remaining requirements are complete; **P01-I remains required before APG-01 closes**. The standing staging `support_admin` account without MFA remains disclosed. Retain/demote is a separate Founder decision; nothing here resolves D-03 or changes that account. No production promotion is authorized by this review.
