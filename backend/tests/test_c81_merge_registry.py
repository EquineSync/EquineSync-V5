"""C81: every collection that names a horse is classified, so a new record can't quietly stay behind on a merged profile."""
from __future__ import annotations

import re
from pathlib import Path

from core import horse_merge_registry as registry

BACKEND = Path(__file__).resolve().parents[1]
HORSE_FIELD = r"""["'](?:horse_id|horse_ids|linked_horse_ids|subject_horse_ids|affected_horse_ids|feed_horse_id|substitute_horse_id|actual_horse_id)["']"""
READ_OR_WRITE = r"(?:find_one|find|count_documents|update_one|update_many|insert_one|insert_many|delete_one|delete_many|replace_one|find_one_and_update)"
CALL = re.compile(rf"\bdb\.(\w+)\.{READ_OR_WRITE}\((?:[^)]{{0,240}}?){HORSE_FIELD}", re.S)
# Named in code that isn't about a horse's own record, or by a variable the scan can't see.
NOT_RECORDS = {"horses", "users", "owners", "riders"}


def _sources():
    for folder in ("core", "routes"):
        yield from (BACKEND / folder).rglob("*.py")
    yield from BACKEND.glob("*.py")


def _found():
    return {match.group(1) for path in _sources() for match in CALL.finditer(path.read_text(errors="ignore"))} - NOT_RECORDS


def _named_by_a_constant():
    """A collection named by a module constant, in a module that reads a horse id: the scan above can't see these."""
    constant = re.compile(r'^([A-Z][A-Z_]*)\s*=\s*"([a-z][a-z0-9_]+)"\s*$', re.M)
    found = set()
    for path in _sources():
        text = path.read_text(errors="ignore")
        if '"horse_id"' not in text:
            continue
        for name, value in constant.findall(text):
            if "_" in value and re.search(rf"db\[(?:\w+\.)?{name}\]", text):
                found.add(value)
    return found


# Named in a module that reads a horse, but they hold no record of one.
NOT_HORSE_RECORDS = {
    "ai_draft_reviews", "ai_official_save_locks", "ai_usage_daily", "arena_schedule_share_settings", "backlog_audit_events",
    "barn_location_share_settings", "care_direct_contacts", "care_help_settings", "community_help_members", "community_help_settings",
    "community_help_task_slots", "facility_location_revisions", "facility_locations", "launch_signals", "private_input_recovery",
    "provider_service_plan_settings", "provider_services", "provider_visit_prep_templates", "rider_assessment_held_notices",
    "service_openings", "training_event_costs", "training_event_itinerary_acks", "training_event_ride_time_imports",
    "training_event_templates", "training_events", "training_programs", "turnout_plan_designees", "watch_acknowledgements",
    "notification_deliveries", "training_event_location_consents",
    # Finance stores rider-party designations, versioned estimates and command receipts.
    # Horse IDs from Training entries are used to calculate fees and omitted from the stored lines.
    "event_estimate_designations", "event_estimate_shares", "event_estimate_commands",
    "event_estimate_expiry_emails",   # one row per expiry notice: whether it was emailed
    "owner_record_invitations",   # core/owner_record_links: keyed by the owner record, never by a horse
    # core/facility_maintenance: its teams, routes, visits, contacts and memberships hold no horse; the module names a
    # horse id only to fence the incident a ticket links to (FD-27, #1705).
    "maintenance_teams", "maintenance_routes", "maintenance_visits", "facility_contacts", "account_memberships",
    # core/contact_blocks (FF-28-R008): who blocked whom in a barn. It reads a horse only to find who is assigned to the
    # blocker's horse; a block row holds no horse.
    "contact_blocks",
    # routes/pulse.py: a barn's visibility policy (which counts owners see). The pulse names a horse id only to fence its
    # counts (FD-27, #1772); a policy row holds no horse.
    "barn_visibility_policies",
}


def test_every_collection_read_by_a_horse_id_is_classified():
    missing = sorted((_found() | _named_by_a_constant()) - registry.classified() - NOT_HORSE_RECORDS)
    assert not missing, f"Say what a merge does with these in core/horse_merge_registry.py: {missing}"


def test_nothing_is_both_moved_and_kept():
    assert not set(registry.MOVES) & set(registry.STAYS)
    assert not set(registry.ONE_PER_HORSE) & set(registry.STAYS)


def test_the_founders_answers_are_held():
    # C93: evidence stays. C95: running money stays for a person to end and set up again.
    for collection in ("task_events", "task_completions", "medication_logs", "recurring_charges"):
        assert collection in registry.STAYS and collection not in registry.MOVES
    # Authority never moves by merge.
    for collection in registry.HOLDS:
        assert collection not in registry.MOVES
