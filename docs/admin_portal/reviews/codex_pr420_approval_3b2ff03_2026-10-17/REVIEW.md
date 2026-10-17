# Codex final-head review: PR #420 at 3b2ff03 — APPROVED

17 October 2026, America/Chicago. Technical review only.

- PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/420
- **Approved head: `3b2ff03c14963f80d48e3d438d509074e1698cde`**
- Base: `a97a1c07018a88bad728a7d1f2ac6a7ad3f3e3b4`
- Delta: `f90678981fa43d7e9f7bde7a743207aa8a21e813..3b2ff03c14963f80d48e3d438d509074e1698cde`, one commit, no rebase.

**APPROVED at the exact head above. No blocking findings remain within the reviewed P01-E implementation scope. R-420-D11 is resolved.** This approval incorporates the prior reviews and verifies the final editor correction and preservation checks. It is not Founder packet acceptance or ADM-005 completion.

## R-420-D11 resolution

The editor proof-to-receipt path now preserves the exact audit action ID and unknown verification when the outcome row is absent or unreadable. The completed-receipt refresh only settles verification when that exact row is found. The original command can carry its own verified result onto a concurrently completed receipt, conditioned on the same action ID and still-unknown status, without changing the domain action or unrelated receipt fields.

Relevant implementation: `backend/core/admin_editor_commands.py:116–122`; `backend/core/editor_commands.py:109–120` and `:188–200`; unknown-status wording in `frontend/src/hooks/useRegisteredEditor.js:79–94`.

Independent real-router probes used real local Mongo for the domain rows, effect proofs and editor receipts, with a synthetic audit store controlling insertion timing:

| Schedule | Verified behavior |
|---|---|
| Original failure: concurrent receipt GET while the successful outcome insert is paused | GET and stored receipt remain unknown under the exact ID. After the insert succeeds, original POST, subsequent GET and same-ID replay return true/success. One effect proof and one outcome row; no summary-write failure injected. |
| Initially unreadable, then readable while the outcome remains absent | Verification stays unknown across both reads; it subsequently converges to the exact persisted outcome. |
| Actual outcome-write failure after a concurrent GET completed the receipt | The command's explicit false result reaches the matching unknown receipt. A later reconstruction from proof alone stays unknown/re-readable because that proof cannot establish the failed write. |
| Outcome stored but acknowledgement lost; a GET verifies it before the command attempts its false update | The conditional update matches zero rows. The original POST, later GET and replay preserve the already-verified true result. |

All checked POST/GET/replay responses in these four schedules were HTTP 200. Three reviewer tests passed; their three disposable Mongo databases were removed and independently confirmed absent. Evidence is in `evidence/editor/`.

Two additional generic editor-engine fault probes exercised failures before and after the new carry-over write commits. The original POST returns 500 for those storage exceptions, while later GET and same-ID replay recover the exact audit result and execute the domain action only once. Other receipt fields remain preserved. This is a bounded recovery limitation, not a false successful acknowledgement or duplicate action. Evidence is in `evidence/audit/`.

The UI's unknown notice now covers pending/unverified audit evidence as well as an unreadable store. It continues to distinguish explicit false, unknown, uncertain outcome and no audit fields. AD-26 still pins the explicit saved-failure case; its proof-only absence assertion now correctly expects unknown. AD-43 exercises both original timing schedules.

## Preservation and independent checks

| Check | Result |
|---|---|
| Focused backend, 25 modules | **536 passed, zero skipped**, 117.06 seconds. Includes all **47 P01-E tests**, editor recovery, manual-payment rejection, input recovery, money routes, role isolation and document guards. Both isolated-Mongo variables were supplied. |
| Additional preservation tests | **8 passed, zero skipped**, covering ownership/ledger predicates on real Mongo, audit-context/cancellation isolation, route inventory, readback distinctions and receipt scrubbing. |
| Independent real admin-editor probes | **3 passed**, covering the four schedules above. |
| Additional generic editor-engine fault probes | **2 schedules passed**; original storage-error responses remain recoverable without another effect. |
| Targeted frontend | **5 suites / 54 tests passed**: registered-editor behavior and audit reporting, finance editor, admin-layout audit degradation, and ProfileMenu. |
| Branding | **14 tests passed**; **737 active source files, zero violations**. |
| Stored previous review pack | **63/63 checksums**, **64 members**, exact membership and bytes compared with the resident original pack. The cloud-backed output ZIP was not rehydrated. |
| Source and records | One commit on exact `f906789`; authored snapshot files match Git; only ADM-005's expected three backlog cells change. |
| Authored whitespace | Clean with CRLF allowance and preserved review archives excluded. |
| GitHub checks | Four CI checks and two Vercel entries successful on the exact reviewed head; auto-merge off. |

The money-operation implementation files `admin_billing_actions.py`, `operations.py` and `audit.py` are byte-identical to the approved correction content at `f906789`; the earlier money D08 fix remains intact and its regression cases pass. The classification policy is unchanged. #435's manual-payment rejection/no-effect handler, rejected receipt behavior, source-review requirement and hook safeguards are preserved, with overlapping tests passing.

Local Mongo was version 8.3.4. Tests used synthetic providers, isolated loopback databases, nonfunctional or empty provider credentials and disabled background loops. Cleanup evidence is retained. No production audit persistence, provider transaction or staging behavior is inferred from these tests.

The builder reports a full backend run of 3569 passed / 0 failed / 325 skipped and a whole frontend run with 1199 passed / 1 failed, with ProfileMenu passing separately. Those full runs were not rerun by Codex. The named ProfileMenu file passes in this review's 54-test batch; that does not independently prove the cause of the builder's whole-suite failure. Current-head CI is successful, but the earlier local whole-suite result must remain recorded as measured. No fresh local production build is claimed.

## Nonblocking records note — N-420-D6-01

At the next substantive records touch:

- Update the packet's stale acceptance-heading count at `PACKET_P01-E_ADM-005.md:387` from 35 to the current 47 cases.
- Mark the old build-record statement that all four frontend files were byte-identical to `b7d1026` as historical. It no longer describes the current hook/rebase/text changes. Preserve the old measured build result and report newer validation separately.

These do not require another commit before merging this approved head. Store this approval pack with the next substantive records update rather than making a pack-only commit.

## Merge and acceptance boundaries

This technical approval applies only to `3b2ff03c14963f80d48e3d438d509074e1698cde` on the stated base. Follow the existing Founder/GitHub approval process: recheck the full SHA and required checks, pin any squash auto-merge operation to that full SHA, and verify the actual merged tree equals the approved head. A changed or rebased head needs a new review; approval does not carry automatically. #419 remains a separate PR.

No builder source edits, commits, GitHub review submission/approval, merge arming, deployment, staging action or provider transaction were performed by this review.

**Still separate:** Founder acceptance of P01-E; ADM-005 completion with 77 unresolved route classifications; APG-01 closure; D-02/D-05/D-01c; staging verification and production authorization. Technical approval closes the reviewed code findings, not those decisions or gates.
