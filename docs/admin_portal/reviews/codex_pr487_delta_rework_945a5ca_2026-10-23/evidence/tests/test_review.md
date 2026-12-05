# Independent tests and fixture review — PR #487 at 945a5ca

## Result

Two confirmed behavior defects beyond the passing existing suite: the delayed scalar write below and the admin editor safe-retry gap documented in the final section. First, the canonical support-status mutation is not fenced against a delayed first write after a same-key retry. See `delayed_scalar_proof.json` and `test_delayed_scalar_probe.py`.

At `backend/routes/admin_portal/support.py:234-236`, the update filter contains only `_id`; it stamps the action proof but does not test `attempt.absent()`. A real-router in-memory reproduction:

1. First `in_progress` write under key A is held before execution and raises a transport error: HTTP 503 `admin_action_uncertain`.
2. Same-key retry executes, returns HTTP 200; ticket is `in_progress`.
3. A later action under key B sets ticket `resolved`, returns HTTP 200.
4. Deliver the held original key-A update: it still matches one row and changes `resolved` back to `in_progress`.

This contradicts the new runner's and build record's assurance that retry writes are keyed so an action cannot apply twice. The shipped AC-3 test verifies the correctly fenced support-note append, which uses `attempt.absent()`, but not scalar mutations. Other changed scalar mutations use similarly unfenced filters (support assign, facility update/reenable, generic user mutation, webhook note, fee tier and KYC hold); they require review and equivalent failure scheduling. Parent reviewer should validate with its private real Mongo and assign final severity/combined finding.

## Measured suite run

22 suites/node selections, including repaired fixture suites, P01-E durability, AE-1, barn fee, admin console, Assist projection, staging-specimen script, practices, practice payee, provider payments, dunning, guards, permission matrix and seed tests:

**420 passed, 20 skipped, 1 live deselected in 41.19 seconds.**

The independent positive reproduction above: **1 passed in 1.15 seconds** (it asserts the observed incorrect rewind, not correct product behavior).

Logs and JUnit: `isolated_regression.log`, `isolated_regression.xml`, `delayed_scalar.log`, `delayed_scalar.xml`. `review_plugin.py` records the harness.

## Test adaptations

The changes to existing tests are justified by the intended contract, without a demonstrated weakening:

- AD-24 now requires 503 `admin_action_uncertain`, action id and retry key instead of a bare 500; original landed-effect/uncertain-audit assertions stay.
- Deterministic string intent ids require audit ordering by timestamp rather than mixed ObjectId/string ordering. AE-5 now includes the missing practice-tier and reset canonical routes.
- Five capture stubs drop the new optional `entry_id` before calling `build_entry`; these remain capture tests and do not establish durable id uniqueness.
- Barn-fee proxy follows the action runner's separate audit-module import; existing fault checks remain.
- The real-shape rewrap test uses nested counters and asserts private payload/key material remains absent.

AC-1 through AC-11 were inspected, not run by this subreview (parent owns the private-Mongo run). They are substantive counterexample tests. Gaps: AC-4 seeds a held lease then expires it rather than running two stale competing owners; AC-3 covers only the fenced append; AC-2 receives the minted key and does not model a complete response loss before a caller learns it.

## Isolation and limitations

No source, .env, GitHub, provider or deployed state changed. The test runner used `--noconftest` with a plugin reusing source environment defaults and classification hooks, explicitly skipped `_require_mongo`, omitted the global assembled-app lifespan, disabled schedulers and blocked all socket connects. This is not a full CI reproduction. The real action-claim collection uses a new test-only `_MemoryClaims` fallback for fake databases; in-memory passes do not establish its production-Mongo lease or acknowledgement semantics. Parent's private real-Mongo work is separate.

## Bounded follow-up: refused intent through admin editor aliases (C3)

The provisional stuck-pending behavior is reproducible, but **not introduced by the 945a5ca action-claim integration**. The identical isolated real-router/fake-DB test on 9589afb and 945a5ca produces:

- Initial support-status editor command with failing audit intent: 503 `audit_unavailable`; target remains `new`.
- Restore the audit store and retry the identical editor request: HTTP 200 receipt with `state: pending`; no effect.
- GET the receipt: HTTP 200 `state: pending`; no domain proof exists, so no completion can be inferred.

The shared `core/editor_commands.py` is byte-identical between those two heads. `command` inserts an outer pending row before execute (398–407) and leaves it on the general exception path (447–449). `recover` (336–342) only completes from `admin_editor_commands.reconcile`'s domain proof; a refused intent has no such proof. No retry executes the newly released inner action claim. New `claims.alias_key` binding does not alter that outer behavior.

This is an existing P01-E2 alias recovery limitation rather than a newly introduced action-runner exception-wrapping regression. Parent reviewer determines whether the broader packet's safe-retry acceptance requires addressing it. A repair should use explicit, persisted no-effect evidence for this exact refusal, without broadly replaying historical pending commands.

Evidence: `test_alias_refused_probe.py`, `alias_refused_head.log` (1 passed), `alias_refused_baseline.log` (1 passed), `alias_refused_equinesync-pr487-945a5ca.json`, `alias_refused_equinesync-pr487-9589afb.json`. Both runs blocked network and used the same isolated fake-DB harness.

## Whole-PR boundary correction: C3 is introduced by this PR

The preceding comparison established only that C3 already existed at the previously reviewed PR head 9589afb. It did **not** establish that the behavior predates PR #487. The true base `e19b538` was then archived read-only and the same support-status alias scenario was run against that source.

**Base e19b538:** with audit insert unavailable, `POST /api/editor-commands/admin_support_editor/status` returns HTTP 200 `completed`; the target changes from `new` to `in_progress`; the identical retry returns `completed`. The base canonical status handler mutates first and attempts fail-open `audit.record` afterwards.

**Head 945a5ca (and earlier PR head 9589afb):** the newly required intent refuses before the effect, returning 503 `audit_unavailable`. After the audit store recovers, retry and receipt lookup remain `pending`; the target is still `new`. Thus this is a **PR-introduced fail-closed/editor integration gap**, not a regression newly added by the latest action-claim delta. The confirmed refusal does not reach a usable editor retry path.

No safe user-facing abandon path was found: `useRegisteredEditor.execute` checks an existing pending receipt rather than executing anew; only an explicit `editor_command_rejected` error releases this admin pending state. `useProtectedDraft` refuses discard while `pendingCreate` is unresolved. `AdminSupportDrawer` aggregates the note, assignment and status editors into one held state, so the stuck status receipt disables all three.

Relevant symbols: shared `core.editor_commands.register_editor_command` nested `command` and `recover`; admin adapter `core.admin_editor_commands.install` nested `execute` and `reconcile`. The recovery callback recognizes a domain completion proof, which cannot exist when required intent refused before any mutation. An admin-specific integration using persisted, identity-bound no-effect evidence and recognized rejection/retry semantics can repair this without granting blanket authority to replay generic pending commands or redesign shared editor recovery.

True-base evidence: `test_alias_base_probe.py`, `base_e19_plugin.py`, `alias_refused_base_e19.log` (**1 passed in 1.08 seconds**), `alias_refused_base_e19b538.json`. The positive control extends only the test fake matcher for the base guard's exact-document `$expr` CAS; application source is unchanged. All three alias probes are synthetic, network-blocked, with no application lifespan or real database access. Note that the earlier filename `alias_refused_baseline.log` refers to PR head 9589afb, not true base e19b538.
