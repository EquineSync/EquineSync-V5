# Horse-ledger access: grants, redaction, revocation, and transfer of care (FD-2026-09-09-27 and FD-2026-09-09-28)

Status: `BUILT` — founder decisions, 10 Sep 2026. FD-27 generalises the FD-08 leasee grant (`docs/LEASEE_ACCESS.md`) into a horse-ledger access model with grant categories, a listing state, identity-only redaction, a no-hide rule for material records, non-retroactive revocation, and a reasoned, owner-approved custodian removal. FD-28 makes the horse's owner the party who sees everything about the horse and decides who else does. The model is `core/horse_ledger_grants.py`; the surfaces are `routes/horse_ledger_grants.py`; the owner view is `routes/horse_ledger.py`; the tests are `backend/tests/test_horse_ledger_grants.py` and `backend/tests/test_owner_sees_everything.py`.

## FD-28: the owner sees everything

The horse's owner (any owner field on the horse) reads the full ledger: identity including microchip, tattoo, and registry numbers; every care-profile section including stall and bedding, handling and behavior, and the staff-facing keys; equipment; service providers; medications with their logs; vet records; injuries; wellness; daily checks; alerts; and the ledger history. The owner-summary and the owner's own care requests carry the manager's note. The per-horse owner-visibility policy and the barn template still exist and still shape the passport-transfer care snapshot handed to a new owner, but they no longer narrow what the owner sees; their write responses say `applies_to_owner: false`.

The retained boundary is platform internals only: Stripe-shaped identifiers are scrubbed from every string on the way out, for the owner as for staff. The owner ledger carries no other person's private data, so nothing else is withheld.

## FD-27: who else may read the ledger

| Category | Granted to | Needs the horse listed |
| --- | --- | --- |
| `provider` | `veterinarian`, `farrier`, `service_provider` accounts | no |
| `prospective_trainer` | `trainer` accounts | for sale or lease |
| `boarding_facility` | `admin` (barn owner) or `barn_manager` accounts | for sale or lease |
| `prospective_buyer` | any client or facility account | for sale |
| `prospective_lessee` | any client or facility account | for lease |

- **Who may grant.** The horse's owner, its assigned trainer, the barn owner (`admin`), or a barn manager. Nobody else, and never a custodian the owner has removed from the horse.
- **Listing.** `horses.listing.state` is one of `not_listed`, `for_sale`, `for_lease`, `for_sale_or_lease`, set by the owner or a barn owner or manager (`PUT /horses/{id}/listing`, audited as `horse_listing.updated`). The prospective categories are refused until the horse is listed accordingly. Providers never need a listing.
- **Cross-barn.** Prospective parties are usually outside the barn, so FD-27 grants are not barn-bound; a pending email grant activates when an account with that email and a role the category admits is created, in any barn.
- **Redaction: identity only.** A grantor may redact `owner_identity` (owner ids, ownership structure, owner contact), `billing_identity` (insurance, purchase price, billing identifiers), and `emergency_contacts`. That is the whole allowlist.
- **The no-hide rule.** No owner, trainer, or other user may remove or hide information material to a buyer, lessee, or trainer. A grant request naming anything outside the allowlist (`health`, `farrier_history`, `daily_checks`, a field name, anything) is refused with the rule's text, and the granted view always carries every material record section: the care profile, medications, vet records, injuries, wellness, farrier history, provider visit notes, daily checks, alerts, equipment, and service providers. A farrier record of foundering or repeated abscesses reaches a prospective buyer whatever the seller would prefer.
- **The granted read.** `GET /horses/{id}/ledger-view` composes the view for a grantee from the grant row (the least-redacted grant wins when there are several); a grantor previews exactly what a grantee sees with `?grant_id=`. Provider grants also fold into the RF10 provider reads (`core/provider_access.py`): the provider centre, care routes, and horse reads follow them, with the grant's identity redactions applied to the horse document.
- **Revocation is owner-controlled and not retroactive.** The owner may end any grant at any time; a trainer only the grants they issued; barn owners and managers any. Ending access stops forward reads only: nothing the removed party authored (visit notes, records) and nothing they are owed or have paid (provider invoices and payments) is touched. The grant row says so (`retained_after_revocation`), the audit entry carries `retroactive: false`, and the grantee's notice says what stays with them.

## FD-27: removing a barn owner, barn manager, or trainer

Removing a *custodian* is a request, not a click:

1. **A stated reason.** The owner, or another barn owner, barn manager, or assigned trainer of the horse, opens `POST /horses/{id}/custodian-removals` naming the target and the reason (required). A custodian cannot open a request against themselves.
2. **Account standing.** If the owner's platform access rests on the horse's attachment to the facility (no individual Horse Owner account or membership, and no membership in another account), the request is recorded as `blocked_account_standing` with the remedy: the owner must first sign up for a Horse Owner account or be added to another barn admin's, manager's, or trainer's subscription. Standing is re-checked at approval.
3. **Impact before approval (FF-07-R006).** `GET /horses/{id}/custodian-removals/{r}/impact` (the owner or the initiator) shows what approving would do: the target's current custody and whether the request is still current, the effect (on approval; forward access ends then; nothing authored or owed is removed), the access the target gave others on this horse, their open tasks for it (which stay theirs until reassigned from the task list, each move with its reason), and the trainer hand-over. People are chosen from `custodian_candidates` on the ledger-access read, never typed as ids.
4. **Owner approval of the transfer of care.** Only the owner finalises, by naming the new authorized party (a trainer, barn owner, or manager account other than the target). Until then nothing changes; the owner is notified when someone else opened the request.
5. **A stale request is held.** If the target no longer holds the custody the request named (the trainer was already replaced, the manager left the barn), approval is refused with 409 `removal_stale_rereview` and nothing moves; the owner reviews it again or cancels it. Approve and cancel write only while the request is still open as it was read, so the two can never both apply.
6. **What approval does.** It records `effective_at` (approval is immediate). It claims the request as `approving`, changes the horse and ends any chosen grants, then marks it `approved`; a request left `approving` by a failure in between is finished by approving it again, exactly as first approved, and cannot be cancelled. Care passes only to a current trainer, barn owner or manager account of the horse's barn that has not been removed. The target goes onto the horse's `removed_custodian_user_ids`, which every horse-ledger read refuses (404); a removed trainer's assignment passes to a trainer successor. Nothing is undone: the grants the removed custodian issued stay unless the owner chooses, in the approval (`end_issued_grant_ids`), to end some of them (each ended grantee is told), or revokes them later, and everything the custodian holds stays with them. Both parties are notified; every step is audited (`custodian_removal.requested`, `.blocked`, `.approved`, `.cancelled`).

The owner or the initiator may cancel an open request.

## Surfaces

| Route | Who | What |
| --- | --- | --- |
| `GET /horses/{id}/ledger-access` | owner, assigned trainer, barn owner, manager | grants with history, listing state, categories and what they need, the redaction allowlist, the no-hide rule, removal requests |
| `POST /horses/{id}/ledger-access/review` | the same | FF-07-R003: what the grant would issue, before it is issued; writes nothing (see below) |
| `POST /horses/{id}/ledger-access` | the same | grant by `category` and `user_id` or `email`, with `redactions`, a `purpose`, the reviewed `projection_version`, optional `ends_at` and `note`; 409 `ledger_share_review_changed` if anything changed since the review |
| `GET /horses/{id}/ledger-access/{grant_id}/extension?ends_at=` | the owner side (`PROVIDER_FEATURES=grant_extension`) | what extending a provider's access would mean, as the review showed it: the new and previous end, the purpose, what stays hidden, and the limitations; reads only |
| `POST /horses/{id}/ledger-access/{grant_id}/extend` | the owner side (`PROVIDER_FEATURES=grant_extension`) | move active provider access with an end date to a later end, in place, with `confirmed: true`; also the `access_ledger` editor command `extend` |
| `GET /service-provider/access-requests` | a provider (`PROVIDER_FEATURES=provider_access_requests` with `grant_extension`) | per active provider access with an end date: the latest request for more time on it, and whether they may ask now |
| `POST /service-provider/access-requests` | the same | ask the owner side for a later `ends_at` on their own access (`grant_id`, optional `note`); one open request per provider per horse; withdrawn by `POST .../{id}/withdraw` |
| `GET /horses/{id}/access-requests` | whoever decides as the owner (the same switches) | open requests for more time that still ask for something, with the provider's name and words |
| `POST /access-requests/{id}/decline` | the same | decline, with an optional `explanation` sent to the provider (never who declined); approving is extending |
| `POST /horses/{id}/ledger-access/{grant}/revoke` | owner (any), trainer (own), barn owner, manager | end access with a reason; idempotent; not retroactive |
| `PUT /horses/{id}/listing` | owner, barn owner, manager | `state` |
| `GET /horses/{id}/ledger-view` | grantee; grantor with `?grant_id=` | the granted view |
| `GET /me/ledger-access` | grantee | own active grants |
| `POST /horses/{id}/custodian-removals` | owner or another custodian | `target_user_id`, `reason`, optional `successor_user_id` |
| `GET /horses/{id}/custodian-removals/{r}/impact` | owner or initiator | what approving would do (FF-07-R006) |
| `POST /horses/{id}/custodian-removals/{r}/approve` | owner | `successor_user_id`, optional `end_issued_grant_ids`; 409 `removal_stale_rereview` when the target no longer holds the custody named |
| `POST /horses/{id}/custodian-removals/{r}/cancel` | owner or initiator | cancel |

In the app, `frontend/src/components/HorseLedgerAccessPanel.jsx` is the one panel behind the owner's horse view (`/owner/horses/{id}`, a "Ledger access" section) and the staff horse profile (`/horses/{id}`, a "Ledger access" tab): listing control, the grant form with category, redaction checkboxes, and the no-hide rule, live and ended grants with preview and history, and the transfer-of-care requests with owner approval. The owner portal lists the horses the signed-in person may read under a grant. The care ledger tab (`CareLedgerTab.jsx`) no longer shows the owner "staff only" placeholders.

## Review before issuing (FF-07-R003)

A share is reviewed before it is issued. The review names the recipient (or the email still waiting for an account), the category and purpose, the redactions and the fields they hide, the resolved duration ("open-ended" when there is no end date), and the material limitations: the no-hide rule, that the recipient sees records as they stand when they open them, and that ending access cannot recall anything already seen or copied. It returns the exact projection the recipient would get, the moment it was composed, and a `projection_version`: one hash of the terms and that projection, without the moment. Issuing requires the purpose and that version; the server composes the view again and refuses (409) if the terms or the records changed since the review, so what is issued is what was reviewed. The grant keeps `purpose`, `projection_version` and `reviewed_generated_at`. The editor command checks all of this before it claims its receipt, so a stale review is rejected, never held.

An owner may extend a provider's access in place, rather than ending it and granting it again (Providers 5a; the lead, 11 Nov 2026). The view doesn't change, but how long it lasts does, so the person extending first confirms exactly what the review showed for this grant: the new end, that records added later are included, and its limitations. The confirmation is stored as `extended_review` (`at`, `by_user_id`, `previous_ends_at`, `ends_at`), and the history's `extended` entry says it was confirmed. The first review's `projection_version` and `reviewed_generated_at` stay unchanged, as the record of that review. The grant's `review` summary gives the first review's end and the confirmed extension's separately, so nothing says the first review covered the extension. Only active provider access with an end date can be extended, only to a later end, only by the owner side, and only while the recipient may still hold it. The editor command refuses each of these before it claims its receipt.

A provider may ask for more time on their own access (Providers 5b; founder 20d to 20f, and 19f through the lead, 11 Nov 2026): a later end date, and nothing else. The owner side decides, as for extending; barn management can't widen an owner's grant. Approving is extending: the panel opens the extension above with the date asked for, reviewed and confirmed as any extension is, and the extension answers every open request on that access with the date given (`core/horse_ledger_grants.extend` calls `core/provider_access_requests.answer_with_extension`). A decline may carry an explanation, which is sent to the provider without saying who declined. One request per provider per horse is open at a time. After a decline, the provider may ask again only after their next completed visit with the horse, in person or virtual (`core/provider_visits.completed_visit_since`, shared with provider recommendations); a decline by the owners before the horse's latest ownership change holds nothing back from the new owners. A request whose access ended, was held after a sale, or already lasts that long no longer applies: it can't be declined, and the provider's next request closes it as lapsed. A request made before the horse's latest ownership change also lapses, even when the new owner keeps the access: it was made of the owners before, so the new owner isn't shown it and their extension doesn't answer it. The notice to the owner side never names the provider, since some owner-side readers see access without who holds it; whoever decides sees the name in the panel.

Grants made by the system for an owner's own decision elsewhere (a provider's accepted client request, a provider succession) are not shares and are issued without a review. A dated PDF of the reviewed projection is not built yet.

## What this does not do

- It does not delete or rewrite anything on revocation or removal; the ledger is append-only for the removed party's records.
- A removed custodian is also fenced outside the ledger: `core/horse_scope.py` adds the `removed_custodian_user_ids` exclusion to the horse list and detail, the horse writes by id, the passport, the care lists keyed by horse, the onboarding name lists, and the operations horse lookups (`backend/tests/test_removed_custodian_fence.py`). Aggregate dashboard counts (wellness averages, stall-rest counts) are not per-horse reads and are unchanged.
- It does not move a horse between barns; a transfer of care to a custodian in another barn is completed with the passport transfer flow.
- It does not retire the barn-side provider assignment path (`POST /horse-ledger/{id}/provider-assignments`); both reach the same provider reads.
