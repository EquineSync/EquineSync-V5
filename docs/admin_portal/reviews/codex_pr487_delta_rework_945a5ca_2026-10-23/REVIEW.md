# Codex delta review — PR #487 / P01-E2 at 945a5ca

**Verdict: REWORK. Seven blocking areas remain (R-487-D01 through D07). Keep auto-merge off.**

The original audit-history deletion is fixed, the original simple keyed note/fee-tier reproductions pass, and the published CI is green. The new shared retry implementation still permits unauthorized replay effects, duplicate or stale effects, incorrect financial evidence, and a permanently pending editor command after a refused audit intent.

Date: 23 October 2026, America/Chicago (some evidence timestamps fall on 24 October UTC). Technical review only.

## Exact artifact

- PR: https://github.com/rianray2012-coder/EquineSync-V5/pull/487
- Reviewed head: 945a5cafaf92a6c305540413a747f5f55f858500
- Parent / previously reviewed head: 9589afbc8c91e5f5ce094033a7551a32180bfb02
- Head tree: 9d29ddf927f6656d05748040a3d65685e43b268c
- Base and current main at final snapshot: e19b538c7907c6d3d770d3162ea94e00f8db482b
- Published state at snapshot: OPEN, MERGEABLE, CLEAN, GitHub review decision APPROVED, auto-merge null; all six checks successful. That GitHub approval is separate from this Codex REWORK verdict.
- All 3,395 tracked blobs in the disposable source matched the exact Git head. Builder source and GitHub settings were not changed.
- Scope: this rework's claim/audit implementation, all twenty newly classified canonical mutation integrations, the shared existing suspend integration, aliases, test adaptations and records. The policy mapping and previously reviewed unchanged code were checked by identity.

## Prior findings

| Item | Disposition |
|---|---|
| R-487-01, stable retry/reconciliation | Original simple counterexamples repaired; contract remains incomplete in the cases below. |
| R-487-02, seed deletes audit history/intent | Resolved. Actual seeder retains existing audit rows and this operation's attempt, intent and outcome. D06 below concerns repeating destructive work, not deletion of the audit trail. |
| N-487-01, counts and coverage claims | Resolved: 20 canonical + 9 aliases, AE-5 expanded, read coverage bounded to measured successes/refusals. |
| N-487-02, nested rewrap counters | Resolved: real-shape allowlisted integer counters retained. Receipt continuation is a separate note below. |

## R-487-D01 — P1: completed replay bypasses current permission and performs new side effects

Locations: backend/core/admin_action_claims.py:443–454, 534–538; backend/routes/admin_portal/users.py:209–211, 508–514. Related completed-replay side effect: backend/routes/admin_billing_actions.py:1778–1780.

The current user/target mutation check moved inside prepare, but completed and landed-uncertain paths return before prepare. A completed replay also calls complete again, and suspend performs its refresh-token revocation after the helper even when the answer is a replay.

**Real assembled-router/Mongo reproduction:** a privileged operator suspends a customer; the customer is reactivated and receives a new refresh row; the same operator now has support_admin authority and reuses the original key. Replay returns 200 and revokes the new refresh row while the customer remains active. A fresh-key request by that same current actor correctly returns 403. Authentication and fresh privileged-session proof remain required; this is an action-authorization bypass, not unauthenticated access.

**Independent actual-router corroboration:** KYC review A, then review B, then completed replay A resets payout_eligibility.last_admin_action_id from B to A. There are still exactly two review rows: deduplicating inserts does not make all completion work harmless.

**Repair:** always perform current action/target authorization before replay or reconciliation. Separate immutable receipt reading from unfinished, durably fenced completion. A completed replay must not revoke later sessions or overwrite newer account pointers. Bound any necessary post-write completion to the original operation and original eligible state; do not simply skip all recovery work after a partial effect.

**Regression:** demoted-but-valid platform actor plus fresh-key denial control; reactivation/new refresh row; completed replay after a newer KYC review; no new domain changes or invented success facts. Canonical and alias paths must preserve their existing authority checks.

Evidence: runtime/test_reviewer_probes.py and probe_results.json (suspend_replay); actions/probe_handlers.py and probe_results.json (suspend replay, completed KYC pointer).

## R-487-D02 — P2: sibling reconciliation uses the new request's payload and actor

Locations: backend/core/admin_action_claims.py:517–524, 581–582; backend/routes/admin_billing_actions.py:1504–1534.

_settle_siblings passes the new request's completion closure/context to an older claim. Fee-tier completion reads tier, reason and user from that closure rather than the original immutable action.

**Real-router/Mongo reproduction:** A's standard-to-pro assignment lands but loses its acknowledgement before the ledger. A new-key request asks for standard with a different reason. Before applying the new request, reconciliation writes A's ledger and success resolution as standard-to-standard with the NEW reason, under A's action id. An independent two-actor probe also attributes that old ledger to the later operator. The original intent still says pro and the original reason.

**Repair:** complete an old claim using its own immutable execution inputs, target and initiating actor. Record a resolving actor separately where useful. Do not reconstruct past facts from the next HTTP request or current domain state. Avoid persisting unneeded sensitive free text merely to solve this; choose a bounded original receipt/domain-proof design. Sweep fee-tier, KYC, barn fee and other closure-based completion callbacks.

**Regression:** landed old action then a different payload and different actor, one correct ledger for each action, original before/after/reason/actor retained, no historical evidence rewritten on subsequent replay.

Evidence: runtime/probe_results.json (sibling_new_payload); actions/probe_results.json (sibling_settlement_uses_other_input).

## R-487-D03 — P2: a delayed set write can execute again after keyed recovery

Primary location: backend/routes/admin_portal/support.py:234–236. Same missing proof-absence predicate exists in support assignment, shared user mutations, facility mutations, fee tier, webhook note and KYC override.

The callbacks stamp the action proof but their write filters do not require that proof to be absent. Repeating the same set is only harmless if nothing else changes in between.

**Real-router/Mongo reproduction:** hold A's status write and return 503; keyed retry A succeeds; a later independent action changes the status; deliver the original delayed A write. It matches one row and overwrites the newer status. This is a duplicate execution of A, not an ordering guarantee between two distinct identities. The correctly fenced note append in AC-3 does not cover this class.

**Repair:** bind every domain effect atomically to its original operation/proof or equivalent generation predicate, including scalar sets. Inspect completion writes too. Preserve alias source-version CAS and privacy protections.

**Regression:** parameterized affected mutation families; delayed original after same-key success AND after a later different action must match nothing. Keep note/history append controls and lost-ack reconciliation.

Evidence: runtime/probe_results.json (delayed_set); independent tests/delayed_scalar_proof.json.

## R-487-D04 — P2: an expired owner executes an unpersisted plan after lease takeover

Locations: backend/core/admin_action_claims.py:363–368, 469–485. Concrete generated-ID consumer: backend/routes/admin_billing_actions.py:1743–1764.

_set reports True whenever update_one does not throw, even if its lease-bound update matched zero rows. run treats that as durable plan persistence and proceeds. Lease expiry also does not by itself fence the old effect/completion.

**Actual claims.run + audit + private Mongo reproduction:** same actor/action/target/key/payload. A pauses preparing a generated review id. After lease expiry, B takes over and persists a different plan; A resumes, its plan CAS matches zero but returns success, and both execute. Two domain review records exist under one action id; only B's plan is retained. The callback IDs model the actual KYC prepare path. A separate in-memory run reproduces the same schedule.

**Repair:** require acknowledged matched ownership for plan/state transitions; atomically establish one durable immutable plan and reuse it across takeovers. Fence stale owners at effect/completion boundaries, not just with a time check in _take. Preserve uncertainty if persistence/ownership cannot be established.

**Regression:** true overlapping tasks, paused preparation/plan storage, lease expiry and takeover, then both resumed; one plan, one effect and internally consistent intent/ledger/receipt. AC-4 only expires an inactive seeded claim.

Evidence: runtime/probe_stale_prepare_mongo.py and stale_prepare_mongo.json; policy/probe_stale_prepare.py/.json.

## R-487-D05 — P2: twenty old no-ops hide an uncertain action from reconciliation

Location: backend/core/admin_action_claims.py:558–569; OPEN releases at 461–463 retain unresolved.

The sibling reader takes only twenty rows before filtering eligible states. Old OPEN no-op claims keep the same unresolved target, and can occupy the whole first page.

**Real-router/Mongo reproduction:** twenty distinct no-op fee-tier requests; a pro assignment lands then loses its acknowledgement; a new-key request for pro returns 200/noop. The landed action remains uncertain with zero ledger rows. This reproduces the original missing-ledger failure after an ordinary history of no-ops.

**Repair:** select eligible unsettled claims before applying bounds, consume the full relevant inventory or explicitly refuse when completeness cannot be established, and maintain terminal/no-effect state consistently. Never silently conclude reconciliation is complete from a first page.

**Regression:** 19/20/21 irrelevant or completed rows ahead of eligible uncertainty; more than twenty eligible rows; correct ledger/outcome completion or an explicit held/incomplete answer.

Evidence: runtime/probe_results.json (sibling_scan_cap).

## R-487-D06 — P2: uncertain reset retry repeats destruction over newly created data

Locations: backend/routes/admin.py:103–121; backend/core/admin_action_claims.py:448–485. Related assumption: admin_action_claims module's Re-derivations description.

**Actual seeder through real router/Mongo:** the reset deletes its target collections and loses the acknowledgement of the final barn update, returning 503. A new horse is then created. Retrying the same key runs the whole reset again and deletes that new horse. One action id and one intent do not make this one destructive effect.

The route remains default-disabled and prohibited in production; this finding is explicitly limited to its supported enabled nonproduction use.

**Repair:** capture a fixed reset scope/generation and durable progress/completion evidence, or keep uncertain execution held for explicit reconciliation. Do not classify a live destructive sweep as safe merely because its immediate desired result is empty. Review the other four re-derivation integrations for immutable inputs and safe replay rather than asserting a common guarantee without evidence. A rewrap probe also shows a changed active-key configuration changes what the same uncertain action executes.

**Regression:** lost acknowledgement after destructive work, interleaved new records, retry and delayed original; preserve new data, retain history, preserve existing production/default-disabled/audit-down controls.

Evidence: runtime/probe_results.json (seed_retry); actions/probe_results.json (seed retry and rewrap changed configuration).

## R-487-D07 — P2: an audit refusal leaves the admin editor permanently pending

Locations: backend/core/admin_editor_commands.py:87–128, integration with backend/core/editor_commands.py:336–342, 398–407, 447–449. Client behavior: frontend/src/hooks/useRegisteredEditor.js:128–163.

An outer editor receipt is saved as pending before the canonical handler refuses an unavailable audit intent. The inner claim can be safely released, but retrying the same editor command only recovers that outer receipt. Recovery requires a domain proof that correctly does not exist. There is no terminal no-effect receipt or supported retry transition.

**Actual-router/fake-store comparison:** support-status alias at base e19b538 completes despite the fail-open audit failure. At both 9589afb and 945a5ca, its newly required intent returns 503 before effects; after restoring audit, identical POST and receipt GET return pending forever and the target stays unchanged. Thus this is a whole-P01-E2 integration gap, not a new regression first introduced in 945a5ca. Restoring fail-open behavior is NOT the fix.

The hook retains the pending action on audit_unavailable, subsequent execution only checks the receipt, and the support drawer holds its editors. Canonical safe retry does not make the actual UI path usable after this refusal.

**Repair:** use a durable, identity-bound confirmed-no-effect witness to terminally reject or safely reopen this exact admin command. Distinguish a known pre-effect refusal from uncertain storage/domain outcomes. Do not blindly delete/re-execute historical pending receipts or treat every HTTP error as no effect. Preserve held uncertainty.

**Coordination:** if a generic shared-editor change is needed, the overlapping symbols are register_editor_command's command/recover in core/editor_commands.py. The admin-specific integration is install's execute/reconcile in core/admin_editor_commands.py. This review changes neither and does not authorize another writer to overlap G3 work; coordinate the exact symbol before implementation.

**Regression:** alias audit-down -> no effect -> store restored -> supported retry/rejection recovery; UI pending state can clear safely. Separate lost-domain-ack cases must remain held/reconciled without a second mutation.

Evidence: tests/test_alias_refused_probe.py, base/head result JSON and logs; tests/test_alias_base_probe.py.

## Additional notes

**N-487-D01 — claim data minimization / accurate records.** The blanket “never a note body” / “no free text” claims are false: users.py:203–216 copies review_note into plan.set and the claim retains it. Facility plans also contain changed contact values. No unauthorized response disclosure was established. Minimize unnecessary duplicates or explicitly document and protect the actual stored data/retention contract; keep support/webhook-specific exclusions distinct from a blanket claim.

**N-487-D02 — replay the complete sanitized rewrap receipt.** retention.py:145–153 retains counts/truncated but drops next_after. A completed-page replay returns truncated=true without its original continuation token. The actual service probe demonstrates this. Preserve nonsecret continuation and stable operation inputs with the receipt; do not retain plaintext, ciphertext or keys.

## Measured verification and limits

| Run / check | Result |
|---|---|
| AC-1..11, all AE-1..7, recovery disposition on private Mongo | 26 passed; assembled real application/router, lifecycle/background jobs disabled, external sockets blocked |
| Isolated regression across 22 suites/selections | 420 passed, 20 explicit Mongo skips, 1 live deselected |
| Five independent expected-behavior regression probes through real router/Mongo | Five failed at the intended safety assertions, reproducing D01/D02/D03/D05/D06 |
| Competing-owner core probe using actual claim/audit implementation and private Mongo | Two review rows under one action id; D04 reproduced |
| Independent handler/service probes | Eight asserted reproductions, including KYC replay, seed and rewrap cases; synthetic storage/crypto, no provider requests |
| Alias comparison | Base completes; both reviewed PR heads stay pending after the restored store; synthetic DB, actual routers |
| Artifact verification | Source 3,395/3,395 blobs; prior review pack 34/34 sums and all 35 members byte-identical; Founder pack 9/9; build record 1/1 |
| Published checks | All six successful on exact 945a5ca at the captured check |

These are separate, partly overlapping runs; not a deduplicated grand total. No whole backend or frontend run was repeated locally. The builder's 292 interrupted-run failures are NOT independently established as baseline-identical by this review; its three checked examples do not prove the rest. Current CI is the full published gate evidence. Synthetic token-bearing actor fixture representations in delivered failure logs are redacted; no real credential/environment file was used.

Classification policy, accepted decisions and permission matrix remain unchanged. F-PM-4's sixteen routes and other documented follow-ups are not closed.

## Builder return requirements

Repair these existing contract failures under the accepted D-08/D-08a scope. Keep one immutable execution plan, explicit original versus resolving actor, atomic effect identity, safe completion/replay and confirmed-no-effect versus unknown states consistent across canonical and alias paths. Use the seven reproductions as one acceptance matrix, including distinct-key history and genuinely overlapping owners; do not only patch the previously simple examples.

Keep auto-merge off. Return the exact new head/base, measured tests and any shared-module overlap for review. This report supplies no technical approval, Founder acceptance, ADM-005 completion, APG-01 closure, permission expansion or staging/production authority.

