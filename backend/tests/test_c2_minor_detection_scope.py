"""FD-2026-09-20-02/03, Requirement C2: is a guardian-created 13 to 17
account still treated as a minor when the sender has no same-barn student
profile lookup path?

Today the answer is no. ``resolve_minor_recipients`` looks the recipient up
in student profiles and rider rows scoped to the *sender's* barn, and never
reads the recipient's own user row, so a provider granted a horse in another
barn, a trainer at another facility, or an admin of a second barn sees the
minor as an adult: no guardian copy, no hold, no fail-closed unknown.
``test_minor_messaging_rules.py`` pins that "other barns drop".

These tests state the required behaviour and are marked as expected failures
until the founder confirms the fix (the directive: classification must come
from the user account's own minor status, not only from a same-barn student
profile or rider row). Removing the markers is the fix's acceptance.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("MONGO_URL", "mongodb" + "://127.0.0.1:27017/?serverSelectionTimeoutMS=3000")
os.environ.setdefault("DB_NAME", "test_database")
BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_minor_messaging_rules import _db, mc  # noqa: E402

C2 = pytest.mark.xfail(strict=True, reason="C2 finding: recipient minor status is resolved only through the sender's barn")


def _resolve_from(db, sender_barn: str, *ids: str):
    return {r["user_id"]: r for r in asyncio.run(mc.resolve_minor_recipients(db, barn_id=sender_barn, user_ids=list(ids)))}


@C2
def test_a_provider_granted_a_horse_in_another_barn_still_sees_the_teen_as_a_minor():
    db = _db()  # teen-1's profile and guardian link live in barn-1
    db.horse_provider_assignments.rows.append({"id": "hpa", "horse_id": "h-1", "barn_id": "barn-1",
                                               "provider_user_id": "vet-far", "status": "active"})
    by_user = _resolve_from(db, "barn-2", "teen-1")
    assert by_user["teen-1"]["rule"] == "guardian_copy"
    assert by_user["teen-1"]["guardian_user_ids"] == ["aunt-1"]


@C2
def test_a_trainer_at_another_facility_still_sees_the_under_13_as_guardian_only():
    db = _db()
    by_user = _resolve_from(db, "barn-2", "kid-1")
    assert by_user["kid-1"]["rule"] == "guardian_only"
    assert by_user["kid-1"]["guardian_user_ids"] == ["mom-1", "dad-1"]


@C2
def test_an_admin_of_a_second_barn_still_fails_closed_on_an_unknown_age():
    db = _db()
    by_user = _resolve_from(db, "barn-2", "mystery-1")
    assert by_user["mystery-1"]["rule"] == "guardian_only" and by_user["mystery-1"]["minor_status"] == "unknown"


@C2
def test_the_user_accounts_own_minor_status_classifies_when_no_profile_is_reachable():
    """A guardian-created 13 to 17 account carries minor_status, birthdate and
    student_profile_id on its user row (routes/student_guardians.py issue-login);
    the classification must be reachable from that row alone."""
    db = _db()
    db.users.rows.append({"id": "issued-1", "role": "rider", "barn_id": "barn-1", "minor_status": "minor_13_to_17",
                          "birthdate": "2011-05-01", "student_profile_id": "sp-teen"})
    by_user = _resolve_from(db, "barn-3", "issued-1")
    assert by_user["issued-1"]["minor_status"] == "minor_13_to_17" and by_user["issued-1"]["rule"] == "guardian_copy"


def test_today_the_same_barn_lookup_is_the_only_path_and_other_barns_drop():
    """The current behaviour, stated plainly so the report and the fix have a
    baseline: the same recipients resolve from barn-1 and vanish from barn-2."""
    db = _db()
    assert set(_resolve_from(db, "barn-1", "kid-1", "teen-1", "mystery-1")) == {"kid-1", "teen-1", "mystery-1"}
    assert _resolve_from(db, "barn-2", "kid-1", "teen-1", "mystery-1") == {}
