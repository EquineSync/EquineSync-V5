# PR487 D07 canonical binding review — static contract intake

2026-10-24. Reviewed the supplied published-head snapshot `10216db42a0766d5659138f9d2b2bbbb2f2ec9ce` at `/private/tmp/equinesync-pr487-10216db/source`. This is an independent source/contract comparison, **not P01-E2's ACK, implementation acceptance, D07 closure, a source lease or permission to edit a route**. No tests, services, live provider operations or GitHub mutations were performed. Source remained read-only.

Verified inputs:

- Care `Shared_Contract_Amendment.md`: SHA-256 `42e0e09fc56e1fada36aa9978e6432196a9efdb56ff9b949925357d2c3e622ba`.
- `backend/core/admin_action_claims.py`: `185de45ca8b219fcf5d50cbd0928e0353986281b7a000ad3426eb7ce6ea8ee15`.
- `backend/core/admin_editor_commands.py`: `da50b30c081e905f622cc525a2c0b27ad4588ba9038dc7ab8696cd91730c8ce7`.

References below are line numbers in those exact snapshot files; `amendment` means the verified Care file. The source has no `sealed_no_effect`, `confirmed_not_applied` or `CommandNotApplied` implementation.

## Result and concrete scope dependency

The proposal is compatible as a future default-off contract. The snapshot does **not** already meet it. No unavoidable witness type/nullability contradiction was identified for the intended runner-backed aliases. A concrete integration dependency prevents assuming that all eleven admin registrations can opt in: **facility disable does not enter the canonical claim runner**.

`admin_editor_commands.py:62–65` defines exactly eleven registrations. `:68,87,117–126` binds and invokes the original route endpoint; setting `claims.alias_key` does not itself create a claim. `routes/admin_portal/portal.py:103–108,114–121,130` supplies `GuardedDB` to those routes and later installs aliases. `GuardedCollection.update_one` (`admin_editor_commands.py:18–35`) adds a record CAS/proof; it does not invoke `claims.run` or create/seal a claim. Thus the disable exception below is real even through the alias wrapper.

| Adapter / action | Canonical action | Canonical route evidence | Runner |
|---|---|---|---|
| `admin_facility_editor / edit` | `admin.facility.updated` | `facilities.py:455–459` | Yes |
| `admin_facility_status_editor / disable` | `admin.facility.disabled` | `facilities.py:520–532`: direct `audit.required_action`, then update | **No** |
| `admin_facility_status_editor / reenable` | `admin.facility.reenabled` | `facilities.py:580–584` | Yes |
| `admin_support_editor / status` | `admin.portal.support.status_change` | `support.py:246–251` | Yes |
| `admin_support_editor / assign` | `admin.portal.support.assign` | `support.py:305–310` | Yes |
| `admin_support_editor / notes` | `admin.portal.support.add_note` | `support.py:347–352` | Yes |
| `admin_user_action_editor / approve` | `admin.user.approve` | `users.py:466–470` → shared runner `:202–203,250–254` | Yes |
| `admin_user_action_editor / reject` | `admin.user.reject` | `users.py:484–488` → same | Yes |
| `admin_user_action_editor / request-info` | `admin.user.request_info` | `users.py:501–504` → same | Yes |
| `admin_user_action_editor / suspend` | `admin.user.suspend` | `users.py:546–551` → same | Yes |
| `admin_user_action_editor / reactivate` | `admin.user.reactivate` | `users.py:563–567` → same | Yes |

**Builder ACK must enumerate enabled pairs.** Every enabled pair needs a real canonical seal path. If disable is excluded, give its explicit held compatibility behavior and remaining D07 acceptance status; removing `_release_refused` must not silently reinstate deletion or convert its audit exception into a fabricated canonical witness. If adding a canonical path requires an additional route seam, identify it through G3 before editing an unlisted file. This finding does not reject the proposal's semantics or grant route mutation authority.

## Witness representations the builder must ACK

The field table at amendment `:83–107` is workable with these exact source mappings and qualifications:

- `receipt_id` and `proof_key` are the exact editor row `_id`; editor `identity()` hashes actor/barn/adapter/action/request (`editor_commands.py:33–36,54–56`). Alias proof keys use it (`admin_editor_commands.py:119–124`; claims `:489–492`). Both are native lowercase 64-hex strings.
- Editor request/context/base bounds match `editor_commands.py:39–50`. Its persisted context has **four** keys including adapter; `model_dump()` materializes optional subject/record defaults as explicit null (`:369,398`). A missing key on a stored/corrupt row must still fail validation, not be repaired to null. Facility edit's `record_id` is explicitly null; other aliases use action-specific record strings (`admin_editor_commands.py:90–91`).
- `actor_id` and `barn_id` must be copied from the stored receipt. Barn means the receipt's resolved actor barn, **not the administrative target barn** (`editor_commands.py:54–56`; `tenancy.py:25–33` falls back to `primary`). These helpers do not themselves enforce every offered 1–256/nonblank bound; builder must ACK supported native data or return a concrete bound amendment. Do not stringify malformed values or substitute current-reader identity.
- `claim_id` = native stored canonical `_id`; `action_id` = native stored `action_id`; `canonical_action` = stored `action`; `canonical_fingerprint` = stored `fingerprint`. The runner constructs `_id` as a SHA-256 digest and `action_id` as UUID hex (`admin_action_claims.py:121–122,477–495`), so both already fit the offered string bounds. The prohibition on a hash-derived **replacement** must not be misread as forbidding copying the existing native digest `_id`.
- `resource_type` / `resource_id` come from the exact canonical row (`claims.py:489–495`). Facility/user runner IDs are their route IDs; support canonical `resource_id` is `ticket["id"]`, while editor `context.subject_id` is the opaque ticket reference (`support.py:218–219,246–249`; `recovery_admin_editors.py:23–29`). Do not require those two strings to equal. The claim runner admits `Optional[str]` and persists the field explicitly (`claims.py:456–457,489`); the offered explicit-null-only rule is compatible. Native field limits still need builder confirmation.
- Editor/canonical fingerprints are different stored values and must never be conflated. Canonical `reason="intent_refused"` and exact timezone-bearing `sealed_at` are new stored seal fields, not facts that exist at this head. The existing clock formatter yields an ISO string with timezone (`claims.py:113–118`), but a new seal timestamp must be persisted once and read back unchanged. ACK closed keys, strict types, 8192-byte witness and 2048-byte compact proof bounds, and no coercion/normalization.

## Required concrete P01-E2 ACK checklist

1. **Callable and admission.** Name the exact enabled pairs above; implement/ACK `async confirmed_not_applied(db, user, receipt_row) -> dict | None` with a detached stored row and no callback arity guessing. `not_applied=None` leaves other registrations alone. Confirm current authorization precedes both read-only observers and that a deleted receipt remains 404. Current registration has only `reconcile` (`admin_editor_commands.py:138–153`); no such opt-in exists yet.

2. **Unique canonical selection.** State the precise unique identity lookup or bounded duplicate-detection algorithm. Canonical `_id` has database uniqueness, but `proof_key` is just a stored field (`claims.py:478,489–497`) and the supplied source establishes no unique `proof_key` index. `find_one({proof_key: receipt_id})` cannot establish uniqueness. Validate the full immutable receipt/claim association; multiple candidates, wrong actor/action/resource/fingerprint or a recognized malformed seal hold. Do not recompute the editor fingerprint or select a replacement claim from current form/target data.

3. **Stored-row and ContextVar binding.** Current execution recomputes only the receipt locator and sets a **string** `alias_key` (`admin_editor_commands.py:119–124`; `claims.py:99–101`); no original receipt association is stored in the canonical claim (`claims.py:489–495`). ACK the exact readback of the acknowledged receipt, its detached full association, how that association becomes immutable canonical evidence, and a ContextVar token reset in `finally`. Missing/unconfirmed binding must stop before the alias canonical path. Current `finally` resets tokens correctly (`admin_editor_commands.py:129–135`); retain that property on every new failure path.

4. **Positive observer adaptation is required.** `reconcile(user, context, receipt)` is read-only today, but `admin_editor_commands.py:141–152` implicitly returns `None` for a falsey proof or wrong subject ID and defaults missing `ok` to true. Therefore it cannot receive an unqualified “already has strict semantics” ACK. Explicitly distinguish successful authoritative **absence of the receipt-key proof** from a present malformed/mismatched proof; the latter raises/holds. Return only validated `state="completed"` plus nonempty bounded result for positive proof. Target/read failure holds. Keep audit outcome unknown separate from domain proof; `:146–152` must not erase confirmed effect merely because audit completion is not confirmed.

5. **True terminal seal and stale-owner fence.** ACK a lease- and state-conditioned `sealed_no_effect` transition only for the exact bound alias's confirmed intent refusal before any possible effect, with persisted reason/timestamp and invalidated ownership. Prove late/stale owners cannot mark an effect, take, release or settle it. Today `_take` accepts any non-live-running state (`claims.py:410–427`), `_cas` matches only ID/lease plus optional conditions (`:395–407`), release/finish lack terminal-state exclusion (`:430–442`), and `run` sends any non-completed existing row to `_take` (`:504–509`). All these seams require explicit terminal treatment; adding a state constant alone is insufficient. Preserve refusal of seal when a prior effect marker/evidence exists (`:511–522,556–583`).

6. **Uncertain seal write and exception order.** ACK exact readback after both normal and raised/uncertain seal writes. Emit `CommandNotApplied` only from a confirmed stored seal, then independently re-read it via the callback and compare detached witnesses. A failed confirmation raises/holds and must still bypass generic OPEN release and settlement. Current `_cas` swallows write exceptions into false (`claims.py:395–407`) and the broad runner catch releases to OPEN/UNCERTAIN (`:577–583`); these are concrete adaptation seams. Retire receipt deletion `_release_refused` (`admin_editor_commands.py:42–60,129–132`) in the same canonical adoption change.

7. **Contradiction/readback protocol.** ACK that positive and seal lookups are both observations before terminal receipt writes, including typed refusal, recovery, fresh success, stored completed/rejected rows and terminal readback. Unknown evidence holds; seal plus positive proof yields held `integrity_review`, never success/retry. Canonical seal confirmation must continue to hold on a raised/uncertain shared receipt write and on concurrent opposite terminal state. Cross-collection observation alone is not the canonical stale-owner fence. Shared wrapper implementation remains Care-owned (amendment `:45–67,131–140`).

8. **Separate existing no-op/direct behavior and qualification.** `claims.NoEffect` is a different outcome: prepare detects an already-desired state, releases OPEN and returns its receipt (`claims.py:104–110,531–535`; user path `users.py:215–217`). The alias stamps its ordinary positive marker on `_noop` (`admin_editor_commands.py:127–128`). Do not convert this into `intent_refused` or seal it. Keep direct keyed canonical refusals' agreed OPEN/retry behavior separate from bound-alias seals (`claims.py:130–152,577–581`). Supply concrete canonical/alias test filenames and planned cases for this inventory, duplicate/malformed evidence, exact bindings/nulls/bounds, unread/uncertain stores, terminal/stale owners and direct/no-op preservation. This review has run none of them and grants no acceptance from test presence.

**Disposition:** send this checklist to the existing P01-E2 builder through the authorized G3 coordination path for ACK or concrete amendment. The canonical schema can support the proposal; the ten-versus-eleven runner coverage and the explicitly identified implementation seams remain unresolved until that owner responds and later implementation evidence is reviewed.
