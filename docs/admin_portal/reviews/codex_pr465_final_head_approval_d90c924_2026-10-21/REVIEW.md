# PR #465 — final-head technical approval at d90c924

Review date: 21 October 2026 (America/Chicago). Reviewer: Codex.

**APPROVED at `d90c924c48faf093876d67dcb67953be921dcefe`.** No blocking code or integration finding was found in this narrow final-head review. This is a new exact-head verdict after checking the additional main changes; it is not an automatic carry of the approval at `c81f918`.

**Merge gate: waiting for CI.** At the final recorded snapshot, the backend known-failure non-regression gate is still running. The other five listed checks are successful. Keep auto-merge off until that required gate passes and the published head and main are rechecked unchanged. A CI completion alone does not require another code review if those identities remain unchanged; a failure must be investigated, and source/base changes require review of their delta.

## Identity verified

| Item | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/465 |
| Published head | `d90c924c48faf093876d67dcb67953be921dcefe` |
| Tree | `017bc009007d34fa96afb8b87e9fe86bb9f7f580` |
| First parent | `c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79`, previously approved |
| Second parent / current main | `fe478c8f5e28aeb392c297e2879c1f453cfd1598` |
| Independently computed merge tree | `017bc009007d34fa96afb8b87e9fe86bb9f7f580`, exact match |
| GitHub state | OPEN, BLOCKED while backend CI runs; auto-merge null; reviewDecision APPROVED |
| Existing GitHub approval | Recorded on this exact head; not merely on an earlier commit |

`git merge-tree --write-tree c81f918 fe478c8` produces the published tree without conflicts. The nine changed paths relative to `c81f918` are exactly the inherited main changes. There is no changed-path overlap with the P01-D change set. All previously reviewed P01-D files, admin-portal records and archived reviews remain byte-identical to `c81f918`.

The earlier preview `31de095` is deliberately not used as an identity shortcut: it combined `c81f918` with `4a70f76`. The four additional paths since that preview are the horse-transfer preview implementation/test and the care-history panel implementation/test from #475 and #474. They were inspected separately for integration with the privileged-session work.

The replaced merge `d8248dc5e61e16f0eb6b9d28e1207c2e0dc049e9` has the same parents and tree as `d90c924`; its source diff is empty. This verifies the content-equivalence claim. The reason for the author replacement and Vercel's team-author policy were not independently audited; successful Vercel status on the published head is observed separately.

## Additional main-side integration

The backend delta consists only of `backend/routes/horse_transfers.py` and its preview-authority test file. Both match main exactly. The route refreshes authentication through the correctly wired shared dependency and rechecks current source-owner/manager authority. A platform role alone does not confer preview access. This preserves P01-D's distinction between platform access and ordinary product authority. It introduces no session, epoch, MFA or step-up write. The bounded pre-disclosure recheck is not represented as an atomic disclosure lock.

The frontend's seven inherited files also match main exactly, while all ten P01-D frontend paths match the approved head. The additional CarePlanChangesPanel behavior uses the existing authority-bound editor adapter, request sequencing and captured-context checks; it changes history read-state handling rather than privileged-session policy. The dashboard and AppShell changes already assessed in the earlier preview are present without extra edits.

The R-465-M02 recovery-code correction, notification step-up gates, cancellation fix, epoch integration and recovery runbook are unchanged. Their previous review conclusions remain applicable through verified source identity.

## Independently measured checks

| Check | Result and boundary |
|---|---|
| Horse-transfer preview authority suite on this head | **57 passed**, no network or child-process attempts under the isolated launcher |
| Frontend integration on this head | **9 suites, 171 passed**, no failures or pending cases |
| Merge tree / parents / inherited paths | Exact equality; no changed-path overlap or manual-resolution delta |
| Prior `c81f918` approval pack | **30/30** resident checksums verified |
| Disposable source | Tracked-clean; no builder source changes |

Frontend selection: AppShell.aiEntry, AppShell.setupEntry, Dashboard.careReadState, both CarePlanChangesPanel suites, MfaCard, AdminLogin, AdminLayout.privilegedSession and AdminReauth.integration. Existing dependencies were used read-only, with synthetic API responses and a network-blocking preload. No package installation or source repair was necessary.

Backend tests execute the actual preview handler with controlled collections and a synthetic authentication seam. Source wiring and unchanged auth/epoch implementations were inspected separately. These runs do not establish real Mongo timing, the full JWT/HTTP dependency chain, durable audit persistence, live browser behavior or native-device acceptance. The builder's reported 86 backend and 306 frontend tests are not relabelled as reviewer execution. Full backend/component-suite and build evidence comes from GitHub's separate checks, with the backend gate still pending at the captured snapshot.

## CI and merge handoff

CI run: https://github.com/rianray2012-coder/EquineSync-V5/actions/runs/39708208411

- Successful: backend collection, frontend component tests, frontend build, Vercel, Vercel Preview Comments.
- In progress: backend known-failure non-regression gate, job `119593412037`. Its job snapshot shows the CI-runnable test step executing; no passing conclusion is inferred from that.
- GitHub already records an approval on `d90c924`; no duplicate approval is requested by this review.

After the remaining gate passes, recheck head `d90c924c48faf093876d67dcb67953be921dcefe`, base/current main `fe478c8f5e28aeb392c297e2879c1f453cfd1598`, required checks and applicable GitHub approval. Then follow the standing process using squash auto-merge pinned to the full reviewed SHA. Verify the actual squash-merge tree against `017bc009007d34fa96afb8b87e9fe86bb9f7f580` and record its SHA. If the source, base or main changes before that, identify the new delta rather than treating this verdict as approval of it.

No additional code or records edit is requested before merge. Store this pack, the prior approval pack and the carried build-record attribution with the next substantive records touch. No pack-only commit is requested.

This is technical approval only, not Founder acceptance of P01-D, ADM-003 completion, APG-01 closure, staging verification or production authorization. The reviewer did not post a GitHub approval, modify the branch, arm auto-merge, merge, or run against staging, production or providers.

The accompanying pack contains identity/CI snapshots, the main-side diffs, source comparisons, independent test logs/configuration and reproduction notes. All UTC snapshot times are retained; the review date above uses the user's local date.
