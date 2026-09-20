"""FD-2026-09-20-02/03, Requirement C2: is a guardian-created 13 to 17
account still treated as a minor when the sender has no same-barn student
profile lookup path?

Today the answer is no. ``resolve_minor_recipients`` looks the recipient up
in student profiles and rider rows scoped to the *sender's* barn, and never
reads the recipient's own user row, so a provider granted a horse in another
barn, a trainer at another facility, or an admin of a second barn sees the
minor as an adult: no guardian copy, no hold, no fail-closed unknown.
``test_minor_messaging_rules.py`` pins that "other barns drop".

These tests state the required behaviour. They were expected failures until
the founder confirmed the fix on 20 Sep 2026; the markers are gone and the
resolver now classifies from the recipient's own records in any barn.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import _db, mc  # noqa: E402



def _resolve_from(db, sender_barn: str, *ids: str):
    return {r["user_id"]: r for r in asyncio.run(mc.resolve_minor_recipients(db, barn_id=sender_barn, user_ids=list(ids)))}


def test_a_provider_granted_a_horse_in_another_barn_still_sees_the_teen_as_a_minor():
    db = _db()  # teen-1's profile and guardian link live in barn-1
    db.horse_provider_assignments.rows.append({"id": "hpa", "horse_id": "h-1", "barn_id": "barn-1",
                                               "provider_user_id": "vet-far", "status": "active"})
    by_user = _resolve_from(db, "barn-2", "teen-1")
    assert by_user["teen-1"]["rule"] == "guardian_copy"
    assert by_user["teen-1"]["guardian_user_ids"] == ["aunt-1"]


def test_a_trainer_at_another_facility_still_sees_the_under_13_as_guardian_only():
    db = _db()
    by_user = _resolve_from(db, "barn-2", "kid-1")
    assert by_user["kid-1"]["rule"] == "guardian_only"
    assert by_user["kid-1"]["guardian_user_ids"] == ["mom-1", "dad-1"]


def test_an_admin_of_a_second_barn_still_fails_closed_on_an_unknown_age():
    db = _db()
    by_user = _resolve_from(db, "barn-2", "mystery-1")
    assert by_user["mystery-1"]["rule"] == "guardian_only" and by_user["mystery-1"]["minor_status"] == "unknown"


def test_the_user_accounts_own_minor_status_classifies_when_no_profile_is_reachable():
    """A guardian-created 13 to 17 account carries minor_status, birthdate and
    student_profile_id on its user row (routes/student_guardians.py issue-login);
    the classification must be reachable from that row alone."""
    db = _db()
    db.users.rows.append({"id": "issued-1", "role": "rider", "barn_id": "barn-1", "minor_status": "minor_13_to_17",
                          "birthdate": "2011-05-01", "student_profile_id": "sp-teen"})
    by_user = _resolve_from(db, "barn-3", "issued-1")
    assert by_user["issued-1"]["minor_status"] == "minor_13_to_17" and by_user["issued-1"]["rule"] == "guardian_copy"


def test_the_sender_barn_no_longer_changes_who_is_a_minor():
    db = _db()
    from_home = _resolve_from(db, "barn-1", "kid-1", "teen-1", "mystery-1", "grown-1", "nobody")
    from_away = _resolve_from(db, "barn-2", "kid-1", "teen-1", "mystery-1", "grown-1", "nobody")
    assert from_home == from_away
    assert set(from_home) == {"kid-1", "teen-1", "mystery-1"}  # adults and unknown ids still drop


def test_an_account_status_never_loosens_a_linked_profile():
    db = _db()
    db.users.rows.append({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "minor_status": "adult",
                          "student_profile_id": "sp-kid"})
    by_user = _resolve_from(db, "barn-2", "kid-1")
    assert by_user["kid-1"]["minor_status"] == "under_13" and by_user["kid-1"]["rule"] == "guardian_only"
