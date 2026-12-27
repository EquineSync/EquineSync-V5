"""A minor owner's guardian is on the horse's owner side only through a guardian link that still stands (lead, 1 Nov
2026, after Providers' #894 review): suspended, disputed, expired, restricted, unscoped, pending, revoked or
cross-barn links fail closed, for reads and acts alike. owner_side_basis says which basis applies and, for an acting
caller, whether the guardian's link grants a required scope. Fake DB, no network."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core import care_item_instructions as cii
from core import minor_safety

from .test_community_help import PARENT, _seeded_db, _user

BARN = "barn-1"
HORSE = {"id": "horse-k", "barn_id": BARN, "owner_id": "minor-1"}
PAST = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
FUTURE = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
VALID = {"id": "gl-1", "student_profile_id": "sp-minor-1", "guardian_user_id": "parent-1", "barn_id": BARN,
         "status": "active", "authority_scopes": ["COMMUNICATION"]}


def run(coro):
    return asyncio.run(coro)


def _world(monkeypatch, **link_changes):
    db = _seeded_db()
    db.seed("horses", [dict(HORSE)])
    db.seed("users", [_user("minor-1", "rider")])
    db.seed("student_profiles", [{"id": "sp-minor-1", "barn_id": BARN, "user_id": "minor-1"}])
    link = {**VALID, **link_changes}
    db.seed("guardian_links", [{k: v for k, v in link.items() if v is not None}])

    async def resolve(db_, *, barn_id, user_ids):  # the message path resolved this guardian (status alone)
        return ([{"user_id": "minor-1", "student_profile_id": "sp-minor-1", "guardian_user_ids": ["parent-1"]}]
                if "minor-1" in list(user_ids) else [])
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    return db


def test_a_guardian_whose_link_stands_is_on_the_owner_side(monkeypatch):
    db = _world(monkeypatch)
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is True
    run(cii._require_owner_side(db, PARENT, HORSE, BARN))  # acts
    assert run(cii.owner_side_basis(db, _user("parent-9", "parent"), HORSE, BARN)) is None
    db = _world(monkeypatch, expires_at=FUTURE)  # a link that expires later still stands today
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is True


INVALID = {
    "suspended_at": {"suspended_at": PAST},
    "suspended": {"suspended": True},
    "disputed": {"disputed": True},
    "expired": {"expires_at": PAST},
    "restricted_scope": {"restricted_scopes": ["COMMUNICATION"]},
    "restricted_other_scope": {"restricted_scopes": ["BILLING_PAYMENT"]},
    "restricted_workflow": {"restricted_workflows": ["messaging"]},
    "no_scopes": {"authority_scopes": []},
    "scopes_missing": {"authority_scopes": None},
    "pending": {"status": "pending"},
    "revoked": {"status": "revoked"},
    "other_barn": {"barn_id": "barn-2"},
    "no_guardian_named": {"guardian_user_id": None},
}


@pytest.mark.parametrize("state", sorted(INVALID))
def test_a_link_that_does_not_stand_fails_closed_for_reads_and_acts(monkeypatch, state):
    db = _world(monkeypatch, **INVALID[state])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) is None
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is False  # every owner-side read
    with pytest.raises(HTTPException) as err:
        run(cii._require_owner_side(db, PARENT, HORSE, BARN))  # every owner-side act
    assert err.value.status_code == 403


def test_without_a_student_profile_or_a_link_there_is_no_guardian(monkeypatch):
    db = _world(monkeypatch)
    db.student_profiles.rows.clear()
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is False
    db = _world(monkeypatch)
    db.guardian_links.rows.clear()
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is False


def test_an_acting_caller_can_require_a_guardian_scope(monkeypatch):
    db = _world(monkeypatch)
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN, guardian_scope="COMMUNICATION")) == cii.OWNER_SIDE_GUARDIAN
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN, guardian_scope="BILLING_PAYMENT")) is None
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN, guardian_scope="communication")) == cii.OWNER_SIDE_GUARDIAN
    # Any restriction refuses the link, asked with a scope or without one (R2).
    db = _world(monkeypatch, authority_scopes=["COMMUNICATION", "BILLING_PAYMENT"], restricted_scopes=["BILLING_PAYMENT"])
    for scope in ("BILLING_PAYMENT", "COMMUNICATION", "", None):
        assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN, guardian_scope=scope)) is None, scope
    db = _world(monkeypatch, restricted_workflows=["messaging"])
    for scope in ("COMMUNICATION", "", None):
        assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN, guardian_scope=scope)) is None, scope


def test_the_basis_names_owners_and_record_people_too(monkeypatch):
    db = _world(monkeypatch)
    db.seed("horses", [{"id": "horse-a", "barn_id": BARN, "owner_id": "adult-1"},
                       {"id": "horse-b", "barn_id": BARN, "owner_id": "own-rec-b"}])
    db.seed("owners", [{"id": "own-rec-b", "barn_id": "barn-old", "user_id": "rec-person"}])
    horse_a = next(h for h in db.horses.rows if h["id"] == "horse-a")
    horse_b = next(h for h in db.horses.rows if h["id"] == "horse-b")
    assert run(cii.owner_side_basis(db, _user("adult-1", "horse_owner"), horse_a, BARN)) == cii.OWNER_SIDE_OWNER
    assert run(cii.owner_side_basis(db, _user("rec-person", "horse_owner"), horse_b, BARN)) == cii.OWNER_SIDE_RECORD
    assert run(cii.owner_side_basis(db, _user("rec-person", "horse_owner"), horse_a, BARN)) is None


def test_a_suspended_guardian_cannot_read_the_ledger_over_http(monkeypatch):
    from .test_owner_sees_every_care_item import GUARDIAN, _ledger, ledger_client
    for suspended, expected in ((False, 200), (True, 403)):
        db = _ledger()
        db.horses.rows[0]["primary_owner_id"] = "minor-1"
        db.student_profiles.rows.append({"id": "sp-minor-1", "barn_id": "barn-1", "user_id": "minor-1"})
        db.guardian_links.rows.append({"id": "gl-1", "student_profile_id": "sp-minor-1", "guardian_user_id": "guardian-1",
                                       "barn_id": "barn-1", "status": "active", "authority_scopes": ["COMMUNICATION"],
                                       **({"suspended_at": PAST} if suspended else {})})

        async def resolve(db_, *, barn_id, user_ids):
            return ([{"user_id": "minor-1", "student_profile_id": "sp-minor-1", "guardian_user_ids": ["guardian-1"]}]
                    if "minor-1" in list(user_ids) else [])
        monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
        assert ledger_client(db, GUARDIAN).get("/api/horse-ledger/h-bella/daily-checks").status_code == expected


def test_a_malformed_link_or_unreadable_expiry_is_refused_not_an_error(monkeypatch):
    from datetime import datetime as dt
    from core import minor_safety
    student = {"id": "sp-minor-1", "barn_id": BARN}
    assert minor_safety.guardian_link_stands(dict(VALID), student=student, as_of=dt(2026, 11, 1)) is True  # naive as_of
    for change in ({"expires_at": "not-a-date"}, {"authority_scopes": 5}, {"restricted_workflows": 1}):
        assert minor_safety.guardian_link_stands({**VALID, **change}, student=student) is False, change
        db = _world(monkeypatch, **change)
        assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is False, change


@pytest.mark.parametrize("blocking", [{"disputed": True}, {"suspended_at": PAST}, {"suspended": True},
                                      {"status": "suspended"}, {"status": "disputed"},
                                      {"restricted_scopes": ["COMMUNICATION"]}, {"restricted_workflows": ["messaging"]},
                                      {"status": "on_hold"}],
                         ids=["disputed", "suspended_at", "suspended", "status_suspended", "status_disputed",
                              "restricted_scope", "restricted_workflow", "unknown_status"])
def test_a_suspended_or_disputed_row_outweighs_a_clean_duplicate(monkeypatch, blocking):
    """Fail closed per guardian and student (lead, 1 Nov 2026): a clean row does not carry past a dispute."""
    db = _world(monkeypatch)
    db.seed("guardian_links", [{**VALID, "id": "gl-2", **blocking}])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) is None
    assert run(cii.speaks_for_horse(db, PARENT, HORSE, BARN)) is False
    with pytest.raises(HTTPException) as err:
        run(cii._require_owner_side(db, PARENT, HORSE, BARN))
    assert err.value.status_code == 403


def test_a_clean_link_stands_alone_and_beside_an_old_revoked_one(monkeypatch):
    db = _world(monkeypatch)
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN
    db.seed("guardian_links", [{**VALID, "id": "gl-old", "status": "revoked"},
                               {**VALID, "id": "gl-pending", "status": "pending"}])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN


def test_more_link_rows_than_can_be_read_are_refused(monkeypatch):
    db = _world(monkeypatch)
    db.seed("guardian_links", [{**VALID, "id": f"gl-x{n}"} for n in range(minor_safety.GUARDIAN_LINK_ROWS_CAP)])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) is None


@pytest.mark.parametrize("lapsed", [{"status": "revoked", "disputed": True}, {"status": "revoked", "suspended_at": PAST},
                                    {"status": "expired", "disputed": True},
                                    {"status": "pending", "restricted_scopes": ["COMMUNICATION"]},
                                    {"expires_at": PAST}],
                         ids=["revoked_disputed", "revoked_suspended", "expired_status", "pending", "clean_past_date"])
def test_a_lapsed_row_keeps_its_markers_but_blocks_nothing(monkeypatch, lapsed):
    """Staff may revoke a disputed link and link the guardian again: the old row's markers do not shut the new one."""
    db = _world(monkeypatch)
    db.seed("guardian_links", [{**VALID, "id": "gl-old", **lapsed}])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN


def test_exactly_the_readable_number_of_clean_rows_still_stands(monkeypatch):
    db = _world(monkeypatch)
    db.seed("guardian_links", [{**VALID, "id": f"gl-x{n}"} for n in range(minor_safety.GUARDIAN_LINK_ROWS_CAP - 1)])
    rows = [r for r in db.guardian_links.rows if r["guardian_user_id"] == "parent-1"]
    assert len(rows) == minor_safety.GUARDIAN_LINK_ROWS_CAP
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN


@pytest.mark.parametrize("signal", [{"status": "suspended", "expires_at": PAST}, {"status": "disputed", "expires_at": PAST},
                                    {"disputed": True, "expires_at": PAST}, {"suspended_at": PAST, "expires_at": PAST},
                                    {"restricted_scopes": ["COMMUNICATION"], "expires_at": PAST},
                                    {"restricted_workflows": ["messaging"], "expires_at": PAST}],
                         ids=["status_suspended", "status_disputed", "marker_disputed", "marker_suspended",
                              "restricted_scope", "restricted_workflow"])
def test_a_suspension_or_dispute_outlasts_its_expiry_date(monkeypatch, signal):
    """A suspension or dispute is a safety signal about the guardian (lead, 2 Nov 2026): a past expiry date does not
    turn it into a lapsed row; only a revoked, expired or pending status does."""
    db = _world(monkeypatch)
    db.seed("guardian_links", [{**VALID, "id": "gl-sig", **signal}])
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) is None


def test_own_authority_comes_before_acting_for_a_minor(monkeypatch):
    """Providers, 2 Nov 2026: a person on an owner record of the horse who also guards its minor co-owner is
    "record", so a caller that refuses guardians still admits them in their own right."""
    db = _world(monkeypatch)
    db.seed("owners", [{"id": "own-rec-p", "barn_id": BARN, "user_id": PARENT["id"]}])
    horse = {**HORSE, "secondary_owner_ids": ["own-rec-p"]}
    assert run(cii.owner_side_basis(db, PARENT, horse, BARN)) == cii.OWNER_SIDE_RECORD
    assert run(cii.owner_side_basis(db, PARENT, HORSE, BARN)) == cii.OWNER_SIDE_GUARDIAN  # guardian only
