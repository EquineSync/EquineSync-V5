# Codex delta-3 review — PR #487 at `37788f2`

**REWORK — three P2 findings remain: R-487-D02, R-487-D06 and R-487-D07. R-487-D08 is resolved within the examined repository callers. Keep auto-merge off.**

24 October 2026. Technical review of P01-E2; no Founder acceptance, ADM-005 completion, APG-01 closure, permission expansion, staging verification or production authority.

| Identity | Verified value |
|---|---|
| PR | [EquineSync-V5 #487](https://github.com/rianray2012-coder/EquineSync-V5/pull/487) |
| Reviewed head | `37788f201517209a20ee8a4184107a517bdd1192` |
| Tree | `af0ee3f14856bd835023f95eda068334692a3f3e` |
| Previous reviewed head | `e56053a054bd09bce419aaf02f71a4e6b7b5bbde` |
| Base / observed main | `e19b538c7907c6d3d770d3162ea94e00f8db482b` |
| Source integrity | 3,449 tracked blobs checked; zero mismatches |

The review tests the new delta and its integration with the real assembled application using a private disposable MongoDB. The D07 document is reviewed as a proposal, not as implemented behavior. The earlier review's closed findings are not reopened without new evidence.

## Findings

### R-487-D02 — P2: historical fee settlement still reads current platform defaults

**Location:** `backend/routes/admin_billing_actions.py:2079–2085` and `2093–2101`; dependency `backend/core/barn_platform_fee.py:102–107,133–142`.

Passing the original plan time fixes the activation-boundary counterexample, but `resolve_barn_fee_policy` still calls `default_policy()`, which reads the current environment. A scheduled assignment or default-policy assignment completed after a configuration change can therefore write later defaults into a historical ledger entry under its original timestamp.

**Independent real-Mongo reproduction:** start with platform defaults 75 basis points / 2,500-cent cap, schedule an override for later, and lose the acknowledgement after the barn update lands but before ledger settlement. Change the synthetic defaults to 100 / 3,000 and advance the billing clock across activation. Same-key retry returns 200 and inserts an entry with the original `created_at`, `scheduled: true`, but `effective_bps: 100` and `effective_cap_cents: 3000`. The persisted original plan's previous effective defaults are 75 / 2,500. The otherwise identical unchanged-configuration control records 75 / 2,500 correctly.

Evidence: `evidence/root/historical_config_True.json`, `historical_config_False.json`, and parametrized `test_barn_historical_asof_configuration` in the included reproduction source (test identifiers are also in JUnit).

**Repair:** freeze the fully resolved historical effective terms, including the applicable default/configuration version, in the immutable first plan at the intended time. Settlement must use those frozen terms. Keep the receipt's live `current` observation separate. Do not invent historic terms for an older incomplete plan; reconcile from reliable retained evidence or explicitly hold/report the missing historic value. Retain the new plan-derived user/facility after-state distinction.

**Regression required:** lost acknowledgement plus changed default configuration before reconciliation, both scheduled and default-policy assignments; unchanged-config activation control; later live state must not replace the historical result.

### R-487-D06 — P2: an old ObjectId does not establish original reset membership

**Location:** `backend/seed_data.py:19–33`, used at `55–57`.

The new predicate excludes same-second ObjectIds and undated non-ObjectId rows, fixing those earlier counterexamples. It still treats an ObjectId's generation time as evidence that the document existed before reset. An ID can be allocated before a request is inserted, including a delayed insert or retry. No clock skew is needed. The ObjectId branch also ignores a later explicit `created_at`.

**Independent real-Mongo reproductions:** preallocate an ObjectId ten seconds before the reset, then insert the document after the reset starts with `created_at` after that start. (1) Insert immediately before the first delete is delivered: reset returns 200 and deletes the new row. (2) Have the delete raise before acknowledgement, retain its query, let reset return 503, insert that row, then deliver the pending delete: it deletes both the original row and the new one (`deleted_count: 2`). Both schedules use aligned clocks and leave `new_record_survived: false`.

Evidence: `evidence/root/seed_preallocated_during_first_delete.json`, `seed_preallocated_late_delete_after_error.json`, reproduction source and JUnit. Passing reproduction assertions confirm the defect; they do not approve the reset.

**Repair:** establish actual fixed membership/version or a writer-enforced reset epoch/exclusive maintenance boundary. Client-generated IDs and caller timestamps cannot supply that boundary. If the supported topology and writers cannot provide it yet, refuse the destructive reset until a safe boundary is established. Preserve the existing audit history and uncertain same-key hold. Do not substitute another sequential scan or claim a snapshot/transaction guarantee on standalone MongoDB.

**Regression required:** preallocated IDs and delayed inserts, including a delete delivered after the error response, plus the now-passing same-second, ambiguous-age and original-record controls.

### R-487-D07 — P2: durable refusal recovery is still unimplemented; amend the proposal

**Unchanged runtime location:** `backend/core/admin_editor_commands.py:42–60`, especially receipt deletion at `56–60`. The builder correctly leaves this finding open. No shared editor or hook implementation changed. This round does not claim a new runtime D07 reproduction; the unchanged deletion preserves the previously established lost-acknowledgement/lost-response recovery gap.

The proposed durable terminal receipt is the right direction, but the proposed semantics are not yet agreed. `evidence/policy/D07_PROPOSAL_REVIEW.md` provides detailed source anchors and ownership references. Required amendments:

1. **Seal a terminal canonical no-effect result.** An `OPEN` claim without a marker is retryable: `_take` can admit it again. Absence of a domain proof is not a terminal non-effect witness. Seal the identity with an ownership/lease-aware conditional write that excludes any possibly started effect and fences every stale owner from executing later. Merely adding a reason to OPEN is insufficient.
2. **Bind distinct fingerprints.** The editor hashes `{context, data, base_version}`; the canonical claim hashes its route payload. They are not equal. Persist server-constructed immutable linkage with both fingerprints and the receipt/request/actor/barn/adapter/action/context/base and canonical claim/action/resource/proof identity. Validate each fingerprint against its own representation. Receipt GET must not depend on current form data or store raw private payloads just to reconstruct a hash.
3. **Treat lost acknowledgement as unknown.** A terminal write may have landed. Do not promise that the receipt necessarily stayed pending. Read back the exact bound terminal record before presenting confirmed rejection; a missing or failed read never permits another effect.
4. **Specify ordering and races.** Seal the canonical terminal non-effect result, then conditionally transition the matching pending receipt. Never overwrite completed. A positive proof follows normal completion; contradictory positive proof and terminal non-effect evidence must be held for integrity reconciliation. GET performs no domain effect. Historical deleted receipts cannot silently be repaired from absence.
5. **Preserve authority and protocol boundaries.** Retain current-authority checks for POST and GET. The existing `protected_receipt_handler` owns its complete response protocol; do not add a generic fallback after it. Use an explicit default-off opt-in for the intended legacy admin registrations and preserve other registrations.
6. **Persist recovery state before releasing the UI.** Preserve form and baseline, await removal of the pending marker from private recovery storage, recheck current context/attempt identity, then clear UI pending. Save failure or a stale response stays held. Retain request/adapter/action echo checks.

Existing ownership records name **Care as the shared editor/hook writer**, with the P01-E2 builder retaining admin adapters and canonical claims. Coordinate the exact callable/schema overlap through the existing G3 coordinator; a new blanket Founder policy decision is not required. This review sends no message or work instruction to another chat.

Future verification must include terminal-write lost acknowledgements before/after landing; reload GET; same-request POST; mismatch/current-authority refusals; stale-owner effect attempts after sealing; completion/rejection races; recovery-save failure; stale UI results; and unchanged legacy/protected protocols. These are requirements, not tests claimed run here.

## What is resolved or retained

- **R-487-D08 resolved, bounded to known callers.** Headerless requests return 428 before claims, audit or effects. Losing the whole refusal and retrying still produces zero notes. With an explicit caller-known key, losing the whole successful response and retrying produces one note. Actual admin UI aliases already pass their receipt identity. No additional active direct HTTP caller requiring migration was found in the examined frontend/operator source; unidentified external clients are outside this evidence.
- The keyed fixture wrapper does not retry, preserves explicit keys case-insensitively, and gives distinct intended operations distinct keys. Raw-client identity tests remain unwrapped. Seven independent wrapper tests passed. Fixture compatibility is not presented as proof about arbitrary external callers.
- Original D02 activation crossing now passes when configuration is unchanged; user/facility after-state is based on the action's own plan, with current observations separately named.
- The suspend cutoff improvement and the separate pre-existing refresh-token schema mismatch remain bounded as recorded. Payout retry wording is corrected. Neither establishes session invalidation beyond the tested behavior.

## Verification and limits

| Independent check | Measured result |
|---|---|
| Four focused application suites, assembled routes and private real Mongo | 47 passed |
| Related isolated backend selection | 421 passed, 20 skipped, 1 live deselected |
| Independent identity / historical-default / reset schedules | 6 passed: three controls and three defect reproductions |
| Independent keyed-wrapper tests | 7 passed |
| Controlling decisions / earlier stored review packs / build checksum | 9/9, 34/34, 51/51, 1/1 |
| Previous review archive members | 1,428 byte-identical to `e56053a` |

Selections overlap; these are not a unique aggregate test count. The 421-pass selection blocks sockets and skips database-required fixtures. The 47-pass run and six independent probes use a private loopback Mongo on port 27187, fresh synthetic environments, disabled application lifespan/schedulers, and blocked other network connections. That private Mongo is stopped after review; the builder checkout and shared Mongo are unchanged. No new Jest/browser/provider/staging/production run was performed. D07 UI consequences and proposal semantics are source review, not browser evidence.

The current GitHub snapshot and timestamp are retained in the pack. At the final snapshot, five reported checks were successful and the backend known-failure gate was still in progress; head/base/main remained as above, auto-merge null. REWORK is based on the independently reproduced defects and the open D07 implementation, regardless of eventual CI outcome.

Policy/permissions, the shared editor and hook, accepted decision log, permission matrix, gate register and approved 77-row table remain unchanged from `e56053a`. The unsupplied delta-2 review pack is honestly marked pending in the builder records; supply the previously delivered pack with this review and store it at the next substantive records touch. Do not add a pack-only commit to an otherwise reviewed head.

## Non-blocking wording

- `_apply_user_mutation` at `backend/routes/admin_portal/users.py:197–198` still says a key may be “minted … returned.” Update it to the caller-supplied key / known alias receipt contract. A 428 suggestion does not start an action.
- `seed_data.py:6` still promises an empty workspace, while the revised contract intentionally retains ambiguous records and returns `records_left`. Align the description after the membership repair; do not imply a complete reset from `ok: true` alone.

Return the new exact head/base, measured counterexample regressions and amended D07 contract/implementation for review. Technical approval, merge, Founder acceptance and deployment remain separate steps.
