# D07 proposal v2 — static coordination review at 10216db

Scope: received `evidence/D07_PROPOSAL_V2_RECEIVED.md`, exact source `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce`, and prior proposal review. No implementation approval, tests, services, source edits or new authority assignment. D07 runtime remains open, as the current packet/handoff correctly say.

## Disposition

V2 addresses the six conceptual amendments: terminal no-effect rather than OPEN/absence; separate explicitly bound fingerprints; unknown write acknowledgements; seal-before-receipt order and contradiction hold; current-authority/protected-protocol boundaries; and recovery persistence before UI release. It names the existing Care/P01-E2 ownership and coordinator correctly. The concrete callable/schema remains subject to Care's agreement, as v2 itself requests.

Two sequencing details should be explicit before implementation. These are clarifications of the proposed repair, not additional findings in the current runtime:

### 1. Seal inside the canonical runner before its normal release

Proposal v2 lines 22-23 require the alias's claim still to hold its lease while direct keyed refusals continue to release OPEN. Current `admin_action_claims.run` catches a refused intent, calls `_release(..., OPEN, no_effect=True)` and rethrows at source lines 577-581; `_release` nulls the lease at 430-436. Only then does `admin_editor_commands.execute` catch `AuditUnavailable` at 129-132. Sealing in that existing alias catch cannot satisfy the stated ownership predicate.

Specify the alias-specific branch inside the canonical runner, before that generic release, using a trusted original-editor binding supplied by the alias. For a qualifying audit-intent refusal, it seals and confirms under its existing lease; the alias consumes the confirmed witness. Direct non-alias requests retain the OPEN/retry behaviour. If sealing is not confirmed, return a held outcome, never manufacture a terminal witness from the subsequently OPEN row. Do not reacquire a released claim merely to infer no effect from absent proof.

Suggested contract sentence: “For a bound admin alias, the canonical runner handles an intent refusal by attempting and confirming the seal before any OPEN release or exception escapes; it returns/raises the confirmed typed witness to the alias. The existing direct-key path continues to release OPEN.”

### 2. Make invalidation and terminal guards part of the atomic seal

Proposal line 20 lists state/reason/time/binding as the atomic writes; line 21 assumes the lease was invalidated. Current `_cas` predicates only on `_id` and `lease` (source 395-405), and the effect-marker transition at 558 has no state predicate. Merely writing `state=sealed_no_effect` while retaining the token would not fence that later marker. A subsequent generic release could also reopen a locally updated claim if the terminal state were not protected.

Specify an atomic predicate containing the exact non-null current owner, RUNNING state and absent effect marker, and an atomic terminal write that invalidates that owner's lease and expiry along with the immutable no-effect binding. Every takeover/effect/cleanup/settlement path must reject the terminal state; after sealing, do not invoke the generic OPEN release. Exact seal readback must confirm the invalidated ownership as well as state/reason/binding. A stale or uncertain owner remains held.

Suggested contract sentence: “The sealing CAS atomically writes `sealed_no_effect` and its immutable binding and clears/invalidates `lease` and `lease_until`; all subsequent transitions refuse terminal claims, and the sealed branch bypasses generic release/settlement cleanup. Readback verifies the same terminal binding and invalidated ownership.”

No further concrete semantic gap was identified in v2's listed scope. In particular, no new policy choice is needed to express these two implementation details.

## Records and stored evidence

The current packet at lines 17-27/310-316, build-record current disposition and HANDOFF next action continue to identify D07 as open/proposal-only. The interim `_release_refused` deletion remains in source and is not falsely presented as durable recovery. Earlier “repaired” wording stays under prior dated review-round history.

`verify_records.py` and its JSON confirm:

- newly stored e56053a review: 50/50 checksums, all 51 members byte-identical to the original resident pack;
- newly stored 37788f2 review: 43/43 checksums, all 44 members byte-identical to the original resident pack;
- earlier controlling decision manifest 9/9, earlier PR487 packs 34/34 and 51/51, current build-record checksum 1/1;
- all 1,428 prior review archive members unchanged;
- policy, permissions, admin alias implementation, generic editor implementation, hook, decision log, permission CSV/MD, gate register and accepted classification table byte-identical to 37788f2.

This subreview does not establish runtime repair of D07 or merge/acceptance readiness.
