"""Register of the paths that carry one tenant's records to someone outside it
(FF-04-R011).

FF-04-R011: cross-tenant sharing uses an explicit purpose and field
projection for independently authorized recipients, with no default
all-record exchange; until a projection contract exists, exchange is held
and only approved managed sharing continues.

No projection contract exists yet; what each kind of outside recipient may
see is a Founder product rule (and FD-27 forbids narrowing the ledger's
material sections). So this register does not change what any path returns.
It names every path that reaches another tenant through ENTRY_HELPERS, the
approved sharing it rests on, how it chooses fields, and whether it records a
purpose, so that:

- no new path through those helpers appears unnoticed:
  tests/test_cross_tenant_paths.py fails when a module outside this register
  references one of ENTRY_HELPERS (an AST scan, so aliases count and strings
  do not);
- the projection contract, when it is decided, has a complete list to bind.

Paths are relative to backend/. Field selection: "allowlist", "denylist",
"whole" (whole documents), or a combination.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Tuple

# The helpers through which a request reaches another tenant's records or
# widens tenancy. A module that calls one must be registered below.
ENTRY_HELPERS: Tuple[str, ...] = (
    "provider_grants",                 # core/provider_access.py: a provider's grants on other barns' horses
    "require_provider_horse_access",   # core/provider_access.py
    "redact_for_grants",               # core/provider_access.py
    "provider_horse_view",             # core/provider_access.py
    "compose_granted_view",            # core/horse_ledger_grants.py: the FD-27 ledger view
    "upsert_invite_membership",        # core/account_memberships.py: a membership in another barn
    "grant_successor_access",          # core/horse_transfer_continuity.py
)

# Modules that define the helpers (their own calls are not new paths).
DEFINING_MODULES: FrozenSet[str] = frozenset({
    "core/provider_access.py", "core/horse_ledger_grants.py", "core/account_memberships.py",
    "core/horse_transfer_continuity.py",
})

APPROVED_MANAGED_SHARING = "approved_managed_sharing"

PATHS: Tuple[Dict[str, object], ...] = (
    {"id": "horse_help_list", "modules": ("core/care_horse_help.py",),
     "recipient": "a provider with a current grant on the horse (as provider_horse_reads), besides the horse's "
                  "barn staff, owner side and active lessee",
     "authority": "as provider_horse_reads; read only, behind CARE_HORSE_HELP_ENABLED (founder, 8 Nov 2026, item 9)",
     "fields": "who to turn to for the horse: each person's name, company or practice, and what they are to the "
               "horse; no phone, email or address; the owner left out under an owner_identity redaction",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "ledger_grant_view", "modules": ("routes/horse_ledger_grants.py",),
     "recipient": "a provider, prospective trainer, facility, buyer or lessee named on an FD-27 grant",
     "authority": ("FD-27 horse-ledger access grant (owner, trainer or barn management grants it; an owner "
                   "approving a provider's client request, core/provider_client_requests.py, creates one "
                   "with no redactions). Every read goes through compose_granted_view."),
     "fields": "identity allowlist plus the grantor's chosen redactions; material sections whole (FD-27 no-hide)",
     "purpose_recorded": "grant category and note (not used to choose fields)",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_horse_reads", "modules": ("routes/horses.py",),
     "recipient": "a provider user in any barn",
     "authority": "horse_provider_assignments or FD-27 provider grants",
     "fields": "whole horse minus FD-27 redactions, the barn's access and command bookkeeping (BARN_ACCESS_FIELDS), "
               "and every account id (HORSE_ACCOUNT_FIELDS, and user_id(s) / *_user_id(s) keys at any depth)",
     "purpose_recorded": "assignment category (filters which grants count)",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "task_title_scope", "modules": ("core/task_event_scope.py",),
     "recipient": "a provider with a current grant on a horse named on a task event (a bell row, email or older row)",
     "authority": "as provider_horse_reads; only narrows what the reader is told (lead, 15 Nov 2026)",
     "fields": "which of the task's horse ids the grants name, and those horses' names; the task's own title only "
               "when the grants name every horse on it",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_care_lists", "modules": ("routes/care.py", "routes/service_provider_center.py"),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads",
     "fields": "whole care documents; not tied to the provider's category",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_reports", "modules": ("core/provider_reports.py",),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads",
     "fields": "allowlists (HORSE_COLUMNS, CARE_COLUMNS, VISIT_COLUMNS, INVOICE_COLUMNS, GRANT_COLUMNS)",
     "purpose_recorded": "report family",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_and_horse_documents",
     "modules": ("core/horse_documents.py", "core/provider_documents.py", "routes/provider_documents.py"),
     "recipient": "a provider with a grant, or the horse's owner",
     "authority": "as provider_horse_reads; ownership",
     "fields": "metadata allowlist (SAFE_FIELDS); the file whole",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_visits", "modules": ("core/provider_visits.py",),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads, checked per horse (FF-26-R002/R005; PROVIDER_FEATURES=provider_visits)",
     "fields": "the provider's own visit and result rows, whole (horse ids and barn id; no horse fields)",
     "purpose_recorded": "visit category and service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "clinical_correction_requests", "modules": ("core/clinical_correction_requests.py",),
     "recipient": "the provider who recorded a visit result, in any barn",
     "authority": "as provider_horse_reads, checked per horse when the request is asked, read, decided and its file "
                  "opened (FF-06-R008-B, founder 14c; HLC_FEATURES=clinical_corrections)",
     "fields": "the request about their own result: its status in words, the owner's reason, the requester's name and "
               "whether owner or guardian, the result version asked about, the horse's id and its name as kept on the "
               "request, and the files the requester attached (names, and each file's bytes through the audited "
               "evidence read); no other horse fields",
     "purpose_recorded": "the owner side's correction request and its reason; an audit row for each file read",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_recommendations", "modules": ("core/provider_recommendations.py",),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads, checked per horse when made (Providers Phase 4a; founder 14b, 20a-20c; "
                  "PROVIDER_FEATURES=provider_recommendations)",
     "fields": "the provider's own recommendations: kind, their text, medication fields, status (including combined "
               "into their open one by a horse merge, with a notice), the horse's name, and a decline's explanation "
               "in the decliner's own words (never who on the owner or barn side decided). Back the other way (4b): "
               "the owner side and the horse's barn management read the provider's name, practice, kind, text and "
               "medication fields on that horse, never the provider's account id",
     "purpose_recorded": "recommendation kind",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_visit_prep", "modules": ("core/provider_visit_prep.py",),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads, while the grant is active (FF-26-R004; PROVIDER_FEATURES=visit_prep)",
     "fields": "the provider's own visit-prep lists, whole: assignee ids, outcomes, readiness answers and notes",
     "purpose_recorded": "the template name",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "temporary_requests", "modules": ("core/temporary_requests.py",),
     "recipient": "a provider user in any barn, named on an approved service request",
     "authority": ("as provider_horse_reads, while the grant is active "
                   "(FF-46-R005; PROVIDER_FEATURES=temporary_requests)"),
     "fields": ("allowlist: horse id and name, kind, requested service, instructions, phase, "
                "approved arrangement and dates"),
     "purpose_recorded": "the requested service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_succession", "modules": ("core/provider_succession.py",),
     "recipient": ("each owner of a horse the departing provider holds a grant on (the request); the departing "
                   "provider (each request's state and decision time); the named successor (a notice once granted)"),
     "authority": ("as provider_horse_reads, to find the horses (FF-46-R009; PROVIDER_FEATURES=succession); "
                   "the successor reads nothing until the owner accepts and issues their own FD-27 grant"),
     "fields": ("allowlist on the request: ids, horse id and name, predecessor and successor names, handover date, "
                "note, status and its times; the owner id is stored, never shown to the provider. The successor's "
                "labelled read (C.3): the predecessor's own visits (this horse's results only), visit notes and "
                "document details on one accepted horse in its current barn, while the accepted grant is active"),
     "purpose_recorded": "the handover note",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_service_plans", "modules": ("core/provider_service_plans.py",),
     "recipient": "the provider who offered a plan and the horse's adult owners who were asked, each checked live",
     "authority": ("as provider_horse_reads for the provider (FF-46-R006; PROVIDER_FEATURES=service_plans); an "
                   "owner acts only while they still own the horse"),
     "fields": ("allowlist: horse id and name, barn id, provider name, the plan's versions, pauses and end "
                "decisions, and its state; never another horse or client"),
     "purpose_recorded": "the plan's service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_visit_requests", "modules": ("core/provider_visit_requests.py",),
     "recipient": "a provider user in any barn who already holds a grant on every requested horse",
     "authority": ("as provider_horse_reads (FF-26-R003; PROVIDER_FEATURES=visit_requests); a request never "
                   "creates access"),
     "fields": ("allowlist: horse ids and names, the barn id, category, service, preferred timing, respond-by, "
                "note, the requester's name and the source tag (kind and the barn's group-visit id)"),
     "purpose_recorded": "the requested service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_booking_requests", "modules": ("core/provider_booking_requests.py",),
     "recipient": ("a provider user in any barn whose published directory listing takes booking requests "
                   "(opted in on their own listing)"),
     "authority": ("FF-27-R009 (PROVIDER_FEATURES=directory_bookings, honoured only with directory; founder 27 Oct "
                   "2026, build dormant): the horse's owner side, the barn's management or the horse's trainer sends "
                   "it (founder B-Q1); provider_grants is read only to tell whether the provider already holds a grant "
                   "on every horse, when a visit request is used instead; access comes only from the owner side "
                   "choosing to share, one FD-27 provider grant per horse (founder B-Q2), never from the request"),
     "fields": ("allowlist: horse names and count, the requester's name, category, the service as offered or a "
                "custom title, details, note, preferred timing, respond-by and availability; no horse id, barn id "
                "or account id"),
     "purpose_recorded": "the requested service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "care_group_visit_provider_access", "modules": ("core/care_group_visits.py",),
     "recipient": ("the barn's own management and a horse's own owner side (nothing goes to the provider: the "
                   "request itself is sent through provider_visit_requests)"),
     "authority": ("FF-10-R004 (CARE_GROUP_VISITS_ENABLED); Providers' own grant check answers whether the "
                   "chosen provider already holds a grant on each horse on the group visit"),
     "fields": "allowlist: one yes or no per horse on the group visit (the grant itself is not returned)",
     "purpose_recorded": "the group visit's service",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_location_roster", "modules": ("core/provider_roster.py",),
     "recipient": "a provider user in any barn",
     "authority": "as provider_horse_reads (FF-26-R001; PROVIDER_FEATURES=location_roster)",
     "fields": ("horse allowlist (HORSE_FIELDS) minus FD-27 redactions; each grant's category and source; "
                "the barn's id and name"),
     "purpose_recorded": "assignment category (filters which grants count)",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_messaging", "modules": ("core/provider_messaging.py",),
     "recipient": "a provider with a grant",
     "authority": "as provider_horse_reads",
     "fields": "recipient directory allowlist; message rows by denylist",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "current_contact_replies", "modules": ("core/current_contact_replies.py",),
     "recipient": ("nobody outside the barn: the reply's sender learns only whether the reply may go out (the route's "
                   "one refusal), or, when a read fails, that it couldn't be stored just now (503); never which grant, "
                   "horse or barn decided it"),
     "authority": ("as provider_horse_reads (FF-28-R008 PR 3, COMMS_FEATURES=current_contact_replies; lead ruling, "
                   "#1701 comment 7666995650); provider_grants is read only to tell which of this barn's horses the "
                   "sender stands on as a provider, and whether a provider they name holds a current grant on one of "
                   "the sender's horses here"),
     "fields": ("allowlist: one yes or no for the whole reply (no grant, horse or barn is returned or stored); of each "
                "grant only its horse id and barn id are used, in memory"),
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_replies", "modules": ("core/provider_replies.py",),
     "recipient": ("the provider whose own message about a horse the reply answers, while they may still write to this "
                   "reader about it; the reader learns only whether a reply is offered (the reply route's one held "
                   "sentence), never which grant or barn decided it"),
     "authority": ("as provider_horse_reads (G-096, decided 25 Dec 2026; COMMS_FEATURES=provider_replies); "
                   "provider_grants is read only to find the provider's grant rows for that horse in this barn, which "
                   "the reply's transaction fences with the horse's row and the provider's Premium plan rows, and for "
                   "a guardian in a minor owner's place the minor's age records (in any barn, as the barn's records "
                   "of a person's age are read), student profile and the guardian's links to it"),
     "fields": ("of each grant only its id, horse id, barn id and source are used, in memory; of the horse only its "
                "owners and barn; the fence writes the reply route's revision counter on the provider's account row, "
                "and on each of those rows, where it puts it back as it was in the same transaction; for a guardian "
                "it also writes the student's protected-report fence counter; the reply row carries the "
                "horse id and name the provider's own message already gave"),
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "provider_editors_payments_reminders", "modules": (
        "core/provider_editor_commands.py", "core/recovery_provider_editors.py",
        # a provider draft's save that newly names a horse asks the grant again (the Add forms new-name rule)
        "core/input_recovery.py",
        "routes/service_provider_payments.py", "routes/provider_care_reminders.py"),
     "recipient": "a provider with a grant; the owner they invoice or remind",
     "authority": "as provider_horse_reads",
     "fields": "the provider's own rows, whole",
     "purpose_recorded": "none",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "facility_move", "modules": ("core/horse_moves.py",),
     "recipient": "the destination barn's management, and the owner there",
     "authority": "owner consent plus destination acceptance (horse moves)",
     "fields": "health records by CARRIED_FIELDS allowlist; horse, passports, equipment re-tenanted whole",
     "purpose_recorded": "move kind and note",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "ownership_transfer", "modules": ("routes/horse_transfers.py", "routes/invites.py"),
     "recipient": "the new owner and destination barn; an invited member",
     "authority": "transfer acceptance with barn approval; an accepted invite",
     "fields": "transfer snapshot by category (SAFE_TRANSFER_CATEGORIES); horse re-tenanted whole; a membership",
     "purpose_recorded": "transfer categories and policy_version",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "owner_record_link", "modules": ("core/owner_record_links.py",),
     "recipient": "the owner an owner record names, whose verified inbox accepted the barn's invitation",
     "authority": "an accepted owner-record invitation sent by barn management (HLC_FEATURES=owner_invitations)",
     "fields": "a horse_owner membership in the record's barn, as an accepted owner invite gives",
     "purpose_recorded": "owner_record.linked audit with the invitation and the membership",
     "standing": APPROVED_MANAGED_SHARING},
    {"id": "platform_assist", "modules": ("core/platform_assist.py",),
     "recipient": "an EquineSync platform employee",
     "authority": "platform role on a privileged session, with a required reason",
     "fields": "user inclusion projections; other records whole after the scrub denylist",
     "purpose_recorded": "required reason, audited",
     "standing": APPROVED_MANAGED_SHARING},
)


# Paths that carry records outside a barn without going through
# ENTRY_HELPERS, so the guard cannot see them. Listed so the projection
# contract binds them too; each needs its own guard when it is decided.
UNGUARDED_PATHS: Tuple[Dict[str, str], ...] = (
    {"id": "lessee_reads", "modules": "routes/horse_ledger.py, core/leasee_grants.py",
     "note": "a lessee named in lessee_user_ids reads the horse ledger; FD-08 grants are issued in the barn"},
    {"id": "document_share_link", "modules": "routes/horse_documents.py",
     "note": "a 15-minute bearer link to one document; no recipient is recorded"},
    {"id": "provider_service_requests", "modules": "core/provider_service_menu.py, routes/provider_service_menu.py",
     "note": ("a horse's owner, or a minor owner's guardian, sends a provider (often in another barn) a service "
              "request carrying the horse's id and name and the requester's user id and name, with free-text "
              "details and a custom title (the barn_id, and which minor a guardian asked for, are stored but not "
              "shown to the provider); the provider's menu, with the provider's full name, is shown to any "
              "signed-in user")},
    {"id": "dispute_cases", "modules": "core/dispute_cases.py, routes/dispute_cases.py",
     "note": ("the invoice's payer, or for a visit complaint an owner of a horse on the visit, and the "
              "provider (often in another barn) both read the whole case they are party to: each other's "
              "evidence, ids, horse_id, barn_id, visit id and remedies. Under FF-27-R010 the payer side "
              "is whoever pays the invoice now (any of a barn payer's billing staff; the owner again after a "
              "lapse; a lapsed designee reads nothing), and the horse owner reads a case someone else pays")},
    {"id": "referrals", "modules": "core/provider_referrals.py, routes/provider_referrals.py",
     "note": ("a code from a person in another barn is claimed by a new account; each side sees only the "
              "referral's kind, state and dates and its own credit state, never the other's identity")},
    {"id": "owner_digest", "modules": "owner_digest.py",
     "note": "composed phrases to horses.owner_id, wherever the owner's account lives"},
)


def registered_modules() -> FrozenSet[str]:
    return frozenset(m for path in PATHS for m in path["modules"]) | DEFINING_MODULES  # type: ignore[union-attr]
