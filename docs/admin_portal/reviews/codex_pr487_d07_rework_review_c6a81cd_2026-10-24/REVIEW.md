# Codex review — PR #487 at `c6a81cd`

**Verdict: REWORK**

This review covers the published PR head
`c6a81cd78aa365e318c3afc0a873494caf60fa84` and its stated base
`8a0b7bf4935c7be2f8d62f703c4bb57283e01828` only.  It does not approve a
merge, arm auto-merge, or authorize staging or production activity.

The three changes requested in the preceding review are substantially present:

- an already-associated alias claim now fences a direct caller before it can
  take, replay, release, settle, or seal that claim;
- canonical and association fields are schema-checked before an unsealed claim
  is treated as an absence result; and
- a present non-mapping proof container is held rather than interpreted as no
  proof.

However, one P1 protocol race remains.

## R-487-D07-04 — direct-first receipt-key collision

The new fence operates only after an alias-owned claim exists.  An editor
receipt id is a legal client `Idempotency-Key`, and a direct request can use it
after receipt admission but before the alias reaches `admin_action_claims.run`.

1. The direct request creates and completes an **unassociated** canonical
   claim under that key.
2. The later alias request sees the claim, compares its required association,
   and correctly refuses it as `409 admin_action_unresolved`.
3. The editor receipt is left pending without the alias association or target
   proof, even though the direct path was allowed to carry out the canonical
   effect.

This is reachable because alias admission is followed by awaited preflight and
target reads before the alias context variables are set and the canonical
handler is called.  The existing regression covers alias-claim-first ordering,
not this direct-first ordering.

### Independent reproduction

The disposable exact-head probe first ran the direct action with the editor
receipt id, then ran the admitted alias with the same payload.  It observed:

- direct result: success;
- stored claim: `completed` with no `association`;
- later alias result: `409 admin_action_unresolved`;
- no second effect or audit write during the held alias attempt.

The probe passed because it asserts that this unsafe behavior is reproducible;
it is not a passing product acceptance test.  See
[`evidence/direct_first_reproduction.md`](evidence/direct_first_reproduction.md).

### Required repair

Make editor-receipt ownership atomic at the shared idempotency namespace
boundary.  It is not enough to reject an existing associated claim.

The repair may reserve the admitted receipt identity before any awaited alias
work, or make the direct runner atomically reject a key reserved by an admitted
editor receipt before it inserts a claim.  Whichever design is selected must:

1. prevent a direct request from creating or executing an unassociated claim
   for a pending admitted editor receipt;
2. preserve direct idempotency behavior for keys with no such reservation;
3. leave a valid alias able to proceed, seal, or complete under its own
   association; and
4. use durable compare-and-set / uniqueness semantics rather than an
   read-then-write convention.

Add regression coverage for both orders:

- direct-success-first then alias; and
- direct audit-refusal-first then alias retry.

Each must prove no bypassed effect, audit intent, claim takeover, release, or
receipt stranding.  Retain the existing alias-claim-first collision test as the
opposite ordering.

## Evidence

| Check | Result |
| --- | --- |
| Exact-head D07 suites | 151 passed |
| Adjacent action/editor/audit regression suites | 224 passed, 14 skipped |
| Direct-first reviewer probe | Unsafe schedule reproduced as specified above |
| Stored prior rework pack | 3 of 3 checksums verified |
| Published CI for `c6a81cd` | Required visible checks green |

The local runs used an isolated source archive, a private loopback-only MongoDB
service, synthetic environment values, disabled lifespan/schedulers, and a
network guard.  They did not access staging or production.

## Current PR lifecycle state

At review close, PR #487 remains open with auto-merge off and is **BEHIND**:
published `main` is `c8b7f9361b59f3772ad609a1ebf51997f63a95f3`, while the PR
base is `8a0b7bf4935c7be2f8d62f703c4bb57283e01828`.  The current-main delta has
no path overlap with this PR, and a private merge-tree calculation was clean,
but neither fact transfers this review to a later integration head.  After the
P1 repair, rebuild on current `main`, run the relevant checks, and return the
new exact head for review.

## Not implied

This review does not establish P01-E2 acceptance, ADM-005 completion, APG-01
closure, runtime verification, deployment, or production authorization.
