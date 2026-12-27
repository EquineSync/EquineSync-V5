"""Reinstatement releases a guardian's parked rider-assessment notices (lead, 2 Nov).

`POST /admin/portal/users/{user_id}/reactivate` calls
`core.rider_assessments.release_held_notices_for_guardian` after a real
reactivation, so a guardian whose account was suspended is told about a
correction held while they could not be. A no-op reactivation (the account was
already active) does not call it, and a failure in it never fails the
reactivation.

Real app and MongoDB, on Training's rider-assessment fixtures.
"""
from __future__ import annotations

import uuid

from privileged_session_support import establish_privileged_session
from test_rider_assessments import BARN, _dates_now, db, ok, rate, record  # noqa: F401  (shared fixtures)
from test_rider_assessment_family import _held, _lapse, _notices, family, fh  # noqa: F401
import test_rider_assessments as base


def _operator(db):  # noqa: F811
    uid = "platform_" + uuid.uuid4().hex[:8]
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "role": "admin", "barn_id": BARN,
                         "platform_role": "super_admin", "role_status": "active", "account_status": "active",
                         "email_verified": True, "full_name": "Operator"})
    token = establish_privileged_session(db, uid, role="admin", barn_id=BARN)
    return {"Authorization": f"Bearer {token}"}


def _reactivate(client, operator, user_id):
    # An Idempotency-Key names the action where the canonical admin routes require one.
    r = client.post(f"/api/admin/portal/users/{user_id}/reactivate",
                    headers={**operator, "Idempotency-Key": "reactivate-" + uuid.uuid4().hex[:12]})
    assert r.status_code == 200, r.text
    return r.json()


def _parked_correction(client, family):  # noqa: F811
    """A correction made while the minor's guardian link had lapsed, then parked because the
    guardian's own account is suspended when the link stands again."""
    row = ok(record(client, "react-1", rider="r_minor", user="manager_ra"))
    _lapse(family)
    fixed = ok(base.correct(client, row, "react-2", user="manager_ra", reason="Held", ratings=rate(3, "developing")))
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "suspended"}})
    family.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "active"}})
    ok(client.get("/api/riders/r_minor/assessments", headers=fh("manager_ra")))
    assert _held(family)[0]["state"] == "waiting_no_guardian"
    assert fixed["id"] not in {n["event_id"] for n in _notices(family)}
    return fixed


def test_reactivating_a_suspended_guardian_sends_the_parked_notice_once(client, family):  # noqa: F811
    fixed = _parked_correction(client, family)
    operator = _operator(family)
    body = _reactivate(client, operator, "guardian_ra")
    assert body["account_status"] == "active" and not body.get("_noop")
    told = [n for n in _notices(family) if n["event_id"] == fixed["id"]]
    assert len(told) == 1 and told[0]["title"] == "An assessment of Tia was corrected"
    again = _reactivate(client, operator, "guardian_ra")  # already active now: a no-op, nothing new
    assert again.get("_noop") is True
    assert len([n for n in _notices(family) if n["event_id"] == fixed["id"]]) == 1


def test_a_no_op_reactivation_does_not_look_at_parked_notices(client, family):  # noqa: F811
    fixed = _parked_correction(client, family)
    # Made active by a path with no hook, so the reactivation below changes nothing.
    family.users.update_one({"id": "guardian_ra"}, {"$set": {"account_status": "active"}})
    body = _reactivate(client, _operator(family), "guardian_ra")
    assert body.get("_noop") is True
    assert fixed["id"] not in {n["event_id"] for n in _notices(family)}
    assert _held(family)[0]["released_at"] is None


def test_a_release_that_fails_never_fails_the_reactivation(client, family, monkeypatch):  # noqa: F811
    from core import rider_assessments

    async def boom(*_args, **_kwargs):
        raise RuntimeError("release unavailable")
    monkeypatch.setattr(rider_assessments, "release_held_notices_for_guardian", boom)
    _parked_correction(client, family)
    body = _reactivate(client, _operator(family), "guardian_ra")
    assert body["account_status"] == "active"
    assert family.users.find_one({"id": "guardian_ra"})["account_status"] == "active"



def test_a_deleted_account_cannot_be_reactivated(client, db):  # noqa: F811
    """The lead's ruling of 15 Nov (I1 record): a deleted account's details are already removed, so reactivating it
    restores nothing and would leave an active empty account the 90-day purge skips. Refused, and it stays deleted."""
    operator = _operator(db)
    db.users.insert_one({"id": "gone_ra", "email": "deleted-gone_ra@deleted.local", "role": "horse_owner",
                         "barn_id": BARN, "account_status": "deleted", "deleted_at": "2026-08-01T00:00:00+00:00",
                         "full_name": "Deleted user", "role_status": "active"})
    r = client.post("/api/admin/portal/users/gone_ra/reactivate",
                    headers={**operator, "Idempotency-Key": "reactivate-" + uuid.uuid4().hex[:12]})
    assert (r.status_code, r.json()["detail"]) == (409, "This account was deleted, so it can't be reactivated.")
    assert db.users.find_one({"id": "gone_ra"})["account_status"] == "deleted"


def test_registered_reactivation_delivers_parked_notice_once(client, family):
    from test_admin_editor_recovery import cmd

    fixed = _parked_correction(client, family)
    headers = _operator(family)
    target = "guardian_ra"
    adapter = "admin_user_action_editor"
    source = client.get(f"/api/editor-sources/{adapter}", params={"subject_id": target}, headers=headers)
    body = cmd(target, {}, ok(source)["source_version"], key="restore-guardian-notices")
    body["context"]["record_id"] = "reactivate"

    url = f"/api/editor-commands/{adapter}/reactivate"
    first = ok(client.post(url, json=body, headers=headers))
    assert family.users.find_one({"id": target})["account_status"] == "active"
    assert _held(family)[0]["outcome"] == "sent"
    assert ok(client.post(url, json=body, headers=headers)) == first
    notices = [n for n in _notices(family) if n["event_id"] == fixed["id"]]
    assert [n["user_id"] for n in notices] == [target]


def test_a_settled_reactivation_looks_again_and_releases_nothing_the_second_time(client, family, monkeypatch):  # noqa: F811
    """G6: the reactivation's follow-up runs in its completion, so a resend that settles it runs the release again.
    The release is keyed on the notice, so the second one sends nothing new."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    from pymongo.errors import AutoReconnect
    from core import rider_assessments

    fixed = _parked_correction(client, family)
    real, calls = rider_assessments.release_held_notices_for_guardian, []

    async def counted(*args, **kwargs):
        calls.append(args[2])
        return await real(*args, **kwargs)
    monkeypatch.setattr(rider_assessments, "release_held_notices_for_guardian", counted)
    read, state = AsyncIOMotorCollection.find_one, {"armed": True}

    async def answer_lost(self, *args, **kwargs):
        projection = args[1] if len(args) > 1 else kwargs.get("projection")
        # the route's read of the account it answers with, after the release: its answer is lost once
        if calls and state["armed"] and self.name == "users" and "reactivated_at" in (projection or {}):
            state["armed"] = False
            raise AutoReconnect("synthetic: the answer was lost")
        return await read(self, *args, **kwargs)
    operator, key = _operator(family), "reactivate-settle-" + uuid.uuid4().hex[:12]
    with monkeypatch.context() as once:
        once.setattr(AsyncIOMotorCollection, "find_one", answer_lost)
        lost = client.post("/api/admin/portal/users/guardian_ra/reactivate", headers={**operator, "Idempotency-Key": key})
    assert lost.status_code == 503 and lost.json()["detail"]["code"] == "admin_action_uncertain", lost.text
    assert calls == ["guardian_ra"]
    told = [n for n in _notices(family) if n["event_id"] == fixed["id"]]
    assert len(told) == 1
    settled = client.post("/api/admin/portal/users/guardian_ra/reactivate", headers={**operator, "Idempotency-Key": key})
    assert settled.status_code == 200 and settled.json()["reconciled"] is True, settled.text
    assert calls == ["guardian_ra", "guardian_ra"]  # looked at again
    assert [n for n in _notices(family) if n["event_id"] == fixed["id"]] == told  # and nothing new was sent
