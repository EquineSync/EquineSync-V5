# Codex review: P01-A and APG-00 closure — 13 October 2026

**Recommendation: READY_FOR_FOUNDER_MERGE_DECISION for PR #400. No blocking introduced defect found.** This is technical acceptance of the reviewed code, not full P01-A acceptance: its required staging evidence is still pending. ADM-002 remains In progress and APG-01 remains open.

PR #399's N-01/N-02 corrections and APG-00 closure records are internally consistent. The record attributes D-11/D-13 approval to the Founder in the Claude Code session; I verified that record, not the original message in that other session. This review neither invents new acceptance nor reopens the recorded decision. Neither design acceptance nor this code review grants merge, production promotion or deployment authority.

| Review identity | Exact revision |
|---|---|
| Source baseline / PR base | `b4ee8ef212037ed97bfa741d1f0578bac00e7444` |
| P01-A code | `a17054eb5d8de910dc829673ba9d214268973406` |
| [PR #400](https://github.com/rianray2012-coder/EquineSync-V5/pull/400), including evidence | `fbbed3193b294139af6ff78e2719957ee29e4fdb` |
| [PR #399](https://github.com/rianray2012-coder/EquineSync-V5/pull/399), closure and current records | `15cd5b0eef4c95fb9862cabe348ac6bfb8849464` |

Both worktrees were clean at review completion. The P01-A evidence commit changes documentation only. All four changed PR #400 files were reviewed, with supporting helpers, routes, frontend consumers and the approved packet. No repository files were edited, and no GitHub review, comment, merge or deployment was submitted.

**What passed review**

- All four direct Assist user reads now send explicit inclusion projections: search (`backend/core/platform_assist.py:154`), account (`:194`), horse trainer (`:246`) and facility members (`:279`). The existing owner helper (`backend/core/horse_ledger_grants.py:579`) stays projected and unchanged. No additional user-document read was found in the ledger composition helper.
- The projections exclude the shared authentication-secret fields before retrieval. The import-time allowlist check and recursive response scrub supply separate protections. This establishes SR-01 for the reviewed user queries and current authentication-field schema; it is not a repository-wide secret audit.
- Search fields, account joins, member/minor fields and the required response envelopes remain available. The frontend displays the remaining account/barn/subscription objects as JSON; no programmatic dependency on a removed field was found (`frontend/src/pages/admin/AdminAssist.jsx:90–146`). Phone and legacy billing/suspension details are a disclosed visibility reduction, not a demonstrated broken action. A real Founder walkthrough can still reveal an operational need; add only justified safe fields if it does.
- The subscription projection preserves all six inputs read by `subscription_provider()` (`backend/core/store_subscriptions.py:251–265`), including the fields used by legacy Stripe/Apple inference. Store-management routing remains intact.
- The builder's capture file records the code SHA and matches the current projection lists across 18 fake/server captured reads. It contains selected command fields and computed response checks, rather than complete wire transcripts. The independent real-Mongo test below supplies additional verification.

**Independent execution**

| Check | Result | Meaning |
|---|---|---|
| P01-A, existing Assist, admin/identity/role regressions and document guards, 11 modules | **139 passed; 23 live-only deselected** | Includes the builder's 132-test selection plus seven document/source checks. The 11 new P01-A cases include an actual local MongoDB command listener and projected result check. |
| Reviewer mutation: restore account/member whole-row reads in memory | **3 expected failures; 8 passes** | QL-2, QL-4 and the real-server projection test fail. Both response-only cases still pass, proving they cannot substitute for query-level assertions. |
| APG-00 focused modules at `15cd5b0` | **14 passed** | Verifies current records/guards and mixed local checks; does not verify deployed behavior. |
| GitHub PR checks | **Six successful checks on each reviewed head** | CI status observed via GitHub; not represented as an independently rerun full repository suite. |

Runs used Python 3.11, the repository's normal conftest, explicit non-production settings, disabled environment-file loading and background senders, empty external-provider credentials, and local MongoDB with unique reviewer-owned databases. Those databases were cleaned up. Live tests pointed at an unused loopback port and were deselected by the repository's live allowlist. Four existing FastAPI lifecycle deprecation warnings appeared per run. The mutation was an in-memory module reload in its own process; it never edited the builder's source. Raw logs, JUnit results and the runner/mutation source accompany this report. To reproduce, place the supplied runner and mutation module together under the runner's WORK directory, using their original basenames `run_checks.py` and `mutate_assist.py`; adjust its explicit paths for another machine.

**Remaining work and nonblocking notes**

1. **Required before ADM-002 completion: staging proof.** `PACKET_P01-A_ADM-002.md:34–38` calls for a redacted specimen from search, account, horse and facility views. After a separately authorized merge/deploy to the existing staging flow, pin the deployed SHA and API origin, use controlled synthetic users/horse/facility and a permitted operator, confirm required fields and absent sentinels, and record customer/Barn Admin denial plus missing-reason behavior. Do not place actual authentication material in evidence. These specimens complement local query proof; they do not independently prove the database projection. Keep ADM-002 In progress until its required evidence and acceptance are recorded. Staging's main-branch dependency is not a reason to withhold this pre-merge code recommendation.
2. **F-P01A-1: track a separate minor-owner fix.** The unchanged owner helper omits `minor_status`; `horse_view` consequently reports false for a minor owner. The value controls both the UI warning and the audit classification (`backend/routes/admin_portal/assist.py:64–65`), so the defect is not just visual. It predates P01-A and the packet explicitly preserves that helper. Assign a focused follow-up with a projected minor owner, response flag, captured audit flag, adult control and no-secret regression cases. Address it before claiming the broader sensitive-read workflow is complete.
3. **N-P01A-01: update stale product documentation.** `docs/EQUINESYNC_ADMIN.md:35` still promises “the whole user row.” Describe the explicit support-field projection instead. No expansion of the new allowlist is needed to make that old wording true.
4. **N-P01A-02: finish the profile-writer evidence note.** The approved packet expressly permits `profile` but asks the builder to record its keys/writers. The handoff does not supply that inventory. Current signup writes it at `backend/routes/auth.py:586` through `signup_requirements.stored_profile()` (`:182–203`), with profile-type extras; the regression fixture uses `profile.notes`. `normalize_profile()` copies arbitrary supplied keys, so profile is not a closed schema. Record that limitation and the current top-level authentication-secret schema; do not claim every possible nested sensitive value is excluded at query time. Recursive scrubbing remains the protection for known secret keys nested inside allowed objects. This is an evidence/documentation note, not a newly introduced vulnerability or demand to broaden P01-A.

Durable audit storage, privileged MFA, requester/ticket linkage and revised Assist access roles remain assigned to their other packets. Their absence is not concealed by these test results.

**APG-00 record validation**

N-01 correctly describes 52,488 cents as applying the current helper's rounding to the proposed cohort. N-02 correctly distinguishes local checks from deployed runtime evidence. D-11/D-13 closure at `df60d8c` is scoped to the corrected design and browser-only admin acceptance. Native build identities remain unknown; native access is not declared disabled or verified.

The accepted 29-file design set at `98d27c3` recomputes to `2d43687c8209cf22de4cc338e451d1e4a1a220e574ee9abf514f02c46bd15f2d`; the closure set at `df60d8c` matches `4992ab96af81384e0fae421279ef6b05f4634f03b030e6e46bbf0e630a3db393`. Current `15cd5b0` has 30 files, set `cd3b30cf872fdfb64378b339ec9c31e8bc8eebb79a4133758e57c8e11cfb3c54`. The original pack and both stored Codex review manifests verify 5/5, 5/5 and 4/4 respectively; the nine copied review deliverables match their originals. The working records retain 52 tasks, 10 gates and 100 route-matrix rows. ADM-002 remains In progress with staging pending.

At the final GitHub check, #399 was open, APPROVED and CLEAN; #400 was open, REVIEW_REQUIRED and BLOCKED. The #399 approval was on the reviewed head. Do not repeat the older handoff's claim that #399 still needs a GitHub approval. That observed platform approval does not itself establish a new Founder merge instruction. This Codex report is a technical review artifact, not a GitHub human approval.

The next concrete step is the Founder's merge decision for the prepared PRs, followed by the required staging evidence under the existing authorized release flow. Any changed code/head needs an appropriate delta review. No production repair or full APG-01 passage is claimed here.
