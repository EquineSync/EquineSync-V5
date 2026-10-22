# PR #465 — Codex delta review at c81f918

Review date: 21 October 2026 (America/Chicago). Reviewer: Codex.

**APPROVED for the technical content at `c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79`. R-465-M02 is resolved; no blocking code finding remains from this review chain.**

**Merge integration remains pending.** Main advanced during review through #476, from `894b2b5` to `4a70f76`. GitHub now reports this PR **BEHIND**. Keep auto-merge off, integrate current main, and return the resulting head and fresh CI for a narrow final-head check. This approval does not automatically transfer to another commit. No further code repair is requested by this review.

| Identity | Verified value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/465 |
| Reviewed head | `c81f9186a1fd7a1bb5c3a1db2c6460ef49aded79` |
| Parent / previous REWORK | `3a6fdd83db6c1dc2705bbb929cb3451a2e45c82a` |
| Reviewed tree | `fd6351c2a25d1a0963116e396e47e098fac550f6` |
| Incorporated main | `894b2b5d9ddf96868b79d2b60a7b58eabcef3e07` |
| Current main at final snapshot | `4a70f76f3213896b46edbf83c5fc5de0ed095c62` |
| GitHub | OPEN, BEHIND, REVIEW_REQUIRED; auto-merge null |
| Current-head checks | All six listed checks successful: backend collection, backend known-failure gate, frontend component tests, frontend build, Vercel, Vercel Preview Comments |

## Remaining finding: resolved

The route now keeps a claimed recovery code spent after a generic storage error unless the write is positively observed with its exact timestamp. A missing row, old timestamp, different timestamp or failed read-back yields 503 with an uncertainty warning; none restores the code. This closes both prior counterexamples: a write completing after the negative snapshot and a landed timestamp replaced before read-back.

The restoration branch at `backend/routes/auth.py:984–992` handles an `HTTPException` from `record_step_up`. Its actual call graph at this head has two such sources: `enforce` refuses before the update, or `_refuse` runs after the acknowledged update matches no open row (`backend/core/privileged_session.py:464–475`). There is no application-generated HTTP refusal after a successfully matched update. Storage transport exceptions take the conservative unknown-outcome branch. This conclusion is specific to the current call graph; it is not a general rule that any HTTP exception proves a write did not occur.

The reconciliation branch at `backend/routes/auth.py:993–1004` retains the code for both false and unknown read-back results. `step_up_landed` now documents that false means only “not observed at this instant.” The rewritten PD-28 and maintained packet descriptions reflect that distinction.

| Independent fault case | Observed result |
|---|---|
| Write landed, acknowledgement lost | 200; code stays spent; session B rejects reuse with 401 |
| Transport exception with no visible write | 503 unknown; code stays spent; B rejects reuse |
| Read-back fails | 503 unknown with `read_back: failed`; code stays spent |
| Write completes after negative read-back | Initial 503; later A has the proof; B rejects the same code |
| Landed timestamp replaced before read-back | 503 unknown; A remains stepped up; B rejects the same code |
| Row not visible after transport exception | 503 unknown; code stays spent |
| Acknowledged zero-match update | 403; code restored; A has no grant; B can use it for one grant |
| Gate refuses before update | 403; zero step-up writes; code restored; only B can gain a grant |
| Acknowledged refusal after factor replacement | Old code is not restored; refusal names the failed restoration; old session remains denied |

The same delayed-write and superseded-timestamp safety assertions fail against unchanged parent `3a6fdd8` (two expected failures). They therefore distinguish this fix from the defective behavior. These probes exercise the production endpoint body and core functions against controlled collections; they are not real Mongo wire-timing tests or full HTTP dependency-chain tests. Audit assertions inspect calls to the audit writer, not durable persistence.

## Verification and preserved scope

- **90 current-head backend checks passed:** nine independent fault cases plus 81 reset/session/guard checks. One subprocess-using CLI guard was deliberately deselected. Network and child-process fences recorded no attempts.
- The earlier M01 notification gates, M03 frontend cancellation fix and N-M01…M03 resolutions remain unchanged. The entire frontend tree, notification implementation files, MFA claim/restore helpers, epoch/reset implementations and runbook are byte-identical to `3a6fdd8`.
- The prior review archive verifies **31/31** top-level checksums. All 32 stored files, including its manifest, match the resident prior review directory byte-for-byte. Nested manifests also verify. The build-record checksum verifies **1/1**.
- The prior delivered ZIP is an iCloud placeholder; no successful rehydration or ZIP comparison is claimed. Stored member checksums and resident member equality establish the archive check performed here.
- Authored whitespace checks pass; disposable source remains tracked-clean. No builder files were modified.
- GitHub CI success is recorded separately from local tests; this review did not rerun the complete live-Mongo P01-D suite, full backend suite or production build locally.

## Main advance and bounded integration evidence

Main's #476 changes five frontend files: dashboard care state and display, its regression suite, and two AppShell search-test suites. There is no changed-path overlap with this PR. A read-only merge preview is conflict-free:

```text
git merge-tree --write-tree c81f918 4a70f76
31de09553d83301a7e7ca4eea0bbe329deb09887
```

That tree differs from `c81f918` only by those five main-side files. The backend and records are identical to the reviewed head. Exporting the preview frontend and running the three main-side suites with MfaCard, AdminLogin, AdminLayout and AdminReauth produced **144 passing tests in seven suites**. The first two attempts exposed missing alias/CSS mappings in the reviewer's isolated Jest configuration; after correcting that configuration, every selected suite passed. Source files were unchanged; the setup logs are retained separately.

This preview is local evidence, not the published PR head or fresh CI. To finish without restarting the review, return the updated commit, base, tree and current checks. If its tree equals the preview above and main still equals `4a70f76`, the remaining review can be an identity/CI check. Identify any additional records or runtime edits separately. Further main movement requires assessing that new delta.

## Records and next steps

The packet withdraws the earlier false “negative read-back means non-grant” claim. The handoff still correctly says review pending. At the next substantive records touch, attribute the build record's “narrowed and closed” heading to this approval and exact head; no standalone cleanup commit is requested. Store this pack with the next substantive records update, preserving its bytes.

The builder should keep auto-merge off through the current-main update and final-head review. After that review, follow the existing exact-SHA checks and Founder GitHub approval process. This reviewer did not post an approval, change branch settings, arm auto-merge or merge anything.

This technical approval is not Founder acceptance of P01-D, completion of ADM-003, APG-01 closure, staging verification or production authorization. No live provider, staging or production action was taken.

Evidence and reproduction materials are in the accompanying checksummed pack: auth fault probes, parent counterfactual, reset regressions, source/archive identity checks, CI snapshots and integration-preview Jest configuration/results. Detailed limitations and harness-development logs are retained.
