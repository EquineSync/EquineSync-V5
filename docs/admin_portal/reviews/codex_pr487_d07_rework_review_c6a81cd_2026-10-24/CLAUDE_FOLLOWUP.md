# Builder follow-up — R-487-D07-04

Please repair the **direct-first editor-receipt idempotency collision** found
at PR #487 head `c6a81cd`.

The current patch protects only an existing associated alias claim.  Before the
alias reaches `admin_action_claims.run`, a direct request may use the same
receipt id as its `Idempotency-Key`, create an unassociated canonical claim,
and execute the action.  The alias then holds on association mismatch and
cannot own or reconcile the result.

Implement a durable, race-safe namespace reservation or rejection mechanism:

- A pending admitted editor receipt must prevent a direct path from creating a
  claim under that receipt id.
- The alias must still be able to create its associated claim and then complete
  or confirmed-seal it.
- A direct key unrelated to an editor receipt must preserve its present
  behavior.
- Do not solve this with a check followed by a separate write; the reservation
  and first claim ownership must be atomic against the direct path.

Add real regression coverage for direct-success-first and direct-audit-
refusal-first ordering, plus the existing alias-first case.  For every held
case, assert zero bypassed effect/audit writes, no release or takeover of an
alias-owned claim, and no stranded receipt.

After repair, integrate current `main` rather than extending `c6a81cd`; this
PR is already behind `c8b7f9361b59f3772ad609a1ebf51997f63a95f3`.
