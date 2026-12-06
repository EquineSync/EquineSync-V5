# Codex review — PR #487, D07 integration

**Verdict: REWORK**

| Item | Value |
|---|---|
| PR | https://github.com/rianray2012-coder/EquineSync-V5/pull/487 |
| Reviewed head | `eb46a4a4c6b1621e13031baca3056460736a2bb6` |
| Base / current `main` at review | `098fe3308b18069ecb9dcabdaf7bcfec9b1fe05d` |
| Auto-merge | Not armed; leave it off |
| Scope | P01-E2 D07 integration of the merged Care shared default-off contract |

The ordinary focused tests pass, and the Care shared files are byte-identical to the reviewed base. However, three independently reproduced D07 evidence/dispatch defects remain. They violate the agreed fail-closed behavior, so this head is not ready to merge.

## Blocking findings

| ID | Priority | Location | Finding |
|---|---|---|---|
| R-487-D07-01 | P1 | `backend/core/admin_action_claims.py:565-571,642-651` | A direct request can reuse an alias receipt's legal 64-character idempotency key, take an existing **open** alias claim, and then terminally seal it after a direct audit-intent refusal. The seal branch tests the stored claim's `association`, not whether the *current request* entered through an admitted alias. This crosses the two protocols and turns a retryable alias precondition refusal into `sealed_no_effect`. |
| R-487-D07-02 | P1 | `backend/core/admin_editor_commands.py:80-97` | `confirmed_not_applied` compares a present association to a new association reconstructed from the candidate claim. A malformed canonical field copied consistently into both passes the equality check. An unsealed claim with an invalid `fingerprint` and equally invalid `association.canonical_fingerprint` returns `None` instead of holding. `None` is the authoritative absence result, so strict association validation must happen before it is returned. |
| R-487-D07-03 | P2 | `backend/core/admin_editor_commands.py:185-187` | A present `_editor_command_proofs: null` is treated as if the field were absent. On the real router/Mongo path, receipt GET returns `200 pending` rather than a held integrity response. Present-null is malformed evidence under the agreed missing-versus-null rule. |

### R-487-D07-01: direct/alias collision

Reproduction used the submitted runner and its actual audit implementation:

1. An admitted alias request reaches an ordinary precondition refusal, leaving its associated claim `open` as intended.
2. A direct request by the same actor uses the alias receipt id as its legal `Idempotency-Key`, with matching action, target, and payload.
3. A fail-closed audit-intent write is refused before effect.
4. The direct request raises the expected audit exception, **but the stored alias claim becomes `sealed_no_effect`**. A healthy alias retry is then refused as closed.

The direct route must never inherit alias-only sealing semantics. Prefer an explicit protocol fence before takeover: if the current request has no admitted alias binding and the existing claim contains any association (including malformed/null association), hold it before audit or effect. Conversely, make seal eligibility depend on the current admitted alias binding, not merely on a persisted association. Add a regression that proves zero audit/effect writes, unchanged `open` claim, and no alias terminal witness for this collision.

### R-487-D07-02: schema validation before "no seal"

The existing test suite checks changed/missing/reordered association fields, but not a self-consistent malformed canonical field. The independent probe changed both `claim.fingerprint` and `claim.association.canonical_fingerprint` to `not-a-sha256`; the claim id remains self-consistent because the claim digest does not include the fingerprint. The current observer returns `None`.

Before either a nonsealed `None` or a sealed witness can be returned, validate the complete closed association as a schema, not only as an equality relation:

- exact sixteen keys and order;
- the validated editor half from the stored receipt;
- claim id, action id, canonical action, resource type/id, proof key and fingerprint with the agreed strict types, bounds, hashes, nullability, and exact source relationships;
- the candidate's corresponding native fields.

Do not rely on `_not_applied_witness` for this: it runs only after a sealed witness is assembled, while the unsafe result here is the unsealed `None` path. Add mutations for invalid/self-consistent canonical fingerprint, canonical action/resource fields, and resource id bounds on an unsealed associated candidate.

### R-487-D07-03: absent versus explicit null proof container

The reconciler should distinguish:

```python
if "_editor_command_proofs" not in row:
    return None
proofs = row["_editor_command_proofs"]
if not isinstance(proofs, dict):
    raise CommandEvidenceUnavailable(...)
if receipt["_id"] not in proofs:
    return None
```

Then retain the existing strict validation of the selected proof. Add an end-to-end router/Mongo test that stores an otherwise-valid pending receipt and an explicit target `_editor_command_proofs: null`; receipt GET and repeat POST must hold before canonical handler, runner, audit, claim, or domain effect.

## Non-blocking note

`_seal` also updates `updated_at`, while prose says it writes "only" terminal state, reason, seal time, and cleared lease fields. The additional timestamp is reasonable, but narrow the prose or explicitly list it so the documented write-set is precise.

## Evidence independently checked

| Check | Result |
|---|---|
| Published PR identity | Open, mergeable; head and base match the values above; auto-merge is null/off |
| GitHub required checks | Backend collectability, backend known-failure gate, frontend components, frontend build, and Vercel preview all succeeded at review time |
| Care shared source identity | `backend/core/editor_commands.py` and `frontend/src/hooks/useRegisteredEditor.js` each match base `098fe330` byte-for-byte |
| Submitted focused D07 suites | 121 passed |
| Related claims/editor/audit/facility regression group | 224 passed, 14 skipped |
| Independent contract probes | 4 expected-safety assertions failed, reproducing the three findings above; the fourth is the direct static predicate that leads to the router result |

The probe runs used an isolated local MongoDB instance and an exact `git archive` source snapshot. They made no edits to the submitted branch, remote repository, staging, or production.

## Not established

This review does not accept P01-E2, complete ADM-005/APG-01, authorize staging or production, or approve/arm/merge the PR. A new delta head needs review after these repairs.
