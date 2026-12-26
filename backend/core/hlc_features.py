"""Per-environment switches for Horse Lifecycle (HLC) features.

Staging runs with ``APP_ENV=production`` (docs/PILOT_SUPPORT_RUNBOOK.md), so
the environment name cannot tell staging from production. Each HLC feature is
instead named in ``HLC_FEATURES``, a comma-separated list set per Render
service. Unset means every HLC feature is off, which is the production default.
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_VAR = "HLC_FEATURES"
STAGED_TRANSFERS = "staged_transfers"
# FF-05-R009: optional Gmail inbox import (docs/INBOX_GMAIL_IMPORT.md).
INBOX_GMAIL = "inbox_gmail"
# FF-07-R004 gap 3: a transfer holds the previous owner's grants for the new
# owner's review (core/transfer_grant_review.py).
TRANSFER_GRANT_REVIEW = "transfer_grant_review"
# FF-06-R004: the passport projection read (core/horse_passport_projection.py).
PASSPORT_PROJECTION = "passport_projection"
# FF-07-R002: a lease starts when its agreement is signed (core/leasee_grants.py), not when it is granted.
LEASE_AGREEMENT_ACTIVATION = "lease_agreement_activation"
# FF-07-R002 slice R: a lessee's planned rides on a leased horse (core/planned_rides.py).
PLANNED_RIDES = "planned_rides"
# FF-07-R002 slice S: the owner's approval to take a leased horse to a show (core/show_approvals.py).
SHOW_APPROVALS = "show_approvals"
# FF-06-R001 and R002: the owner changes identity; others ask (core/horse_identity_authority.py, founder C83 and C84).
IDENTITY_AUTHORITY = "identity_authority"
# FF-06-R005, founder C81: a duplicate merge also moves the duplicate's records (core/horse_merge_registry.py).
MERGE_MOVES_RECORDS = "merge_moves_records"
# FF-05-R010: an explicit record of who has an operational setup step (core/setup_step_assignments.py, founder C86).
SETUP_STEP_ASSIGNMENT = "setup_step_assignment"
# Founder C103, read alignment: a guardian link counts only for a ward known to be a minor (core/care_item_instructions.py).
# Read through known_minors_only(), as a parent must have a way to record the age.
KNOWN_MINOR_GUARDIANS = "known_minor_guardians"
# Founder, 8 Nov 22:29Z (#1191, option C): "a guardian account can never be a minor". No guardian link is made for a known
# minor, and a known minor holding one acts as nobody's owner through it (routes/student_guardians.py, core/leasee_grants.py).
GUARDIAN_NEVER_MINOR = "guardian_never_minor"
# Founder, 8 Nov 22:29Z (item 2, #1187): an owner may undo a removal they made on a horse (core/horse_ledger_grants.py
# undo_removal; the owner's access panel shows "Undo Removal" on an approved one).
REMOVAL_UNDO = "removal_undo"
# Founder, 9 Nov 01:54Z (14d): the owner sees who recorded each clinical entry, with their role and organisation at
# the time, including entries recorded at a barn the horse has left (core/authorship.py).
HISTORICAL_ATTRIBUTION = "historical_attribution"

# Founder 14b; the lead's six conditions, 9 Nov 19:52Z: barn management invites an owner record's owner, and accepting
# links the record to their account (core/owner_record_links.py), the first writer of that link.
OWNER_INVITATIONS = "owner_invitations"
# FF-46-R007 (lead, 22 Nov 2026): a service ending names the engagement that ends, and the professional whose own
# engagement it is may open it (core/horse_stays.py).
SERVICE_ENDING_LINKS = "service_ending_links"
# FF-06-R008-A (founder 14c and answer 19; the lead's rulings and four conditions, 22 Nov 2026): the barn corrects a
# vet record, an injury, or an Injury & lameness or Health documents record it entered, keeping every earlier version
# (core/clinical_corrections.py). Off: create-only as before, and the modules' PATCH overwrites in place.
CLINICAL_CORRECTIONS = "clinical_corrections"
# FU-HLC-01 slice 1: a horse's profile photo is uploaded and kept by EquineSync (core/horse_photo.py, through
# core/media_attachments.py). Off: the photo routes answer 404 and both horse reads return the stored rows as before.
HORSE_PROFILE_PHOTO = "horse_profile_photo"

def enabled(feature: str, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}


def known_minors_only() -> bool:
    """On only where a guardian can save the age (/me/ages-to-record), so this switch alone can't leave a parent stuck."""
    from core import minor_sender_policy
    return enabled(KNOWN_MINOR_GUARDIANS) and minor_sender_policy.setup_open()
