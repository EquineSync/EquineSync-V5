"""What the old barn kept about a horse that left, once its management removes it: the clinical side is archived, not
deleted (the product answer of 24 Dec 2026, 09:38Z; the lead on #1672, 8028475205 and 8033271976).

An archived row stays where it is, stamped with when the removal ran (``ARCHIVED_AT``, the start of its seven-year
clock: core/retention ``CLINICAL_RECORD_COLLECTIONS``) and which move it was (``ARCHIVED_BY_MOVE``). Every read of these
collections leaves it out with ``NOT_ARCHIVED``; tests/test_clinical_archive_read_guard.py finds each read and fails on
one without it. It isn't ``archived_at``: that already means other things here, and would bring the row into the
30-day pass.
"""
from __future__ import annotations

from typing import Any, Dict

ARCHIVED_AT = "retained_archived_at"
ARCHIVED_BY_MOVE = "retained_archived_by_move_id"

# The clinical side of what the old barn kept (core/horse_moves.RETAINED_COLLECTIONS and the medication logs). Wellness
# checks count as clinical: a horse health record, kept with the rest (the lead, 8028475205).
COLLECTIONS = ("medications", "medication_logs", "vet_records", "farrier_history", "injuries", "wellness")

# A row this removal hasn't archived: the stamp is missing or empty.
NOT_ARCHIVED: Dict[str, Any] = {ARCHIVED_AT: None}
