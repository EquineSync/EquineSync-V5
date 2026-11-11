# Leasee access: grants, revocation, and audit history (FD-2026-09-09-08)

Status: `BUILT` — founder decision, 9 Sep 2026: the leasee grant and revocation model is launch scope for any leasee-access claim. Owner or trainer invites remain allowed, owner oversight is retained, and revocation/audit history must be built before leasee access is marketed or piloted. RF5 and RF7 recorded the rule ("leasee access is invite-only from the horse owner or the horse's assigned trainer, while the owner keeps oversight access") without a data model. The model is `core/leasee_grants.py`; the surfaces are `routes/leasee_grants.py`; the tests are `backend/tests/test_leasee_grants.py`.

Since 10 Sep 2026 the FD-08 lessee grant is one category beside the generalised horse-ledger access grants of FD-2026-09-09-27 (`docs/HORSE_LEDGER_ACCESS.md`): providers, prospective trainers, boarding facilities, and prospective buyers or lessees, with identity-only redaction and owner-approved custodian removal. The rules below are unchanged for the lessee category.

## The rule

- **Who may grant.** The horse's owner (any owner field on the horse), the horse's assigned trainer (`trainer_id` / `trainer_user_id`), or a barn admin or manager acting with oversight. Nobody else, and never the lessee themselves.
- **Who may be a lessee.** An owner, guardian, or rider account (`horse_owner`, `parent`, `rider`) that is a member of the horse's barn. A grant to an email with no account yet waits as `pending` and becomes `active` when that email creates an account in the barn (marketplace sign-up) or accepts a barn invite into it. Cross-barn grants are refused: invite the person into the barn first.
- **What a grant gives.** Read access on the owner-safe surfaces (owner-portal horse list, horse ledger, owner updates, owner-portal feeds) and the owner request contract, for that horse only. Nothing else: no invoices, no billing, no staff or admin surfaces, no other horses.
- **Owner oversight.** The owner sees every grant on their horse with its full history and may revoke any of them, including one a trainer issued. A trainer may revoke only the grants they issued. Admins and managers may view and revoke any.
- **Revocation and expiry.** A grant may carry `ends_at`; reads treat an active grant past that time as expired, and the admin/manager expiry pass makes it durable. Revocation records who, when, and why. Every grant, activation, revocation, and expiry is audited (`leasee_grant.*`) and appended to the grant's own `history`.

## How enforcement works

An active grant puts the lessee's user id into the horse's `lessee_user_ids` list; the owner-safe clause lists in `routes/horse_ledger.py`, `routes/backlog.py` (owner-portal feeds), and `routes/owner_updates.py` match that field exactly as they match `owner_user_ids`. Revoking or expiring the grant removes the id, so every read path follows the grant without knowing about it. The grants collection (`horse_access_grants`, `grant_type: "lessee"`) is the source of truth and the audit history.

## Surfaces

| Route | Who | What |
| --- | --- | --- |
| `POST /horses/{horse_id}/leasee-grants` | owner, assigned trainer, admin, manager | grant by `user_id` or `email`; optional `ends_at`, `note`, `terms`; `active` when the account exists in the barn, else `pending` |
| `GET /horses/{horse_id}/leasee-grants` | the same | every grant on the horse with history, the grantee's name and role, the active lessee ids |
| `PUT /horses/{horse_id}/leasee-grants/{grant_id}/terms` | owner (any), trainer (own), admin, manager | record or clear the lease terms on a pending or current grant, with `expected_version` to refuse a stale edit (409); the lessee is told |
| `POST /horses/{horse_id}/leasee-grants/{grant_id}/revoke` | owner (any), trainer (own), admin, manager | revoke with a reason; idempotent on an already revoked or expired grant |
| `GET /me/leasee-grants` | the lessee | their own active grants with the horse |
| `POST /leasee-grants/expire-run` | admin, manager | durable expiry for grants past `ends_at` in the caller's barn |

## Lease terms (FF-07-R002, interim)

A grant can record the lease it serves, as the grantor entered it (`lease_terms` on the grant, versioned by `lease_terms_version`):

- `agreement_reference`: where the agreement is, in the grantor's words (for example a signed paper lease held by the barn office).
- `starts_on` and `proposed_end_on`: the lease's own calendar dates. The end cannot be before the start.
- `permitted_uses`: from the founder's fixed list (31 Oct 2026): riding, lessons, shows, turnout and handling, care decisions. `uses_note` is free text, recorded and not enforced.

These terms are a record, not a rule. Access still starts when the grant is issued or activated and ends by its own `ends_at` or a revoke. Recording terms does not mean the lessee accepted them, and EquineSync does not hold, sign or enforce the lease contract. The API returns that sentence as `record_only_notice`, and the panel and the lessee's card show it. Each change is kept in the grant's history (`terms_recorded`, with the previous terms) and audited by shape (uses, dates, whether a reference exists), never by the free text.

The full lease grant path comes later (founder, 31 Oct 2026): the grant goes active when the lease agreement's DocuSign envelope completes, or when management marks an uploaded signed copy in effect, and the fixed uses list is enforced.

## Activation by signed agreement (FF-07-R002, `HLC_FEATURES=lease_agreement_activation`)

With the switch on, a new lessee grant awaits its agreement:

- **Awaiting.** It is stored `pending` with `awaiting_agreement: true`, even when the lessee has an account.
  - It gives nothing: access is decided only from active grants.
  - Every check that treats a pending grant as open still does, including offboarding, account end and transfer holds.
  - The lessee is told the lease starts when the agreement is signed.
- **Signed paper copy.** Barn management (admin or manager) uploads the copy: `POST /horses/{id}/leasee-grants/{gid}/signed-copy`, then `…/signed-copy/{copy_id}/confirm`.
  - The upload is store-verified, with the same plumbing as horse documents, and held in `lease_agreement_copies`.
  - Confirming marks the agreement in effect (`core/leasee_grants.mark_agreement_in_effect`). The lease starts at once if the lessee has an account, otherwise when they join.
  - The write is compare-and-set on the awaiting state: a repeated confirm changes nothing, and a lease revoked meanwhile is never started.
  - The grant records `agreement` (`kind`, `in_effect_at`, the copy's id, who marked it). The owner, the lessee and management read the copy through a 15-minute signed link (`GET …/signed-copy`).
- **DocuSign.** `lease_agreement` is a DocuSign document type (founder row D1), required of no one by role or workflow.
  - Barn management creates a signature request from a lease template and names the lease it is for (`leasee_grant_id` on `POST /document-signatures/requests`).
  - The link is accepted only for a lease in this barn that awaits its agreement, signed by that lease's own lessee (an account is needed to sign).
  - When the Connect webhook reports the envelope completed, the lease starts (`core/lease_agreements.start_from_signed_request`): `agreement = {kind: "docusign", request_id}`, audited, the lessee notified.
  - Repeated events change nothing, a lease revoked meanwhile is never started, and other documents never touch a lease.
  - Sending stays behind `docusign_send`.
- **Switch off.** Grants start exactly as before.

## Each lease's own terms (FF-07-R002 slice B, founder 3 Nov 2026)

Every lease is different. The owner, or whoever may revoke the grant, sets the lease's own terms (`core/lease_terms.py`, `PUT /horses/{id}/leasee-grants/{gid}/lease-terms`) while the lease awaits its signed agreement. They are checked field by field and versioned. The lessee accepts them by signing the agreement: the version signed is recorded on `agreement`, and from then on the terms are fixed (a change is a new lease and a new agreement).

- **Rights.**
  - Riding: none, unlimited, or a number of rides in any 7 days.
  - Lessons; compete-and-haul; visiting at will; no sub-leasing.
  - Who else may ride while the lease runs: the owner, the barn's trainer, lesson students, or named people.
- **Requirements.**
  - Costs the lessee pays, by category (board, care, training), or full care (all of them).
  - A lease fee to the owner; a minimum training level, with the option that the trainer confirms sessions to the owner.
  - Ride notice in hours; rider restrictions; an exercise minimum; incident reporting in hours; off-property rules.
  - Deposit; equipment; ending terms; whether the lessee may bring their own trainer, vet or farrier; the owner's custom items; a note.
  - Money is recorded only. Who is invoiced and how waits for Finance's review.
- **Owner notices.**
  - Care decisions and issues always reach the owner.
  - A show organizer receives the owner's name and contact only with the owner's own recorded agreement (`show_disclosure`). Without it, competing needs the owner's approval for each show.
- **`permits(db, horse_id, person_user_id, use)`.** This is the read other features ask (use: ride, lesson, training_ride, compete, visit).
  - A lessee is answered from their own lease's rights.
  - Anyone else who would ride must be allowed by every lease in effect.
  - A horse with no such lease in effect is not restricted.

## In the app

`frontend/src/components/LeaseeGrantsPanel.jsx` is the one panel behind every surface: the owner's horse view (`/owner/horses/{id}`, a "Leasee access" section under the passport transfer panel), the staff horse profile (`/horses/{id}`, a "Leasee access" tab for admins, managers, and trainers), and the owner portal (a "Leasee access" card listing the horses the signed-in person follows as a lessee). The panel grants by email or user id with an optional end date and note, lists live grants with a history toggle and an ended-access list, offers revoke and a lease-terms editor to the owner and oversight roles for any grant and to a trainer for the grants they issued, shows each grant's recorded terms (the lessee's card shows theirs), and hides itself when the backend says the viewer may not see grants. The backend enforces every rule; the panel only reflects it.

## What this does not do

- It does not grant billing visibility or make the lessee a payer; invoices stay with the owner.
- It does not move a horse between barns or create the lessee's account; the barn invite flow does that.
- It does not claim a marketed leasee product: the RF5 and RF7 launch-claim boundaries stand until this model has been through the official staging UAT (RF18/RF19).
