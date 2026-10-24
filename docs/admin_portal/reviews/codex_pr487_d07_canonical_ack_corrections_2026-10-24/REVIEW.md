# PR #487 — canonical D07 ACK reconciliation

24 October 2026. **Two canonical corrections are required before admin opt-in or joint implementation approval. Care's default-off local implementation may continue under the received G3 release.** No amendment to the accepted Care shared contract or new Founder decision is required.

Reviewed ACK SHA-256 `9f229a58b5991acb077de923043d65735520be528d221352cfedd6eb0935a707` against Care amendment `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`, manifest `a1d2b7986b3a5e8ac1fe42bba6171266a16ca8446e94dbec773ace2abe01b5b1`, the prior canonical-binding review, and G3's release/clarifications. Received documents are preserved unchanged in the evidence pack. The two issues below concern written implementation commitments; they are not claims about a new code head.

## D07-ACK-01 — validate the candidate before declaring no seal

**Location:** Received_Canonical_ACK.txt item 3, lines 59–66. Care contract section 1, lines 40–41.

The ACK returns None for every single nonsealed row, but limits validation to sealed rows. An unknown state, wrong canonical identity/mapping or malformed present binding can consequently look like authoritative absence. If the positive observer reports completion, this could permit a terminal answer despite unresolved contradictory evidence.

**Required correction:** After unique selection, classify and validate the candidate's applicable identity, self-consistency, canonical mapping and recognized state before returning None. Validate any present binding even on a nonsealed row. Preserve the distinction between a legitimate legacy nonsealed row without binding and a present invalid binding. A sealed row requires its complete, matching association and terminal evidence.

| Observation | Allowed result |
|---|---|
| Successful lookup, zero candidates | None; no matching seal observed |
| One valid recognized nonsealed candidate, no legacy binding | None after applicable validation; do not invent a mandatory alias binding for legacy/direct claims |
| One valid recognized nonsealed candidate with binding | None only after validating that binding and association |
| Unknown/malformed state, inconsistent identity/mapping, present malformed/mismatched binding | CommandEvidenceUnavailable / held |
| Two candidates or read failure | CommandEvidenceUnavailable / held |
| One exact valid sealed candidate | Validated witness |

None still means absence of a matching seal, never proof that no effect occurred. Keep the separate positive observer and its strict missing-versus-malformed boundary.

## D07-ACK-02 — refuse an unbound alias before the canonical call

**Location:** Received_Canonical_ACK.txt item 4, line 77. Care contract section 3, line 107.

The ACK lets a missing/unacknowledged/mismatched receipt set no binding and reach the canonical runner as though it were a direct request. Describing what happens on audit refusal is insufficient: with healthy audit, that path can perform the canonical action without the required alias association.

**Required correction:** The alias adapter must stop before invoking the canonical handler/runner when the stored row is unread, missing, not pending, malformed, mismatched or otherwise unconfirmed. No canonical claim acquisition, action-intent, domain effect, retry grant or fabricated witness follows. Keep the attempt held. Do not downgrade alias provenance because the binding is absent.

Preserve true non-alias direct-key OPEN/refusal/retry behavior. Set both ContextVars only for an admitted binding and retain each token's finally cleanup on success, exceptions, cancellation and nested/sequential calls. This correction does not ask for another action or a replay to determine the result.

## Test obligations — all Not run in this review

In the builder's proposed `backend/tests/test_admin_action_claims_d07_p01e2.py`:

- Table-driven no-candidate, valid legacy nonsealed/no-binding, valid nonsealed/matching-binding and valid seal controls.
- Nonsealed malformed/unknown state, inconsistent claim identity, wrong action/resource/actor mapping, and each present malformed/null/mismatched binding must hold, not return None.
- Duplicate candidates and failed reads hold; positive-proof-plus-unread/malformed seal evidence never yields completion or retry.
- Retain seal-before-release, every terminal transition fence, stale-owner overlap, raised-write readback and actual direct-key/no-op controls.

In `backend/tests/test_admin_editor_not_applied_p01e2.py`:

- With a healthy canonical backend, inject each receipt admission failure and assert **zero canonical-handler/runner calls, claim acquisitions, canonical action-intents and domain effects**. Merely observing an error response or testing audit-down is insufficient.
- Confirm an admitted exact stored row still follows the normal canonical path; no normalized-input fingerprint replacement.
- Check ContextVar restoration under cancellation, nested and sequential calls; no binding leaks into another attempt or actual direct request.
- Exercise all eleven aliases, including facility disable after its agreed claims.run conversion; preserve its step-up, validation, critical class, already-disabled conflict, audit/receipt semantics and direct-key 428 behavior.
- Keep the prior shared/alias evidence matrix, uncertain-write and lost-response cases, strict positive observer, and unchanged legacy/protected/domain protocol controls.

Test presence and scenario names are not execution evidence. Return actual collected inventory, exact commands/environment, raw outcomes and source pins at the integrated head. Shared fake tests alone do not prove real-driver terminal exclusion.

## What the ACK otherwise resolves

The ACK supplies field-source mappings without changing Care's schema, bounded duplicate detection, strict positive observer adaptation, all eleven opt-ins with the facility-disable seam, separate direct/no-op handling, terminal fencing commitments, concrete canonical test paths and publication order. These are compatible design commitments, not verified implementation. The remaining two clauses must be corrected against the unchanged shared contract.

G3's release reserves Care's four shared paths and retains the existing Claude P01-E2 writer for canonical files, tests and facility disable. This reviewer does not issue a second lease or start another writer. The local predecessor `0aec343d297675acc2b979badab387bb145a98f9` has the stated shared hashes; those files are newer than published main. Predecessor qualification/publication or a separately reviewed transplant must precede a main-target shared PR. Claude consumes only the shared change actually merged to main.

## Current review state

Published #487 remains `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce` on main `e19b538c7907c6d3d770d3162ea94e00f8db482b`. All six reported checks succeeded; auto-merge is off. D07 remains open; D02/D06/D08 dispositions are unchanged. Care local default-off implementation can continue under G3's release while Claude incorporates these corrections. Canonical opt-in, joint implementation approval and D07 closure remain held pending exact integrated evidence.

No product source, received input, governance register, PR approval/merge setting, service or deployment was changed. No message was sent to another chat. No new runtime test was appropriate for this unchanged code head; this was an independent contract reconciliation.
