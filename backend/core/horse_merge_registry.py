"""core/horse_merge_registry.py — what a duplicate merge does with each collection that holds a horse (founder C81, C93, C95).

Every collection that names a horse is listed here once, and a source scan (tests/test_c81_merge_registry.py) fails when
code adds one that isn't, so a new record can't quietly be left behind on a merged profile.

- ``MOVES``: live care, documents, open and future work, equipment. Only the horse reference changes.
  A move re-points the horse reference and nothing else: it reads only these fields, so a staff note's text is never read,
  journalled or shown, and the preview gives counts.
- ``ONE_PER_HORSE``: moves only when the kept horse has none. Where both have one, each stays where it is, with no
  field-by-field blending.
- ``HOLDS``: authority or an open process. On the duplicate it refuses the merge, because authority never moves by merge.
- ``STAYS``: audited, signed, financial or finalised records, and evidence of what was done (founder C93). They stay on the
  old profile and the kept horse reads them through the pointer.
- ``NAME_ONLY``: older collections that hold only a typed name. A name match is a guess, so they are left alone.
"""
from __future__ import annotations

from typing import Dict, Tuple

# collection: (group, the fields holding the horse id). A "[]" step walks a list of objects.
MOVES: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    **{c: ("care", ("horse_id",)) for c in (
        "medications", "injuries", "wellness", "feed_tasks", "horse_daily_check_logs",
        "horse_ledger_alerts", "care_item_instructions", "care_preparations", "care_owner_requests", "care_help_requests",
        "horse_staff_notes", "temporary_requests", "turnout_change_requests", "stall_rest_orders",
        "clinical_record_authors",   # 14d: who recorded a carried record, kept for the owner (core/authorship.py)
        "medication_order_requests")},   # FF-10-R010: a request's record follows its order (core/medication_orders.py)
    **{c: ("care", ("horse_id", "horse_ids")) for c in ("vet_records", "farrier_history")},   # a visit can name several horses
    "care_misses": ("care", ("horse_ids",)),
    "care_rehab_flags": ("care", ("horse_ids",)),
    "care_group_visits": ("care", ("roster[].horse_id",)),
    "pasture_schedules": ("care", ("horse_ids",)),
    **{c: ("documents", ("horse_id",)) for c in (
        "horse_documents", "horse_document_requests", "private_document_share_links", "provider_documents",
        "provider_document_handoffs", "messages", "owner_updates")},
    "media": ("documents", ("linked_horse_ids",)),
    "tasks": ("work", ("linked_horse_ids",)),
    "task_templates": ("work", ("linked_horse_ids", "feed_horse_id")),
    **{c: ("work", ("horse_id",)) for c in (
        "provider_visit_prep_lists", "provider_care_schedules", "provider_service_requests",
        "service_requests", "training_program_work", "training_owner_updates", "training_enrollments",
        "lesson_booking_requests", "service_opening_interests",
        "community_help_alerts", "ai_barn_walk_care_proposals")},
    "provider_recommendations": ("work", ("horse_id",)),   # open ones only (MOVE_SCOPES); its key follows (KEYED_BY_HORSE)
    "community_help_reports": ("work", ("linked_horse_ids",)),
    "provider_visit_requests": ("work", ("horse_ids",)),
    "training_plans": ("work", ("data.horse_id",)),
    "training_days_off": ("work", ("horse_id",)),   # FF-13-R002 C3: a planned day off (core/training_days_off.py)
    "lessons": ("work", ("horse_id", "substitute_horse_id", "actual_horse_id")),
    # A substituted session names the horse it was ridden on (POST /training/{id}/substitute), as a lesson does.
    "training": ("work", ("horse_id", "substitute_horse_id")),
    "lesson_horse_choices": ("work", ("horse_ids",)),
    "training_event_trips": ("work", ("load[].horse_id",)),
    "maintenance_issues": ("work", ("affected_horse_ids",)),
    **{c: ("equipment", ("horse_id",)) for c in (
        "horse_equipment", "horse_equipment_links", "tack_setups", "tack_recommendations", "consumable_recommendations",
        "recurring_orders")},
}
# What narrows a move. "only": finished work is evidence and stays (founder C93). "no_barn": the row moves whichever barn
# it names: it holds none, or (a medication request's record) names the barn the horse left. The preview counts it too.
MOVE_SCOPES: Dict[str, Dict] = {
    "tasks": {"only": {"status": {"$nin": ["completed", "skipped", "cancelled"]}}},
    "lessons": {"only": {"completed": {"$ne": True}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}}},
    # A training session has no completion mark: one that started already took place (core/lease_exercise._took_place),
    # so it is evidence and stays (C93). "ahead": only sessions starting after now, judged by this field in the barn's
    # time zone (horse_merge_preview.starts_at); one whose time can't be read is left for a person (lead, 11 Nov 2026).
    "training": {"only": {"cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}}, "ahead": "date"},
    # A request still waiting for the trainer follows the horse; an approved, declined or withdrawn one is a decision,
    # kept as evidence (lead, 11 Nov 2026; core/lesson_booking_requests _settle). Approval re-checks the horse.
    "lesson_booking_requests": {"only": {"status": "pending"}},
    "feed_tasks": {"only": {"completed": {"$ne": True}}},
    "training_enrollments": {"only": {"live_key": "live"}},
    # A live day off follows the horse until its day ends in the barn's zone, today's included: it is a plan in force for
    # the whole day, so the kept horse's week shows it and work planned on it then still raises the clash ("whole_day",
    # horse_merge_preview.ahead_until; lead, 24 Dec 2026). A removed or passed one is the record of what was planned, and
    # stays. Where the kept horse has a day off planned the same day, its unique key keeps the moved one where it is.
    "training_days_off": {"only": {"live_key": "live"}, "ahead": "date", "whole_day": True},
    "recurring_orders": {"no_barn": True},
    "private_document_share_links": {"no_barn": True},
    "clinical_record_authors": {"no_barn": True},   # kept for the horse, not a barn: it follows the horse's identity
    # A request's record outlives its order in the barn the horse left, and still names that barn: it follows the horse.
    "medication_order_requests": {"no_barn": True},
    # An open recommendation follows the horse so its decision does; a decided or withdrawn one is evidence (lead, 9 Nov 2026).
    "provider_recommendations": {"only": {"status": "open"}},
}
# A unique key naming the horse as one of its ":" parts, so it follows the move. Where the kept horse already holds the
# moved key, the moved row closes into the row holding it instead: "close" sets each field, HELD standing for the
# holder's id and NOW for the time. The holder is written too ("touch_held"), so a change to it during the move is a
# write conflict and the row is tried again, never closed into one that has since closed. The module named by "told"
# tells whoever it concerns once the move commits. The close sets "untold" to False and that module sets it True
# once the notice is written, so the sweep tells anyone a lost notice missed, late if need be.
HELD, NOW = "<held id>", "<now>"
KEYED_BY_HORSE: Dict[str, Dict] = {
    # One open recommendation of a kind per provider per horse (lead, 9 Nov 2026): a clash closes the moved one as
    # merged into the open one already on the kept horse, and the provider is told.
    "provider_recommendations": {"key": "open_key",
                                 "close": {"status": "merged", "merged_into": HELD, "merged_at": NOW, "updated_at": NOW,
                                           "merge_told": False},
                                 "touch_held": {"updated_at": NOW}, "untold": "merge_told",
                                 "told": "core.provider_recommendations"},
}
ONE_PER_HORSE: Tuple[str, ...] = ("horse_care_profiles", "horse_owner_visibility_policy", "horse_facility_care_authority",
                                  "horse_profile_creators",
                                  "care_instruction_heads")
# Records that describe one another and are decided together, never apart: a care plan and its versioned instruction
# history (the lead, 12 Nov 2026, option b). The plan moves when the kept horse has none; the history (head, changes,
# needs) only when the kept horse has neither (core/horse_merge_preview.care_plan_decision).
ONE_PER_HORSE_UNITS: Tuple[Tuple[str, ...], ...] = (("horse_care_profiles", "care_instruction_heads"),)
CARE_PLAN_UNIT: Tuple[str, ...] = ONE_PER_HORSE_UNITS[0]
# A unit member's rows across every barn (a care plan is one per horse wherever it was written, and keeps the barn it was
# last edited in); members not named here are this barn's (an instruction history starts again in a new barn).
HELD_IN_ANY_BARN: Tuple[str, ...] = ("horse_care_profiles",)
# A versioned care instruction moves whole, with its head.
# A versioned hay instruction is decided whole with the head and the care plan (the 12 Nov unit): its versions move when
# the history moves and stay when it stays, and the owner notice a version owes moves with it, so the kept horse's reads
# try it again (core/care_hay_notices.settle_for_horse). Both carry horse_id and barn_id, which the move reads.
FOLLOWS_HEAD: Tuple[str, ...] = ("care_instruction_changes", "care_instruction_reviews", "care_instruction_versions",
                                 "care_hay_owner_notices")
# collection: the message, the filter that means it's open, and where it isn't the usual barn_id and horse_id.
HOLDS: Dict[str, Dict] = {
    "horse_access_grants": {"message": "This profile has a lease or access grant", "open": {"status": {"$in": ["active", "pending", "held_for_new_owner_review"]}}},
    "horse_transfer_requests": {"message": "This profile has an open transfer", "barn": "source_barn_id", "open": {"$or": [
        {"status": {"$in": ["owner_approved", "barn_approved", "pending_acceptance"]}}, {"status": "accepted", "continuity.state": "held"}]}},
    "horse_move_requests": {"message": "This profile has an open move", "barn": "source_barn_id", "open": {"status": {"$nin": ["completed", "declined", "cancelled"]}}},
    "horse_stays": {"message": "This profile has an open arrival or departure", "open": {"status": "open"}},
    "trainer_horse_grants": {"message": "A trainer holds a grant on this profile", "open": {"active": True}},
    "training_secondary_grants": {"message": "A specialty or clinic trainer holds a permission on this profile",
                                  "open": {"state": "active"}},
    "training_log_trainers": {"message": "The barn chose who logs training sessions on this profile",   # founder 3b-2
                              "open": {"trainer_user_ids.0": {"$exists": True}}},
    "horse_health_review_grants": {"message": "The owner has granted health records review on this profile",
                                   "open": {"granted": True, "ended": {"$exists": False}}},
    "horse_provider_assignments": {"message": "A provider holds a grant on this profile", "open": {"status": "active"}},
    "custodian_removal_requests": {"message": "A custodian's removal is open on this profile", "open": {"status": {"$in": ["pending_owner_approval", "blocked_account_standing", "approving"]}}},
    "safety_stops": {"message": "A safety stop is active on this profile", "field": "subject_id", "open": {"status": {"$in": ["active", "hard_stop"]}}},
    # FF-06-R007: a request waiting on the duplicate could never be decided or withdrawn once it is merged away. The
    # merge's own transaction refuses it too (routes/horses.merge_horse), after meeting a save on the horse's serial.
    "horse_identity_requests": {"message": "This profile has a change request waiting for the owner", "open": {"status": "pending"}},
    # FF-06-R008-B: a correction request waiting on the duplicate is about an entry a merge moves, and it was asked of the
    # people who may correct it as it stood; decided, withdrawn or unresolved ones are records of what was asked and stay.
    # Matched by the horse alone ("barn": None): a request keeps the barn that entered its entry, which a move leaves
    # behind, and a horse id names one horse. With its switch off nobody can decide or withdraw it (its routes are
    # 404), so the refusal says that and never to end it first ("switch", "while_off"; the lead, 24 Nov 2026). The
    # merge's own transaction reads it again (routes/horses.merge_horse), after meeting a save on the horse's serial.
    "clinical_correction_requests": {"message": "This profile has a correction request waiting for a decision",
                                     "barn": None, "open": {"status": "pending"}, "switch": "clinical_corrections",
                                     "while_off": "correction requests are switched off here, so it can't be decided "
                                                  "or withdrawn until they're back on."},
}
# Held on both profiles, a person has to end one: a clinical or training call.
ACTIVE_ON_BOTH: Dict[str, Tuple[str, Dict]] = {
    "stall_rest_orders": ("Stall rest is active on both profiles", {"ended_at": None}),
    "training_enrollments": ("A training enrolment is live on both profiles", {"live_key": "live"}),
}
# Stay for a person to end and set up again (founder C95): collection, and the field that names the horse.
RUNNING_MONEY: Dict[str, str] = {"recurring_charges": "horse_id", "provider_recurring_invoices": "horse_id", "provider_service_plans": "subject_id"}
# An ownership change recorded on the horse itself: the older transfer's row is never updated, so it can't say it's open.
OPEN_TRANSFER_STATES: Tuple[str, ...] = ("pending", "approved")
STAYS: Tuple[str, ...] = (
    "audit_log", "horse_ledger_audit", "horse_ledger_alert_events", "horse_lifecycle_events", "horse_corrections", "horse_life_facts",
    "care_plan_changes", "horse_passports", "horse_identity_requests", "horse_identity_serials", "horse_merges", "horse_merge_runs", "horse_merge_move_items", "sync_conflicts", "horse_transfer_archives", "custodian_removal_requests",
    "lease_agreement_copies", "document_requests", "document_templates", "digital_forms", "invoices", "invoice_issued_documents",
    # An issued tax version and scoped exemption evidence retain their original subject.
    "facility_invoice_tax_versions", "facility_tax_exemption_evidence", "invoice_create_receipts",
    "invoice_quick_items", "provider_invoices", "trainer_invoice_drafts", "dispute_cases", "board_moves", "billing_responsibilities",
    *RUNNING_MONEY, "provider_payer_designations", "provider_visits", "horse_provider_visit_entries",
    "horse_provider_visit_word_withdrawals", "provider_successions", "provider_dormancy", "provider_client_requests",
    "incidents", "specialist_incident_reports", "horse_profile_write_receipts",
    "quick_add_command_receipts", "care_assignment_proofs", "medication_logs", "task_completions", "task_events", "task_evidence",
    "notifications", "notification_digest_log", "horse_open_move_claims", "lesson_subject_fences", "care_ledger_c72_migration",
    "stall_assignments", "facility_care_authority_notices", "training_event_entries", "training_event_stabling",
    "provider_succession_requests", "provider_visit_word_shares", "show_approvals", "message_attachments", "lesson_training_events",
    "ai_draft_sources", "ai_draft_jobs", "automation_suggestions", "staff_task_assignments", "horse_transfers",
    # Evidence of what was done (founder C93; lead, 11 Nov 2026): a recorded training-event result stays beside its entry;
    # a signed rider assessment names the horse the skills were shown on; a provider's visit note stays beside its visit;
    # a planned ride stays beside its lease (a live lease already holds the merge, and ridden or cancelled ones are charge
    # facts).
    "training_event_results", "rider_assessments", "provider_visit_notes", "planned_rides",
    # FF-48-R005 PR D: a ride's day and length a rider added from their own device is a record of a past ride, the
    # rider's own choice for that profile: it stays, like a planned ride.
    "rider_ride_entries",
    # Providers 5b: a request asks about one grant; an open one exists only while its grant is active, which holds the
    # merge (HOLDS), so the rest are evidence and stay.
    "provider_access_requests",
    # FF-27-R009: a booking request from the directory asks about horses before any access exists and books, grants
    # and charges nothing, so it stays as a record, as a client access request does (provider_client_requests).
    "provider_booking_requests",
    # FU-HLC-01 slice 1: a stored profile photo is keyed by its horse's id (subject_id) and stays with the merged-away
    # profile, which still shows it, for no one to change; the kept horse keeps its own photo. Moving it, or offering
    # it on the kept horse, is later work.
    "media_attachments",
    # FF-08-R001/R003: a hay instruction's binding and selection stay with the horse they were saved for. The binding is
    # unique per horse and meal, so it can't follow onto a kept horse with its own; and no reader finds either by
    # horse: each is read through the binding on the feed task template, which the merge moves unless the kept horse
    # has its own for that meal (horse_merge_same_work.CARE_BOUND_STAYS).
    "care_instruction_bindings", "care_instruction_selections", *HOLDS)
# Shown on the preview as staying: collection, and the field that names the horse.
SHOWN_STAYING: Dict[str, str] = {"invoices": "horse_id", "provider_invoices": "horse_id", "incidents": "horse_id",
                                 # Evidence that stays (lead, 11 Nov 2026), named so the person merging knows it won't follow:
                                 "training_event_results": "horse_id", "rider_assessments": "horse_id",
                                 # Not provider_visit_notes: they still stay, but they reach anyone only through a share the
                                 # owner side gave (#1505), so the person merging is never told they exist (lead, 15 Nov 2026).
                                 "planned_rides": "horse_id",
                                 # FF-48-R005 PR D (HLC, 22 Nov 2026): a ride a rider added to the training log is read
                                 # there by staff, the trainer and the horse's people, so the person merging is told it stays.
                                 "rider_ride_entries": "horse_id",
                                 "lease_agreement_copies": "horse_id", "medication_logs": "horse_id", "provider_visits": "horse_ids"}
NAME_ONLY: Tuple[str, ...] = ("waitlist_entries", "arena_schedule_blocks", "health_reminders", "health_documents",
                              "medication_administration_logs", "injury_lameness_cases", "weight_condition_entries", "owner_media_updates",
                              "emergency_contacts", "emergency_workflows", "show_entries", "ride_gps_tracks", "document_scan_jobs",
                              "qr_horse_ids")


def classified() -> set:
    return {*MOVES, *ONE_PER_HORSE, *FOLLOWS_HEAD, *STAYS, *NAME_ONLY}
