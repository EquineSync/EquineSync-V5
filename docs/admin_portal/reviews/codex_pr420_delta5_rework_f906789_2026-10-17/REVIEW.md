# Codex review: PR #420 at f906789 — REWORK

17 October 2026, America/Chicago. Technical review only.

- PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/420
- Reviewed head: `f90678981fa43d7e9f7bde7a743207aa8a21e813`
- Base: `a97a1c07018a88bad728a7d1f2ac6a7ad3f3e3b4`
- Current correction: `c9be95d..f906789`, equivalent to the pre-second-rebase delta `09fe0a6..0440521`.

**REWORK: one P2 finding, R-420-D11, in the editor receipt path. R-420-D08 is resolved for money-operation receipts.** The builder correctly disclosed the editor concern; independent reproduction establishes that it belongs in this packet. Keep auto-merge off. This correction needs no new Founder policy decision.

## Blocking finding

### R-420-D11 — P2: editor recovery permanently caches temporary audit-row absence

Primary location: `backend/core/admin_editor_commands.py:113–117`. Related refresh path: `backend/core/editor_commands.py:113–119`; receipt completion at `:107` and the command's final pending-only update explain the race.

The editor adapter copies `audit.outcome_status(...)` directly into a completed receipt recovered from the domain proof. An absent outcome row becomes `false`. A subsequent receipt check revisits only `null`, so this temporary absence becomes permanent. The refresh path has the same conversion when an unknown result becomes readable before the row exists.

I reproduced two schedules through the real admin editor routes with a real local Mongo domain/receipt database and an in-process audit store. The action was `admin_user_action_editor/suspend`:

1. Start the command and let the suspension and its atomic domain proof save. Pause only the audit outcome insertion; the editor receipt is still pending.
2. GET the receipt. Recovery sees the proof, reads the exact audit ID while its outcome row is absent, and stores the receipt as completed with `audit_outcome_recorded: false`.
3. Release the outcome insertion. It succeeds and records one successful outcome under the same ID. No summary-write failure is injected.
4. The original POST cannot replace the receipt because its final update requires `state: pending`. It returns the already-completed false receipt. Later GET and same-ID replay also return false, without another audit-store read.

The second schedule first makes the audit store unreadable, yielding a completed receipt with `null`; then it makes the store readable while the outcome insertion is still paused. `editor_commands.recover` changes null to false, and the same permanent error follows.

| Observation | Both schedules |
|---|---|
| Original POST / concurrent GET / later GET / replay | HTTP 200 |
| Domain effect | Target suspended; one atomic effect proof |
| Audit evidence after release | One successful outcome, exact same action ID |
| Stored and returned receipt afterward | `audit_outcome_recorded: false` |
| Subsequent audit reads | Zero |
| Failed summary write required | No |

**Why this belongs in P01-E:** compared with base `a97a1c0`, the proof's audit ID, the adapter's outcome-status propagation, and the completed-receipt audit refresh are all additions made by this PR. The editor framework came from #406, but this false audit assertion is not an unchanged inherited behavior. P01-E explicitly adds truthful audit acknowledgements for the suspension/disable aliases; recording the defect as a limit does not satisfy that contract.

**Required correction:** apply the absent-versus-confirmed distinction to both the proof-to-receipt path and the completed-receipt refresh. A read that finds no outcome row must remain unknown/re-readable, while an explicit outcome-write failure carried by the action's saved summary must retain its meaning. Once the exact outcome row arrives, GET and replay must converge to the stored evidence without executing the domain action again. Preserve request/action identity and #435's rejected/no-effect receipt behavior. Do not use a domain-completed state as proof that the audit write has finished.

Add regression coverage for both schedules, including the original POST after a concurrent GET, later GET/replay, one domain proof, and one outcome row. Preserve AD-26's explicit saved failure case; adjust its proof-only absence expectation so it does not claim knowledge the proof lacks. Make the unknown-audit UI wording cover unverified/pending evidence as well as an unreadable store; its current text attributes every null to a read failure.

Evidence: `evidence/editor/test_editor_inflight_outcome.py`, `editor_probe_results.jsonl`, `editor_probe_pytest.txt`, and `editor_vs_base.patch`. Both reproductions ran in one disposable local Mongo database, independently verified removed. No provider request or live customer action occurred.

## Resolved and preserved

| Item | Result at this head |
|---|---|
| R-420-D08, money-operation early GET | **Resolved.** Both original-attempt and reconciliation schedules remain unknown while the outcome insert is paused, then recover to true after it persists despite a lost final summary save. Replay carries the corrected status. |
| Earlier D08 identity/history races | Preserved. Previous action IDs stay in history; exact-ID/version fences prevent an older GET from overwriting a later summary. Lost outcome plus lost summary now remains unknown rather than guessed false. |
| Confirmed audit-loss status | Preserved. A false status explicitly saved from the action handle remains false and is not treated as a missing declaration. |
| GET repair-write failures | Before-commit and after-commit failures return the observed true audit status and remain recoverable. With a concurrent ownership change, the response may be an older consistent snapshot; it does not overwrite the newer summary, and the next GET shows the new state. No blocker found in that bounded behavior. |
| Prior currency, evidence, ownership, receipt and branding corrections | Preserved by source identity and focused regression checks. |
| N-420-D4-01 | Resolved. The maintained record now identifies 57 checksummed files plus the manifest; archived original bytes remain intact. |

## Independent verification

| Check | Result |
|---|---|
| Focused backend, 25 modules | **534 passed, 1 skipped** in 110.90 seconds, including all **46 P01-E tests** and the overlapping manual-payment/editor suites. |
| Initially skipped input-recovery Mongo case | Rerun with its explicit isolated-loopback variable: **1 passed**. Thus all 535 cases selected for that batch were exercised successfully across the two runs. |
| Additional preservation checks | **8 passed**, including real-Mongo ownership/ledger checks, context/cancellation isolation, route classification and receipt scrubbing. |
| Money audit readback probes | **10 routed schedules passed**, covering the correction, prior identity races, explicit loss and repair-write exceptions. |
| Editor defect reproduction | **Two schedules reproduced** in one reviewer probe test; one domain proof and one successful audit outcome each. These assertions demonstrate the defect, not correct product behavior. |
| Targeted frontend | **4 suites / 39 tests passed**: registered-editor behavior, registered-editor audit reporting, finance editor, and admin-layout degraded audit. |
| Branding | **14 tests passed**; **737 active files, zero violations**. |
| Archived prior pack | **57/57 checksums**, **58 members**, exact content/membership match with the resident original pack. No cloud-backed ZIP rehydration claimed. |
| Authored whitespace | Clean with CRLF allowance, excluding preserved historical review archives. |
| GitHub at verification | Head/base unchanged; auto-merge off; four CI checks and two Vercel entries successful. |

Local Mongo version was 8.3.4. Primary test databases and the separate editor-probe database were removed; cleanup evidence is retained. Provider credentials were empty or synthetic nonfunctional placeholders, background loops were disabled, and provider behavior was mocked. The live GitHub statuses are separate evidence from local test execution.

The builder's full backend result remains **builder-reported**: 3567 passed, 1 failed, 325 skipped, with an OutOfDiskSpace exception cited. I did not rerun that entire suite or independently read its original failing output. The named onboarding test passes in this review's batch. Current local storage was limited, so the focused run provides evidence without turning the earlier full run into a green result. The complete frontend suite/build were not rerun locally; targeted overlap tests and current-head CI passed.

## Rebase review

Both claimed rebase identities check out. The #435 rebase has matching stable patches outside the deliberately reconciled hook; inspection of that hook retains both `auditNotice` and the `baseVersion === REVIEW_REQUIRED` guard. The backend manual-payment exception, its precise no-effect proof, and rejected receipts are preserved. The second rebase has identical full binary patches (`fd0b28a..0440521` and `a97a1c0..f906789`), stable patch ID `5341a382…`; #437 changes 53 files and overlaps none of the branch's files. Only ADM-005's expected backlog fields change in this correction.

The maintained fourth-round record describes the first rebase to `fd0b28a`; the handoff describes the later rebase to `a97a1c0`. Record the final base with the next substantive fix, not in a standalone records-only commit. Return the corrected final head for review; no approval carries from this review to another SHA. If main moves first, include the new rebase and overlap checks.

## Boundaries

No builder source edits, commits, GitHub approvals/reviews, merge arming, deployment, staging actions or provider transactions were performed. This is not Founder acceptance of P01-E, ADM-005 completion (77 unresolved classifications), APG-01 closure, D-02/D-05/D-01c resolution, staging verification or production authorization.
