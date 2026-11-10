"""Founder answer 18, part A (lead-approved 9 Nov 2026): with an owner who can be reached, whoever manages the horse's
profile is told of an identity change request and may nudge the owner, but doesn't decide. POST .../remind sends the
owner side a fresh reminder, at most once a day per request, and the requester's receipt says the owner was reminded.
Behind HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core import hlc_features
from test_identity_request_profile_manager import MAKER, _maker, _owner_not_enrolled
from test_ff06_r002_identity_requests import (OWNER, TRAINER, URL, _ask, _headers, _rid, _seed, _trainer,
                                              switched_on)  # noqa: F401 (switched_on is a fixture)


def _maker_headers():
    return _headers(MAKER, "trainer")


def _remind(client, rid, headers=None):
    return client.post(f"{URL}/requests/{rid}/remind", headers=headers or _maker_headers())


def _reminders(db, uid=OWNER):
    return list(db.notifications.find({"user_id": uid, "event_type": "horse_identity.reminded"}, {"_id": 0}))


def _view_row(client, rid, headers=None):
    rows = client.get(f"{URL}/authority", headers=headers or _maker_headers()).json()["requests"]
    return next(r for r in rows if r["id"] == rid)


def test_the_profile_manager_reminds_a_reachable_owner_but_does_not_decide(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    row = _view_row(client, rid)
    assert (row["can_decide"], row["can_remind"]) == (False, True)
    sent = _remind(client, rid)
    assert sent.status_code == 200, sent.text
    [reminder] = _reminders(db)
    assert "Mae Maker asks you to look at the request to change" in reminder["summary"] and "You decide." in reminder["summary"]
    assert db.audit_log.find_one({"action": "horse_identity.request_reminded", "resource_id": rid})
    assert client.post(f"{URL}/requests/{rid}/accept", json={}, headers=_maker_headers()).status_code in (403, 404)


def test_once_a_day_per_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _remind(client, rid).status_code == 200
    again = _remind(client, rid)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "identity_request_reminded_recently"
    assert len(_reminders(db)) == 1
    day_ago = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    db.horse_identity_requests.update_one({"id": rid}, {"$set": {"last_reminded_at": day_ago}})
    assert _remind(client, rid).status_code == 200
    assert len(_reminders(db)) == 2   # a fresh notice, not the first one again


def test_the_requester_and_other_staff_cannot_remind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    refused = _remind(client, rid, _trainer())
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "identity_request_remind_not_allowed"
    assert _reminders(db) == []


def test_with_the_owner_unreachable_the_manager_decides_and_there_is_nobody_to_remind(client, isolated_app_database):
    db = isolated_app_database
    _owner_not_enrolled(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    row = _view_row(client, rid)
    assert (row["can_decide"], row["can_remind"]) == (True, False)
    assert _remind(client, rid).status_code == 403


def test_the_requesters_receipt_says_the_owner_was_reminded(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _remind(client, rid).status_code == 200
    mine = client.get("/api/me/identity-requests", headers=_trainer()).json()["items"]
    [receipt] = [r for r in mine if r["id"] == rid]
    assert receipt["last_reminded_at"]
    assert _view_row(client, rid, _trainer())["last_reminded_at"] == receipt["last_reminded_at"]
    assert TRAINER   # the requester is the trainer who asked


def test_switched_off_there_is_no_reminder(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    assert _remind(client, rid).status_code == 404


def test_the_profile_manager_is_told_a_request_waits_for_the_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    [told] = list(db.notifications.find({"user_id": MAKER, "event_type": "horse_identity.waiting_for_owner"}, {"_id": 0}))
    assert "The owner decides; you can remind them." in told["summary"]
    assert db.notifications.count_documents({"user_id": MAKER, "event_type": "horse_identity.requested"}) == 0
    assert db.notifications.find_one({"user_id": OWNER, "event_type": "horse_identity.requested"})
    assert db.horse_identity_requests.find_one({"id": rid})["notification"]["state"] == "notified"


def test_the_profile_manager_cannot_remind_about_their_own_request(client, isolated_app_database):
    """Nobody nudges their own request: it went to the owner, and the requester has their own retry if it didn't."""
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _maker_headers(), {"breed": "Arabian"}))
    assert _remind(client, rid).status_code == 403


def test_the_profile_manager_sees_waiting_requests_but_not_closed_ones_or_their_notes(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    closed = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    from test_ff06_r002_identity_requests import _owner
    assert client.post(f"{URL}/requests/{closed}/decline", json={"note": "PRIVATE owner explanation"},
                       headers=_owner()).status_code == 200
    waiting = _rid(_ask(client, _trainer(), {"color": "Bay"}))
    view = client.get(f"{URL}/authority", headers=_maker_headers()).json()
    assert [r["id"] for r in view["requests"]] == [waiting]
    assert "PRIVATE owner explanation" not in str(view["closed_requests"])
    assert all(r["id"] != closed for r in view["closed_requests"])


def test_with_no_owner_on_file_the_profile_manager_sees_only_their_own(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, owner=None)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    view = client.get(f"{URL}/authority", headers=_maker_headers()).json()
    assert all(r["id"] != rid for r in view["requests"])


def test_an_owner_who_manages_the_profile_cannot_remind(client, isolated_app_database):
    """The owner side decides; there is nobody for them to remind, so no receipt ever says they did."""
    db = isolated_app_database
    _seed(db)
    _maker(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"owner_id": MAKER, "primary_owner_id": MAKER}})
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert _remind(client, rid).status_code == 403
    assert db.horse_identity_requests.find_one({"id": rid}).get("last_reminded_at") is None


def test_a_reminder_that_reaches_nobody_is_refused_and_undone(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _maker(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    from core import horse_identity_requests as requests
    real = requests._tell

    async def reaches_nobody(db_, **kwargs):
        if kwargs.get("event") == "horse_identity.reminded":
            return []
        return await real(db_, **kwargs)

    monkeypatch.setattr(requests, "_tell", reaches_nobody)
    refused = _remind(client, rid)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_request_nobody_to_remind"
    row = db.horse_identity_requests.find_one({"id": rid})
    assert row.get("last_reminded_at") is None and not row.get("reminders")
