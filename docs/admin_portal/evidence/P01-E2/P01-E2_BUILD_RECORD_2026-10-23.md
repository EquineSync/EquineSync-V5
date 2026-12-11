# P01-E2 build record: the 77 Founder-approved audit classes (ADM-005 part 2, D-08a)

Builder: Claude Code. Reviewer: Codex. Technical review is not Founder acceptance. Built 23 Oct 2026 on branch `claude/admin-portal-p01e2` from `main` `e19b538` (the #483 merge: the permission-matrix records step, P01-E2's entry requirement) under `PACKET_P01-E2_ADM-005.md`, D-08 and its addendum D-08a (18 Oct 2026), third in the Founder's accepted order after P01-D. Reworked the same day after Codex's review of `9589afb` (REWORK: R-487-01, R-487-02, N-487-01, N-487-02); see "Rework" below. Reworked again after Codex's delta review of `945a5ca` (REWORK: R-487-D01 … D07, N-487-D01 / D02); see "Delta rework" below. Reworked a third time after Codex's delta-2 review of `e56053a` (24 Oct: R-487-D08 new, R-487-D02 and D06 narrowed, R-487-D07 open pending a shared editor contract); see "Delta-2 rework" below. Reworked a fourth time after Codex's delta-3 review of `37788f2` (24 Oct: D08 resolved; D02 and D06 repaired; D07 proposal amended); see "Delta-3 rework" below. Integrated D07 after Codex's delta-4 review of `10216db` (24 Oct: only R-487-D07 open) and the approved D07 contract, on `main` `098fe33` (Care's shared change, #492); see "D07 integration" below. Reworked after Codex's review of `eb46a4a` (24 Oct: R-487-D07-01 … 03); see "D07 integration rework" below. Reworked after Codex's review of the merged head `c6a81cd` (24 Oct: R-487-D07-04) and rebuilt on current `main`; see "D07-04" below.

## The gap (ADM-005 part 2)

P01-E left 77 privileged routes `UNRESOLVED` in `core/audit_policy.py`: fail-open, losses counted, behaviour unchanged, each awaiting a Founder classification. D-08a classified all 77 (3 routine reads, 45 fail-closed reads, 29 fail-closed actions). Until implemented, a customer record could be disclosed and an administrative or financial-policy change made without a persisted audit row.

## Change set

| Area | Change |
|---|---|
| `core/audit_policy.py` | the 77 named route by route in the table's words (`_D08A_FAIL_CLOSED_READS`, `_D08A_ACTION_SUBTYPE`, `_D08A_ROUTINE_READS`), merged into P01-E's sets; `ACTION_CLASS` carries the subtype; `GENERIC_ACCESS_ROWS` = the 45; `UNRESOLVED` empty, kept as a name; `OUTSIDE_P01E_ROUTERS` annotated with the D-08b packets; new `UNCOVERED_PLATFORM_ROUTES` (the sixteen F-PM-4 routes, outside `ALL_CLASSIFIED`, `classify` → `uncovered`) |
| `core/audit_route.py` | `AuditedRoute` writes the acknowledged access row (`admin.read.access`: route template, path ids ≤ 64 chars, query keys; no values, no record content) for every route in `GENERIC_ACCESS_ROWS` once the handler produced a success response and before it is sent (503 `audit_unavailable`, response discarded, when the store does not acknowledge); the same row fail-open for the three routine reads; the Assist reads keep their in-handler row |
| `routes/admin_portal/users.py` | approve / reject / reactivate / request-info pass `required=True` through the shared `_apply_user_mutation` (suspend already did) |
| `routes/admin_portal/facilities.py`, `support.py` | facility PATCH and reenable; support status / assign / notes: `required_action` with `effect_started()` before the write, the former fail-open row as the linked outcome, `act.summary()` on the receipt; the note body never in a row |
| `routes/admin_billing_actions.py` | fee-tier assign (both PUTs via `_assign_fee_tier`), barn platform-fee assign, KYC review, KYC override, payouts backfill (intent before the provider read; effect at the local records), resync ×2 (`_log_action(..., audit_handle=act)`), webhook-event note (presence and length instead of the note body): the same contract. F-P01E2-3: these handlers returned the ledger dict they had just inserted, and Motor adds `_id` to that dict, which is a 500 on real Mongo; they now insert a copy |
| `routes/retention.py` | recovery rewrap: apply runs under `required_action` (intent before any key is rewrapped; the content-free counts as the outcome); a dry run writes nothing and leaves no intent |
| `routes/admin.py` | seed: `required_action` after the attempt row, before the reset |

No permission changed (P01-H). The five outside-router routes and the sixteen uncovered routes are unchanged (F-P01E2-1 proposes their classes to the Founder).

## Acceptance → tests (local, 23 Oct 2026, standalone Mongo, through the real application)

| Evidence | Command / case | Result |
|---|---|---|
| AE-1 inventory equals the D-08a table; P01-E's classes untouched; `UNRESOLVED` empty; `ALL_CLASSIFIED` = 112; `UNCOVERED` = the matrix's 16 | `backend/tests/test_admin_audit_p01e2.py` | passed |
| AE-2 every fail-closed read leaves exactly one access row on a 2xx (twenty routes answer 200; ids bounded; query keys only); none on a refusal; no second row on the Assist reads | same | passed |
| AE-3 with a refusing store every fail-closed read is 503 `audit_unavailable`, nothing disclosed, the health indication degraded | same | passed |
| AE-4 the three routine reads answer 200 with the store down and the loss is counted; a fail-open access row on a working store | same | passed |
| AE-5 eighteen canonical actions: refused before any write with the store down (state probe unchanged); intent then write then the linked outcome with the store up; the receipt carries the action id and outcome | same | passed |
| AE-6 the facility-edit editor alias carries the same audit id on its receipt and a retry under the same request id repeats no effect and no intent | same | passed |
| AE-7 note bodies never reach an audit row; the facility edit records changed fields only | same | passed |
| P01-E suite with AD-19 and AD-27 updated to the Founder's classes | `test_admin_audit_durability_p01e.py` | 47 passed |
| PD-18 scoped to the D-03 (4) subtypes; PD-19 | `test_privileged_session_p01d.py -k "pd18 or pd19"` | 2 passed |
| Suites given an acknowledging store beside their own fixtures (P01-E precedent): admin editor recovery (5 cases), admin portal dunning (autouse); the barn-fee proxy captures the fail-closed outcome and its fault test injects on that path | `test_admin_editor_recovery.py`, `test_admin_portal_dunning.py`, `test_barn_platform_fee.py` | passed (94 with the P01-E2 and P01-E suites; barn fee 32) |
| Broad in-process regression: 42 suites (admin portal, editors, audit, billing, retention, assist, identity, P01-D / P01-F, guards) | `python -m pytest <42 files> -m "not live"` | **535 passed, 8 failed, 27 skipped**; the 8 are the pre-existing `main` failures named below |
| CI gate on the first head `64ef710`: 16 new failures in six suites outside the 42 (`test_directive23_webhook_resolution` 4, `test_provider_fee_tier_assignment` 6, `test_provider_payouts` 2, `test_recovery_disposition` 1, `test_store_subscriptions_admin` 2, `test_store_subscriptions_lifecycle` 1), every one a 503 `audit_unavailable`: their fake apps drive fail-closed routes with no acknowledging store (an autouse store in an imported module does not travel with the import). Repaired the same way as the first six: one autouse `fake_audit_store` fixture per suite beside its own fixtures, nothing else changed | `python -m pytest <the six> test_provider_kyc_eligibility.py test_input_recovery.py test_admin_portal_dunning.py` | 169 passed, 1 skipped (56 in the six) |
| Guards | brand spelling 829 / 0; `git -c core.whitespace=cr-at-eol diff --cached --check` clean; pyflakes clean on the changed modules | passed |

Pre-existing on `main` `e19b538`, not caused here (verified in a throwaway worktree at that main): seven `test_access_editor_recovery.py` cases and one `test_finance_editor_commands.py` case fail the same way there.

## Rework (Codex review of `9589afb`, 23 Oct 2026)

Codex's pack is stored byte-for-byte under `reviews/codex_pr487_rework_9589afb_2026-10-23/` (35 files, 34 / 34 checksums verified after copying; mascot guard passes).

| Finding | Change |
|---|---|
| R-487-01 canonical actions had no stable retry identity or reconciliation | New `core/admin_action_claims.py`, used by all twenty canonical routes: the `Idempotency-Key` header (or a minted key returned on every answer) names the action; a claim record holds the input fingerprint, one `action_id` for every attempt, a lease and the first attempt's plan (no note bodies); each single-record write stamps `_editor_command_proofs["admin_action:<claim>"]` in the same update (an alias's receipt key under an alias). `core/audit.required_action` takes a stable `action_id` and gives its intent row a deterministic id; `record_resolution` writes the one row that settles an uncertainty; `ActionHandle.no_effect` marks an acknowledged zero-match write as refused. Retry: completed → replayed receipt; held lease → 409 `admin_action_in_progress`; uncertain → proof read (landed → idempotent remainder + resolution row; unreadable → 409 held; absent → the write runs again under the same id, keyed so it cannot apply twice); changed input → 409 `admin_action_mismatch`. A new identity first settles an earlier landed uncertain claim on the same record. Ledger rows keyed to the action (`_log_action(entry_id=…)`, fixed review and ledger ids). An uncertain answer is 503 `admin_action_uncertain` with the action id and key |
| R-487-02 the starter reset deleted its own intent | `seed_data.run_seed` no longer clears `audit_log` (a guard refuses the list if it is added back) |
| N-487-01 counts and coverage | 20 canonical + 9 aliases in the packet; AE-5 drives all twenty (the practice fee tier and the starter reset added); AE-2 / AE-3 claims narrowed to what is measured |
| N-487-02 rewrap counters | an explicit allowlist of the real service's nested integer counters on the outcome |

Existing tests adapted beside their fixtures: AE-5 orders rows by write time (the intent's id is now a string); AD-24's two suspend cases expect the identity-carrying 503 (the facility-disable case, unchanged code, keeps its 500); five test stubs of `record_required` drop the new `entry_id` argument before rebuilding an entry; the barn-fee audit proxy is also installed on the claim layer's audit import.

| Evidence (local, 23 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| `test_admin_action_claims_p01e2.py` AC-1 … AC-11 (lost acknowledgement, minted key, delayed write, held lease and takeover, changed payload, fee-tier ledger completion with and without the key, lost outcome row, reset trail, reset interruption, reset controls) | 11 passed |
| `test_recovery_disposition.py` with the real-shape rewrap test | 8 passed |
| The 25 suites this change touches (the above, P01-E2, P01-E, P01-D, editor recovery, billing, KYC, practices, barn fee, payouts, recovery, store subscriptions, dunning, admin console, assist projection, staging specimens, mascot guard, permission-matrix records, seed suites) | 434 passed, 1 skipped (the opt-in real-Mongo concurrency case), 11 live deselected |
| Full non-live suite, stopped at 4 203 of 6 034 to push | 292 failures in 27 files whose code this change does not touch (owner messages, AI workflow, invoice drafts, participant replies, guardian authority, arena admission and others); three of those files run on a clean `main` `e19b538` worktree fail the same way ("conversation context could not be verified"), a local standalone-Mongo limit. CI on the pushed head is the authoritative full run |
| Guards | whitespace clean; pyflakes clean on the new and changed modules (pre-existing unused imports only) |

## Delta rework (Codex review of `945a5ca`, 23 Oct 2026)

Codex's delta pack is stored byte-for-byte under `reviews/codex_pr487_delta_rework_945a5ca_2026-10-23/` (52 files, 51 / 51 checksums verified after copying; mascot guard passes).

| Finding | Change |
|---|---|
| R-487-D01 replay bypassed current authority and repeated side effects | `run(authorize=…)`: the user mutations' actor-over-target check runs before every path; a completed replay calls a read-only `receipt` callback, never `complete`; suspend's session revoke moved into the action's completion, bounded to "still suspended by this action" and sessions issued before it; the KYC review's account pointer moves only from the value it had at planning |
| R-487-D02 sibling completion used the next request | completion callbacks read only `attempt.plan` and `attempt.actor` (the initiating actor); fee tier, barn fee, KYC review and KYC override ledgers rebuilt from the plan; resolution rows record `initiated_by` and `resolved_by` |
| R-487-D03 scalar writes not fenced | every single-record write filters on `attempt.absent()` (users, facilities, support status / assign, fee tier, webhook note, KYC override; the note and history pushes already did) |
| R-487-D04 stale owner after takeover | `_cas` requires an acknowledged single match on the holder's lease for the plan, the new effect marker and settlement; the first stored plan is immutable and adopted; a fenced holder stops before its effect |
| R-487-D05 sibling page cap | the sibling query selects `unresolved` and the unsettled states and reads all rows; a refused or no-op claim clears its marker; a claim that cannot be read or taken is a held answer |
| R-487-D06 uncertain reset repeated destruction | a re-derivation with its effect possibly started is held (409 `admin_action_unresolved`); `run_seed` captures its generation first and bounds every delete by it |
| R-487-D07 refused alias held for ever | `required_action` marks an intent refusal `before_effect`; the alias confirms no proof for its receipt exists, removes its own pending receipt and answers `editor_command_rejected` (admin-specific; `core/editor_commands.py` and the frontend unchanged) |
| N-487-D01 claim data | plans no longer hold the user review note, facility values or the assignee email; the module docstring and the packet state the stored data exactly |
| N-487-D02 rewrap replay | evidence and the replay receipt keep `next_after` |

Tests adapted beside their fixtures: two fakes (`test_stripe_test_mode_activation_proof`, `test_provider_fee_tier_assignment`) understand `$exists`; AC-10 now expects the held reset.

| Evidence (local, 23 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| `test_admin_action_claims_delta_p01e2.py` (D01 ×3, D02, D03 ×5, D04 ×3, D05, D07 ×2) | 15 passed |
| The same router-level cases (12) and AC-10 / AC-10b on the previous head `945a5ca` | 13 failed, 1 passed (the D07 lost-acknowledgement control, which must pass on both) |
| `test_admin_action_claims_p01e2.py` and the recovery suite (rewrap continuation added) | 12 and 9 passed |
| The 27 suites this change touches | 462 passed, 1 skipped, 11 live deselected |
| Every admin, editor, provider, seed, retention and audit suite (55 files) | 646 passed, 30 skipped; 8 failed, the same 8 that fail on `main` `e19b538` (`test_access_editor_recovery` ×7, `test_finance_editor_commands` ×1) |
| Guards | whitespace clean; pyflakes clean on the new and changed modules (pre-existing unused imports only); flake8 clean on the new module and suite |

## Delta-2 rework (Codex review of `e56053a`, 24 Oct 2026)

The delta-2 review pack was stored with the delta-3 records touch (below).

| Finding | Change |
|---|---|
| R-487-D08 a headerless request had no identity the caller could recover | `request_key` requires `Idempotency-Key`: a request without one is refused with 428 `admin_action_key_required` (a suggested key in the body) before any claim, audit row or effect. Callers migrated: `backend/tests/idempotency_test_support.auto_keyed` gives each mutating call in the domain suites its own key (the identity suites use an unwrapped client); the six live suites rebind `requests` to the keyed wrapper; the alias keeps its receipt id; no frontend code calls the twenty canonical routes |
| R-487-D02 (narrowed) historical completion from later live state | the barn-fee ledger's effective terms are resolved from the plan's policy as of the plan's own time; a user action's outcome `after` is its before-state with its own write applied, a facility re-enable's `after_status` comes from its write; the live record is recorded separately as `observed_now` / `observed_status_now` |
| R-487-D06 (narrowed) the reset's membership was not a start-time snapshot | `run_seed` removes a record only when its own age proves it predates the reset (ObjectId second strictly before the start, or another id type with `created_at` before it); anything else is left and counted (`records_left`); no snapshot read, so standalone and replica set alike |
| R-487-D07 a lost acknowledgement or answer after the alias removes its receipt | open: the interim alias release is kept; the durable fix needs agreed changes to the shared editor contract (`core/editor_commands.register_editor_command` command / recover / `receipt_view`, and `useRegisteredEditor.finish`), proposed in `Claude outputs/P01-E2_D07_SHARED_EDITOR_CONTRACT_PROPOSAL_2026-10-24.md` |
| Follow-ups | payout-backfill comment corrected; suspend's revoke cutoff is the completion moment while the user is still suspended by the action; the pre-existing `revoked_at` / `revoked` mismatch in refresh-token revocation is a separate task, not claimed fixed |

| Evidence (local, 24 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| New cases: AC-2 (428 before anything), AC-2b (caller-held key recovers a lost answer; control), D02 barn fee as-of, D02 user after-state, D06 records created during the reset | 5 passed |
| The same five on the previous head `e56053a` | 4 failed, 1 passed (AC-2b, the keyed-recovery control, passes on both) |
| The three P01-E2 suites (AE, AC, delta matrix) | 38 passed |
| 69 related files (every admin, editor, provider, seed, retention and audit suite plus the other callers) | 902 passed, 31 skipped; 8 failed, the same 8 that fail on `main` `e19b538` (`test_access_editor_recovery` ×7, `test_finance_editor_commands` ×1) |
| Guards | whitespace clean; pyflakes / flake8 clean on the new and changed modules (pre-existing unused imports only) |

## Delta-3 rework (Codex review of `37788f2`, 24 Oct 2026)

Packs stored byte-for-byte: `reviews/codex_pr487_delta2_rework_e56053a_2026-10-24/` (51 files, 50 / 50 checksums) and `reviews/codex_pr487_delta3_rework_37788f2_2026-10-24/` (44 files, 43 / 43); mismatches after copying 0; mascot guard passes.

| Finding | Change |
|---|---|
| R-487-D08 | resolved by Codex (bounded to the examined callers); no change |
| R-487-D02 historical settlement read current defaults | the barn-fee plan freezes the fully resolved terms (`historical_effective`: bps, cap, mode, scheduled, with the platform default as configured when planned); the fee-tier plan freezes `effective_bps`; ledgers read only the frozen values; a plan without them is reported (`historical_terms_recorded: false`, nulls), never reconstructed; the receipt's `current` stays live |
| R-487-D06 an old ObjectId does not establish membership | `/api/seed` refuses the reset after its access and step-up gates, before any claim, intent or effect (409 `starter_reset_unavailable`, attempt row denied), until a writer-enforced maintenance boundary exists; `run_seed` returns to a plain clear used only by the startup auto-seed on a database with no users |
| R-487-D07 | open; proposal v2 applies the six amendments (`Claude outputs/P01-E2_D07_SHARED_EDITOR_CONTRACT_PROPOSAL_v2_2026-10-24.md`); Care writes the shared symbols, P01-E2 the seal, binding and alias, serialized by the G3 coordinator |
| Wording | `_apply_user_mutation` states the required key; `seed_data` no longer promises a reset the route performs |

| Evidence (local, 24 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| New: D02 default change before settlement (scheduled override; default-policy assignment), D06 reset around a preallocated-id insert, AE-5b (refusal with the store up and down), AC-9 (refusal, history and records kept), AC-11 (default off, production) | all pass |
| The three P01-E2 suites | 39 passed |
| 71 related files | 944 passed, 31 skipped; 9 failed: the 8 that fail on `main` `e19b538` and AD-26, which failed once in that run because a background job wrote into the test's patched audit store (`job.subscription_email_pass`); AD-26 passes alone three times and with its suite (47 passed) |
| Guards | whitespace clean; pyflakes clean on the changed modules (pre-existing unused imports only) |

## D07 integration (Codex delta-4 review of `10216db` and the D07 agreement, 24 Oct 2026)

`main` `098fe330` (#492: Care's default-off not-applied contract in `core/editor_commands.py` and `useRegisteredEditor.js`) is merged into the branch by a merge commit authored by `rianray2012-coder`; Care's files are not changed beyond it. Packs stored byte-for-byte: `reviews/codex_pr487_delta4_review_10216db_2026-10-24/` (53 files, 52 / 52 checksums), `codex_pr487_d07_v3_design_approval_2026-10-24/` (9, 8 / 8), `codex_pr487_d07_care_contract_intake_2026-10-24/` (29, 28 / 28), `codex_pr487_d07_canonical_ack_corrections_2026-10-24/` (13, 12 / 12), `codex_pr487_d07_ack_correction1_review_2026-10-24/` (12, 11 / 11), `codex_pr487_d07_ack_correction2_approval_2026-10-24/` (13, 12 / 12); mismatches after copying 0; mascot guard passes. One secret-pattern match in the delta-4 pack is the repo's own synthetic guard-test parameter (`test_input_recovery.py`), not a credential.

| Area | Change |
|---|---|
| `core/admin_action_claims.py` | `sealed_no_effect` terminal state; a fresh alias claim records the closed sixteen-field association (editor half frozen from the stored receipt, canonical half from the claim) once; a different association on an existing claim is held; an alias intent refused before any effect is sealed under the runner's lease before any release (compare-and-set on exact lease, `running`, no effect marker, unchanged association; writes only state, `intent_refused`, `sealed_at` and the cleared lease); exact readback whatever the write did; witness = association + schema + persisted reason and seal time; an unconfirmed seal is the plain refusal with no release; `_cas` excludes sealed claims and `_take` answers 409 `admin_action_not_applied` |
| `core/admin_editor_commands.py` | `admit` (module level): the stored receipt row admitted before any canonical call, else 409 `editor_receipt_pending` / `receipt_binding_unconfirmed`; both ContextVars set after admission and reset in `finally`; `confirmed_not_applied` (module level, read-only) validates the single candidate before "no seal"; `reconcile` reports domain proof only (the shared recovery settles the audit verification by one exact re-read); all eleven aliases opt in; `_release_refused` removed |
| `routes/admin_portal/facilities.py` | facility disable on `claims.run` (prepare / effect / complete / receipt / landed); step-up, validation, 409 and details off the audit row unchanged |
| Tests updated beside their originals | lost final receipt write on an opted-in alias: held 409, then the read completes (two recovery cases); disable's landed write: 503 `admin_action_uncertain` (AD-24); the D07 delta case: a confirmed `command_not_applied` rejection, replayed, then a new request completes |
| `seed_data.py` | the comment states the function writes no audit rows of its own |

| Evidence (local, 24 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| `test_admin_action_claims_d07_p01e2.py` (86 collected) and `test_admin_editor_not_applied_p01e2.py` (35 collected) | 121 passed |
| Mutation checks (each applied alone, then restored): seal without the association condition; observer without key order; witness with a caller time; association checked only on a seal; release before the seal; `_cas` without the sealed fence; admission skipped; admission after the canonical call; binding not reset | every mutation fails at least one case (1 to 30 failures) |
| 75 related files (the 71 earlier, the two D07 suites and Care's two) | 1,367 passed, 31 skipped; 8 failed, the same 8 that fail on clean `main` `098fe330` (run there: 8 failed, 54 passed) |
| Collection guardrail | 7,805 collected, no errors; 6,478 selected non-live |
| Guards | whitespace clean; no new pyflakes warning in a changed module |

## D07 integration rework (Codex review of `eb46a4a`, 24 Oct 2026)

Pack stored byte-for-byte: `reviews/codex_pr487_d07_integration_rework_eb46a4a_2026-10-24/` (4 files, 3 / 3 checksums).

| Finding | Change |
|---|---|
| R-487-D07-01 a direct request under an alias receipt-id key could take an open alias claim and seal it | `claims.run`: an existing claim carrying any association (malformed or null included) is held (409 `admin_action_unresolved`) for a request without an admitted alias binding, before any takeover, audit row or effect; the seal requires the current admitted binding and an association equal to it |
| R-487-D07-02 a self-consistent malformed canonical field passed the equality check | `confirmed_not_applied` validates the candidate's canonical fields by schema (64-hex id, fingerprint, proof key; bounded non-blank action id, action, resource type; resource id null or bounded non-blank) for every candidate, and a present association as the closed schema against its exact sources, before "no seal" or a witness |
| R-487-D07-03 a present null proof container read as absent | `reconcile`: absent container is no proof; a present non-mapping (null included) raises, so the shared recovery holds |
| Wording | the seal's write set lists `updated_at` |

Sibling settlement (D05) is unchanged: a landed alias claim found on the record is still settled before a new action; it never seals.

| Evidence (local, 24 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| The two D07 suites (151 collected) | 151 passed |
| The new regressions on `eb46a4a`'s code | 19 failed; 7 controls that `eb46a4a` already held pass |
| Mutation checks: fence removed; null container read as absent; canonical schema skipped; canonical and association schema both skipped | 6, 1, 3 and 15 failures |
| 75 related files | 1,393 passed, 31 skipped; 8 failed, the same 8 that fail on clean `main` `098fe330` |
| Guards | whitespace clean; no new pyflakes warning |

## D07-04 (Codex review of `c6a81cd`, 24 Oct 2026)

Pack stored byte-for-byte: `reviews/codex_pr487_d07_rework_review_c6a81cd_2026-10-24/` (6 files, 5 / 5 checksums).

| Finding | Change |
|---|---|
| R-487-D07-04 a direct request under an editor receipt id, after admission and before the alias's runner, could create an unassociated claim, apply the action and strand the receipt | `admin_action_keys`: one ownership document per (actor, key), decided by a unique insert (`reserve_key`); the alias reserves its receipt id in `admit`, before any further awaited work, and again in `claims.run`; a direct request is held (409 `admin_action_unresolved`) before any claim, audit row or effect when the key is alias-owned or names a stored editor receipt; alias claims live in their own claim-id namespace (`claim_identity`), so neither protocol can create, take or complete the other's claim, and the alias always proceeds under its own association; unrelated keys unchanged |
| Rebuild | committed on `72eefdb`; current `main` merged afresh instead of extending the earlier merge `c6a81cd` |

| Evidence (local, 24 Oct 2026, standalone Mongo, real application) | Result |
|---|---|
| The two D07 suites (161 collected) | 161 passed |
| The new ordering regressions on `c6a81cd`'s code | 10 failed |
| Mutations: direct ignores the alias owner; no stored-receipt check; alias shares the direct namespace; no admission reservation; no stored-receipt check and no admission reservation | 7, 2, 4, 0 and 3 failures (the admission reservation and the stored-receipt check each cover the admission window; removing both fails it) |
| 75 related files on the rebased commit | 1,407 passed, 31 skipped; 8 failed, the same 8 that fail on clean `main` |

## What this is not

Not Founder acceptance of P01-E2, not ADM-005 completion (P01-H, P01-E3 … E6 remain), not APG-01 closure, not a permission change, not a classification of the sixteen uncovered routes (proposed, F-P01E2-1), not a staging capture or any live action.
