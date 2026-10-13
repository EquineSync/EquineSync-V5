# Codex delta review: PR #401 — 13 October 2026

**Recommendation: REWORK for the records follow-up at `d67a060`.** Two corrections are needed in the new implementation/staging instructions. This does not reverse P01-A's code review or the accepted APG-00 design.

Reviewed [PR #401](https://github.com/rianray2012-coder/EquineSync-V5/pull/401) at `d67a060883995b9fa5398e7bf3f8c4ad8ba109da`, based on `67c341e2a49bb42592b1aaa273777c43be0e8917`. The first inspection/tests were at predecessor `256b047b4402599575ade9c46a4b6898fcc06bf5`. The rebased revision differs from that tree only in two inspected status lines: HANDOFF and the #399 merge row. The findings below remain present on the PR head. No application code changed in this follow-up.

**R-D01 — Preserve explicit unknown minor status (P2; required before this packet guides implementation).**

`docs/admin_portal/PACKET_P01-I_F-P01A-1.md:37–38` groups unknown and missing `minor_status` together and expects false. That contradicts `backend/core/platform_assist.py:105–107`; `unknown` is a defined status at `backend/core/minor_safety.py:22`.

| Input on a present owner row | Current `includes_minor_data` |
|---|---|
| `minor_13_to_17`, `under_13` | true |
| explicit `unknown` | **true** |
| `adult` | false |
| absent, null or empty status | false |

I evaluated the extracted pure predicate independently, without importing the application. The packet's expected false for explicit unknown could cause the builder to weaken both the warning and audit classification while fixing a projection defect. Split MI-4 into explicit-unknown=true and missing/null/empty=false, checking response and audit metadata. Preserve the current classifier; any policy change belongs in a separate decision. If the shared owner-helper projection is extended, deliberately update the existing QL-5 and real-server expected projection to add only `minor_status`; do not remove those assertions.

**R-D02 — Make the staging fixtures and authenticated actors unambiguous (P2; required before executing the plan).**

`docs/admin_portal/evidence/P01-A/P01-A_STAGING_SPECIMEN_PLAN.md:14–16,20,27–32` is not yet a complete execution contract:

- It applies “every secret field holds SENTINEL” to a list that includes `apg-fx-u-cust`, then calls for a customer login. A sentinel password hash is not a valid login credential; a sentinel string for `session_version` is not valid session state. Separate non-authenticating sentinel targets from authenticated platform/customer/Barn Admin actors. Explicitly identify controlled existing actors or define valid synthetic login actors; the proposed seed list does not include a Barn Admin. Never assign a customer fixture a platform role just to get a test through.
- The accepted fixture policy (`APG-00_FIXTURES.md:26–30`) requires `fixture_id`, `fixture_provenance`, `population: synthetic` and the interim `created_by_seed: apg_fixtures` marker on every shared-environment fixture row. The plan states only two markers for user rows, with no clear propagation to the barn, horse and ticket. Carry the full policy into the seed and cleanup contract. These labels do not establish that currently unimplemented metric exclusions work.
- Search matches IDs exactly and email/name by substring (`platform_assist.py:149–156`). `q=apg-fx` is not guaranteed to match the listed IDs. Pin a fixture name/email containing the term or use the complete target ID, and require a nonempty result containing the expected fixture ID. A clean empty response must not count as secret-exclusion evidence.
- Before apply, make the reviewed seed/capture script concrete: bind it to the named staging host/database; refuse collisions with existing IDs; attach a unique run identifier and all fixture markers; make cleanup operate only on the exact rows created by that run, including after a failed check. State which synthetic artifacts are removed and which audit evidence is retained. Verify sender behavior for these fixtures rather than treating an undeliverable address as proof that no send was attempted.

These are bounded test-preparation corrections. They do not require reopening the approved product scope or modifying the merged security fix.

**Authorization correction**

The staging plan's lines 5–9 describe all fixture writes and testing as beyond existing authority. The accepted P01-A packet explicitly lists “local and staging test runs” under Actions already authorized (`PACKET_P01-A_ADM-002.md:110–111`), and the accepted fixture policy permits synthetic seeding on staging. Remove the blanket assertion that the whole stage needs a fresh Founder go, unless an actual additional restriction is identified and cited. Prepare the bounded script and checks first. If a required controlled login is unavailable, or the Founder must perform MFA/unlock a vault, ask only for that concrete access assistance. Do not ask for secrets to be pasted into chat or treat elapsed time as approval. Codex remains the reviewer here; this report does not itself execute staging writes or grant production authority.

**What is resolved**

- N-P01A-01 now describes explicit account support fields instead of promising the whole user row.
- N-P01A-02 accurately records open-ended signup profile input, known top-level auth-secret storage, whole-profile retrieval and the limits of recursive scrubbing.
- F-P01A-1 has a named owner and packet, and is required before broader sensitive-read completion. Its response, audit and projection coverage is otherwise appropriately scoped.
- ADM-002 stays In progress, with packet acceptance and staging specimens outstanding. APG-01 is not passed by this record update.
- All 11 copied Codex review artifacts match both their checksum manifest and the original output bytes. The prior review is preserved.

**Small record corrections to make with the rework**

The HANDOFF still says staging is `b4ee8ef` in its baseline line, while the current-work line says P01-A is deployed. Label the original environment snapshot as historical and show the latest observed deployment separately. The ADM-002 test-status cell still says “staging specimen pending merge” despite the recorded merge, and the APG-01 register still says NOT_STARTED despite work underway. D-12 remains proposed in the canonical decision log even though the newer review record quotes merge approval and #399 has merged; reconcile the record by citing that source without inventing a new Founder decision. Keep D-01/D-01b/D-01c attached to their metric/account-dependent work when shortening the open-decision summary.

**Independent verification and current PR facts**

- Fourteen focused checks passed at stable predecessor `256b047`, using the repository conftest, Python 3.11, a unique local test database, disabled external-provider credentials/background senders and disabled dotenv loading. Four existing FastAPI lifecycle warnings appeared. The database was cleaned up. The two status-line edits in `d67a060` were reviewed directly; the 14-test result is not relabeled as a run on that newer head.
- PR #400 merged as `b7d39b10e5650a5d69654d133330b50313c4f509`; its tree is identical to reviewed `fbbed31`. GitHub Deploy run `38418556935` succeeded for Gate D app-development and skipped production. I verified the pipeline record, not authenticated live Assist behavior or current provider state.
- PR #399 merged as `67c341e2a49bb42592b1aaa273777c43be0e8917` at 15:12:47 UTC (10:12:47 a.m. Central). Its tree equals reviewed merge-update head `4f4e925`.
- PR #401 was open with squash auto-merge armed and GitHub approval still required when checked. CI completion alone does not resolve the review findings. Correct them and obtain Codex's delta review on the resulting head before approving the PR for merge. If auto-merge could execute before that review, the builder should disarm it until the corrections are reviewed.

No source, branch, PR setting, deployment or remote datastore was changed by this review. The companion prompt gives Claude the exact next work; the evidence JSON and local logs preserve the reviewed identities and execution limits.
