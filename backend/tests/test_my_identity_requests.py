"""Founder 14b (9 Nov 2026): the person who asks for a horse identity change keeps a durable receipt, in My Requests
(GET /me/identity-requests) and under the horse's identity Change requests while they can still read it. The notice of
the outcome opens the receipt. Once they can no longer read the horse they keep a limited receipt of their own request.
Behind HLC_FEATURES=identity_authority. Real app and Mongo.
"""
from __future__ import annotations

from core import hlc_features
from test_ff06_r002_identity_requests import (ADMIN, BARN, OWNER, TRAINER, URL, _admin, _ask, _headers, _owner, _rid,
                                              _seed, _trainer, switched_on)  # noqa: F401 (switched_on is a fixture)

ME = "/api/me/identity-requests"


def _mine(client, headers):
    response = client.get(ME, headers=headers)
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()["items"]}


def test_with_the_switch_off_there_is_no_my_requests(client, isolated_app_database, monkeypatch):
    _seed(isolated_app_database)
    monkeypatch.setenv(hlc_features.ENV_VAR, "")
    assert client.get(ME, headers=_trainer()).status_code == 404


def test_the_requester_keeps_a_whole_receipt_and_the_notice_opens_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}, reason="The registry paper says Arabian"))
    pending = _mine(client, _trainer())[rid]
    assert pending["status"] == "pending" and pending["access"] == "current" and pending["horse_name"] == "Comet"
    declined = client.post(f"{URL}/requests/{rid}/decline", json={"note": "The vet's record says Morgan"}, headers=_owner())
    assert declined.status_code == 200, declined.text
    row = _mine(client, _trainer())[rid]
    assert row["status"] == "declined" and row["decided_at"] and row["decision_note"] == "The vet's record says Morgan"
    assert row["previous"] == {"breed": "Morgan"} and row["updates"] == {"breed": "Arabian"}
    assert row["reason"] == "The registry paper says Arabian"
    told = db.notifications.find_one({"user_id": TRAINER, "event_type": "horse_identity.declined"})
    assert told and told["link"] == f"/my-requests?request={rid}"


def test_someone_who_can_no_longer_read_the_horse_keeps_only_their_own_request(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "Owner's private reason"}, headers=_owner()).status_code == 200
    db.users.update_one({"id": TRAINER}, {"$set": {"role": "groom"}})   # no longer asks about identity here
    row = _mine(client, _headers(TRAINER, "groom"))[rid]
    assert row["access"] == "ended" and row["status"] == "declined" and row["updates"] == {"breed": "Arabian"}
    assert row["horse_name"] == "Comet"   # the name as it was when they asked
    assert "previous" not in row and "decision_note" not in row and "horse_id" not in row


def test_nobody_reads_anyone_elses_requests(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    rid = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    assert rid not in _mine(client, _admin())
    assert _mine(client, _owner()) == {}


def test_the_horses_change_requests_keep_the_decided_ones_for_the_same_readers(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    mine = _rid(_ask(client, _trainer(), {"breed": "Arabian"}))
    theirs = _rid(_ask(client, _admin(), {"age": 10}))
    for rid in (mine, theirs):
        assert client.post(f"{URL}/requests/{rid}/decline", json={"note": "No"}, headers=_owner()).status_code == 200
    owner_view = client.get(f"{URL}/authority", headers=_owner()).json()
    assert {r["id"] for r in owner_view["closed_requests"]} == {mine, theirs}
    trainer_view = client.get(f"{URL}/authority", headers=_trainer()).json()
    assert [r["id"] for r in trainer_view["closed_requests"]] == [mine]   # a trainer sees what they asked
    assert trainer_view["requests"] == []   # nothing pending
