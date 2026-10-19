# Codex review: PR #420 at e0fa08c — REWORK

16 October 2026 (America/Chicago). Technical review only.

- PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/420
- Reviewed head: `e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a`
- Reviewed base: `799ad7ee747024ecc43840abfb7991921e7324f1`
- Correction delta: `3bdaec1..e0fa08c`; `3bdaec1` is the rebased version of the previously reviewed `8e12688`.

**REWORK: one P2 correction remains, R-420-D08, narrowed to a receipt read during an unfinished audit write.** The currency correction, exact audit identities across successive reconciliations, fenced repairs, branding correction, and HTTP audit-status note pass independent checks. Keep auto-merge off. No new Founder policy decision is required for this correction.

## Blocking finding

### R-420-D08 — P2: do not permanently cache an audit row's temporary absence

Location: `backend/routes/admin_billing_actions.py:752–762`, especially the conversion and persistence at lines 755–762. `audit.outcome_status` reports `false` when no outcome row is visible; the GET then persists it. Future GETs only revisit `null`, so they never revisit that negative observation.

The new exact-ID declarations are written before the action or reconciliation finishes. That makes a receipt readable while its outcome audit row is still being written. I reproduced this schedule through the real router, separately for `audit` and `reconcile_audit`:

1. Pause the outcome insert after the exact audit identity has been declared with verification `null`.
2. GET the operation. It sees no outcome row yet and durably changes verification to `false`.
3. Allow the outcome insert to complete successfully, but fail the final operation-summary write, which this implementation deliberately tolerates.
4. The action's direct response correctly says `audit_outcome_recorded: true`, and the exact outcome row exists in the audit store. Two later GETs and a same-ID replay still say `false`; neither GET makes another audit-store read.

| Schedule | Operation state during early GET | Outcome eventually persisted | Later GET/replay | Provider creates |
|---|---|---|---|---|
| Original credit attempt | `intent` | Yes, exact declared ID | `false`, permanently cached | 1 |
| Credit reconciliation | `succeeded` | Yes, exact declared ID | `false`, permanently cached | 1 |

This is a persistent false audit receipt, not duplicate money movement or substitution of an earlier action ID. The reconciliation case is important: `finish_reconcile` writes `succeeded` before the audit context exits. Merely skipping GET repair for `intent` or `reconciling` would not fix both cases.

**Required correction:** distinguish a confirmed final write outcome from a row that is merely absent at read time. An absence-only GET must remain unknown or remain eligible for a later exact-ID read; it must not become an irreversible final negative while the outcome can still arrive. Preserve the declared-ID and lease-version fences. Cover both schedules, a failed final summary write, eventual convergence to the real persisted audit row, and one provider effect. Preserve truthful reporting of a confirmed lost outcome. Update AD-39/AD-41 expectations as needed to distinguish those facts.

Evidence: `evidence/audit/repro_inflight_get_caches_false.py`, its JSON results and stderr. The reproduction uses an in-process acknowledged audit-store fake with controlled pauses/failures and an offline provider fake; it does not establish a staging incident.

## Dispositions

| Item | Result at this head |
|---|---|
| R-420-D03, pinned credit currency | **Resolved.** USD binding survives intent-audit failure and a later EUR subscription value. Direct, inventory and cached evidence must match the pinned currency; missing currency is insufficient. |
| R-420-D08, previous three schedules | **Resolved within those schedules.** A prior reconciliation remains history; its acknowledged audit cannot stand in for the next one; a paused GET cannot overwrite a later summary. One new timing case above keeps D08 open. |
| R-420-D10, brand exception | **Resolved.** All five display/single-segment fixtures are flagged, while legitimate multi-segment static and dynamic machine keys pass. |
| N-420-D3-01, HTTP audit statuses | **Resolved.** Pending, failed and uncertain direct replies record 202, 409 and 502 respectively. |
| N-420-D3-02, head/severity wording | Current handoff names one full head; maintained build-record severity quotations are corrected. An external earlier handoff edited in place is not treated as newly verified historical evidence. |
| Prior D01/D02/D04/D05/D06/D07/D09 | No regression found in the focused checks. Ownership fencing, provider-result validation, pinned refund target, refund-total race, JSON-safe receipts, secret/free-text exclusion and route classifications remain covered. The four frontend files are byte-identical to the previously reviewed implementation at `b7d1026`. |

## Independent verification

| Check | Result |
|---|---|
| Focused backend batch, 23 modules | **447 passed, zero skipped**, including all 45 P01-E tests and the complete barn-platform-fee module. Local Mongo 8.3.4; primary isolated database removed and verified. |
| Additional ownership/context/receipt preservation checks | **8 passed, zero skipped**. Includes three real-Mongo ownership/ledger cases, cancellation/context isolation, readback distinctions, route inventory, and scrubbed receipts/replay. |
| Independent money-route probes | **11 passed, zero skipped**. Includes pinned currency, direct/cached evidence, HTTP audit statuses, real-Mongo concurrent refunds and normal credit receipt/replay. Two disposable databases verified removed. |
| D08 original schedules | Both repeated-reconciliation variants and the delayed-GET race pass. Narrow real-Mongo identity/CAS evidence is included separately. |
| D08 additional timing schedules | Reproduced the defect for both original attempt and reconciliation; each performs one synthetic provider create. |
| Branding | **14 tests pass**; current scan: **734 active source files, zero violations**; five independent previously-hidden bad-copy fixtures are now rejected. |
| Rebase identity | Full binary patches `5612d7e..839c318` and `799ad7e..e0fa08c` are byte-identical; stable patch ID `2658dff7780cde6edf225663e9d80799770125ed`. |
| Stored prior review pack | **57/57 checksums**; all **58 files** byte-identical to the resident original pack, no missing or extra members. The original cloud-backed output ZIP was not rehydrated this turn. |
| Authored whitespace | Clean with CRLF allowance and historical review archives excluded. Archived evidence bytes remain preserved. |
| GitHub checks on reviewed head | Four CI checks and both Vercel entries are successful. This is distinct from the local checks above. |

The full backend suite was not rerun by Codex. The builder reports 3475 passed, 1 failed, 309 skipped. The named failing barn-platform-fee test passes in this review's broader 447-test batch with background loops disabled. Its unchanged source, global audit monkeypatch and retention-loop behavior support the proposed interference explanation, but I did not independently examine the original failing run's captured output. Do not call that full run green or its cause proven. The whole frontend suite/build were not rerun locally: the four PR frontend files are unchanged and the current-head CI entries pass.

## Record note and current merge prerequisite

**N-420-D4-01, nonblocking:** the handoff's pack-count explanation is wrong. `evidence/actions/.pytest_cache/README.md` is included in the 57 checksum entries. The 58th member is `SHA256SUMS` itself. There is no unchecksummed stray member and no pack integrity failure. Correct the explanation with the substantive fix; preserve the archived original bytes.

During review, `main` advanced to `fd0b28a3dfa65c2eaadff014c5c7853c70769c04` through #435. GitHub reports #420 as conflicting (`DIRTY`), auto-merge remains off, and #419 is still open. #435 overlaps this PR in `backend/core/editor_commands.py`, `backend/tests/test_refund_void_credit_authority.py`, and `frontend/src/hooks/useRegisteredEditor.js`. The prior rebase proof is valid for the reviewed base, not the new merge result. After the correction, reconcile against current main, preserve both sets of behavior, rerun checks appropriate to the overlapping backend/editor/frontend changes, and return the final head for review. No approval carries to a new head.

## Boundaries

No builder source changes, commits, GitHub reviews/approvals, merge arming, staging actions or provider transactions were performed. Tests used isolated local databases and synthetic provider implementations. Technical review does not establish Founder acceptance of P01-E, ADM-005 completion (77 unresolved classifications), APG-01 closure, D-02/D-05/D-01c decisions, staging verification or production authorization.
