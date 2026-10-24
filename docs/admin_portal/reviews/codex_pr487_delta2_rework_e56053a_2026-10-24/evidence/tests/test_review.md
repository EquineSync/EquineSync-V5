# Independent tests and admin-alias review — PR #487 at e56053a

## Scope and measured results

Exact source: `e56053a054bd09bce419aaf02f71a4e6b7b5bbde` as supplied in the review snapshot. Focus: D07 admin-only no-effect handling, unchanged protected-editor contract, and prior isolated regression set. The parent reviewer separately owns current-head identity/CI, private-Mongo AC and delta runs, and the other runtime findings.

The same 22-suite/node selection used at 945a5ca now reports **421 passed, 20 skipped, 1 live deselected in 39.96 seconds** (previously 420 passed). The additional passing case is the rewrap continuation replay control. Logs, JUnit and per-module counts: `isolated_regression.log`, `isolated_regression.xml`, `counts.json`; exact runner: `run_regressions.py`, `review_plugin.py`.

Three independent D07 probe cases: **3 passed in 1.25 seconds**. These are positive reproductions and controls, not a claim of full D07 correctness. Files: `test_alias_delete_probe.py`, `alias_delete_probe.log`, `alias_delete_probe.xml` and the JSON receipts below.

## Confirmed remaining D07 failure: delete committed, acknowledgement lost

Location: `backend/core/admin_editor_commands.py`, nested `install._release_refused`, lines 56–60.

1. A new `POST /api/editor-commands/admin_support_editor/status` persists its pending outer receipt. The required audit intent is unavailable, so the domain effect does not run.
2. `_release_refused` sees `before_effect` and no domain proof, then deletes its pending receipt. The injected `AutoReconnect` occurs **after** this deletion has committed.
3. The broad exception handler returns without an explicit no-effect response. The caller receives 503 `audit_unavailable`, not `editor_command_rejected`.
4. After storage recovers, two receipt GETs return 404 `editor_receipt_unknown`; the ticket remains `new`, no domain effect, and the receipt is gone.

Proof: `review-delete-lost.json`. Only this invocation's exact receipt was deleted; an unrelated actor receipt remains.

The frontend remains stuck by its existing protective contract: `useRegisteredEditor.check` (127–136) only displays the 404, `execute` (143) routes all later actions through that check, and only a **delivered** `editor_command_rejected` response (159–161) clears pending. `useProtectedDraft` (144) refuses discard while `pendingCreate` exists. `AdminSupportDrawer` (35) aggregates that pending state and holds the other note/assignment controls too. The same loss of recovery evidence occurs if a successful rejection response is lost between server and browser. Frontend consequences are verified from current source; no new browser/Jest execution is claimed by this subreview.

This narrows the original D07 finding: its ordinary delivered-response case is fixed, but a storage or transport acknowledgement failure still leaves the known no-effect operation permanently held. A suitable repair needs a durable, identity-bound no-effect receipt/witness that later recovery can recognize, plus the scoped client recovery transition. Receipt absence alone must not authorize replay of arbitrary historical commands. This report does not authorize unrelated shared editor changes.

## Controls and scope checks

- **Normal acknowledged deletion:** initial 503 `editor_command_rejected`; direct same-key retry returns 200 `completed`; ticket becomes `in_progress`. `review-delete-ok.json`.
- **Late audit intent only:** audit insert raises before the effect, then its recorded intent arrives late; rejection was emitted and domain status remains `new`, no domain proof. This does not by itself establish an unsafe domain write. `review-audit-late.json`.
- **Identity:** the deletion query is exactly the current receipt `_id` plus `state: pending`; the unrelated pending row remains. No wrong-actor deletion was observed.
- The shipped D07 lost-domain-acknowledgement case preserves its completion proof rather than deleting; parent reviewer runs that real-Mongo test. No generic `core/editor_commands.py` or frontend implementation was changed by this delta.

## Changed-test assessment

The changed tests preserve substantive assertions rather than weakening them:

- AC10 deliberately changes from automatically rerunning an uncertain destructive reset to holding it, and checks the new horse survives with one intent and one uncertain outcome. AC10b delivers the held delete later and checks the old record is removed while the new one survives. These align with the revised held-reset contract; parent owns the real-Mongo run and reset-generation analysis.
- The fee-tier and activation fakes now recognize `$exists` so fenced writes can execute. They remain simplified fakes (fee-tier uses flat dotted keys; activation represents missing as None), so passing them does not prove real-Mongo existence/null/lease semantics. No assertions were removed from those suites.
- The added rewrap replay test checks `next_after`, truncation, unchanged counters and absence of key material; it passed here.
- New D04 tests use actual overlapping asyncio tasks rather than only a seeded expired lease. Their claim/domain stores are still in-memory, with a permissive FakeAuditColl; these tests are not evidence of driver acknowledgement or Mongo duplicate-key behavior.
- D07's new happy-path test expressly expects receipt GET404 and then directly POSTs again. It does not model the actual held UI after a lost delete/rejection acknowledgement, which is the confirmed remaining gap.

## Isolation

No source, .env, GitHub, provider or deployed state was changed. `--noconftest` omits the global application lifespan; a local plugin reuses repository classification hooks and environment defaults, disables schedulers, blocks all socket connects and skips `_require_mongo`. Probes use synthetic in-memory stores and the real admin router. The probe fake adds only exact-document `$expr` matching and acknowledged receipt deletion needed to model the relevant production operations. No provider calls or real database writes occurred. Parent review's isolated real-Mongo evidence is separate.
