"""FF-42-R002 (signup review disposition): the legacy review queue's approve stores the status every reader knows.

``POST /api/admin/review-queue/{id}/approve`` stored ``role_status: "approved"``, a value only that route wrote. The
portal's approve (``routes/admin_portal/users.py``) stores ``active``, and the readers that check a person's own row
refuse anything else: for example the participant inbox (``core/participant_inbox.py``), a facility invoice's issuer
(``core/facility_invoice_tax.py``) and an owner's ordinary messages (``core/ordinary_owner_messages.py``). So an
account approved there stayed refused where a portal approval is let in. The approve now stores ``active``, as the
portal does, and the history lists every decided account by when it was decided, whichever route decided it.

A data fix, with no switch. Rows already stored as ``approved`` are not changed here.
"""
from __future__ import annotations

import pytest

from core.auth import create_token
from privileged_session_support import establish_privileged_session
from routes import admin_review

BARN = "barn-review"
STAFF, HELD, PORTAL_DONE, NEVER = "rq-staff", "rq-held", "rq-portal", "rq-never"


def _person(uid, role, **extra):
    return {"id": uid, "barn_id": BARN, "role": role, "full_name": uid, "email": f"{uid}@example.invalid",
            "email_verified": True, "account_status": "active", "signup_source": "marketplace",
            "minor_status": "adult", **extra}


@pytest.fixture
def world(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Synthetic Barn", "status": "active"})
    db.users.insert_many([
        _person(STAFF, "admin", platform_role="super_admin", role_status="active", signup_source=None),
        _person(HELD, "horse_owner", role_status="pending_review", created_at="2026-11-01T00:00:00+00:00"),
        _person(PORTAL_DONE, "trainer", role_status="active", review_decided_at="2026-11-02T00:00:00+00:00",
                review_decided_by=STAFF),
        _person(NEVER, "horse_owner", role_status="active"),
    ])
    return db


def _staff(db):
    return {"Authorization": "Bearer " + establish_privileged_session(db, STAFF, role="admin", barn_id=BARN)}


def test_the_legacy_approve_stores_active_as_the_portal_does(client, world):
    assert "super_admin" in admin_review._REVIEW_ROLES   # the staff here may run it, with the matrix off or on
    approved = client.post(f"/api/admin/review-queue/{HELD}/approve", headers=_staff(world))
    assert approved.status_code == 200, approved.text
    stored = world.users.find_one({"id": HELD})
    assert (approved.json()["role_status"], stored["role_status"]) == ("active", "active")
    assert (stored.get("review_decided_by"), bool(stored.get("review_decided_at"))) == (STAFF, True)
    decision = world.review_decisions.find_one({"user_id": HELD}, {"_id": 0, "decision": 1, "decided_by": 1})
    assert decision == {"decision": "approved", "decided_by": STAFF}


def test_a_second_approve_is_refused_as_already_decided(client, world):
    headers = _staff(world)
    assert client.post(f"/api/admin/review-queue/{HELD}/approve", headers=headers).status_code == 200
    again = client.post(f"/api/admin/review-queue/{HELD}/approve", headers=headers)
    assert (again.status_code, again.json().get("detail")) == (409, "User is not pending review (current: active).")


def test_an_account_approved_there_is_let_into_its_messages(client, world, monkeypatch):
    """The participant inbox reads the person's own row and refuses any role_status but active
    (core/participant_inbox.current_context), so GET /api/messages/views answered 403 to an owner approved there."""
    monkeypatch.setenv("COMMS_FEATURES", "messages_navigation")
    assert client.post(f"/api/admin/review-queue/{HELD}/approve", headers=_staff(world)).status_code == 200
    owner = {"Authorization": "Bearer " + create_token(HELD, "horse_owner", BARN)}
    views = client.get("/api/messages/views", headers=owner)
    assert (views.status_code, views.json().get("views")) == (200, ["all", "drafts"])


def test_the_history_lists_every_decided_account_whichever_route_decided_it(client, world):
    headers = _staff(world)
    assert client.post(f"/api/admin/review-queue/{HELD}/approve", headers=headers).status_code == 200
    history = client.get("/api/admin/review-queue/history", headers=headers)
    assert history.status_code == 200, history.text
    ids = [item["id"] for item in history.json()["items"]]
    assert (sorted(ids), history.json()["count"]) == (sorted([HELD, PORTAL_DONE]), 2)


def test_the_history_still_lists_an_account_stored_as_approved_before_this_fix(client, world):
    world.users.insert_one(_person("rq-earlier", "trainer", role_status="approved",
                                   review_decided_at="2026-10-01T00:00:00+00:00", review_decided_by=STAFF))
    history = client.get("/api/admin/review-queue/history", headers=_staff(world))
    assert "rq-earlier" in [item["id"] for item in history.json()["items"]]
