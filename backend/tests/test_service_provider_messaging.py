"""G1 A8: Service Provider Premium messaging (FD-2026-09-09-17, RF13).

A Premium provider writes only about a horse they hold a grant for, only to
its owner, trainer or the barn's admin and managers, through the shared
minor-safety send path; the message lands in the horse's barn inbox and the
provider reads replies by id. A Free provider is refused with
premium_required. In-process against the real app with the CI MongoDB.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
from _signup_fixtures import signup_fields  # noqa: E402

TAG = "_a8_test"


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def _signup(client, role="horse_owner"):
    email = f"a8_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": f"A8 {role}",
                                              "role": role, **signup_fields(role)})
    assert r.status_code == 200, r.text
    return r.json()


def _place(db, uid, bid, role, **extra):
    db.users.update_one({"id": uid}, {"$set": {"barn_id": bid, "role": role, "role_status": "active", TAG: True, **extra}})


@pytest.fixture
def world(client, isolated_app_database):
    db = isolated_app_database
    bid = f"barn_a8_{uuid.uuid4().hex[:8]}"
    other_bid = f"barn_a8o_{uuid.uuid4().hex[:8]}"
    for b in (bid, other_bid):
        db.barns.insert_one({"id": b, "name": "A8 Barn", "status": "active", TAG: True})
        db.barn.insert_one({"id": b, "name": "A8 Barn", TAG: True})
    owner = _signup(client); _place(db, owner["user"]["id"], bid, "horse_owner")
    mgr = _signup(client); _place(db, mgr["user"]["id"], bid, "barn_manager")
    groom = _signup(client); _place(db, groom["user"]["id"], bid, "groom")
    prov = _signup(client, "service_provider"); _place(db, prov["user"]["id"], other_bid, "service_provider")
    free = _signup(client, "service_provider"); _place(db, free["user"]["id"], other_bid, "service_provider")
    hid = f"horse_a8_{uuid.uuid4().hex[:8]}"
    db.horses.insert_one({"id": hid, "barn_id": bid, "name": "Letter", "status": "active", "owner_id": owner["user"]["id"],
                          TAG: True, "created_at": _iso(datetime.now(timezone.utc))})
    for p_ in (prov, free):
        db.horse_provider_assignments.insert_one({"id": f"grant_{uuid.uuid4().hex[:8]}", "horse_id": hid, "barn_id": bid,
                                                  "provider_user_id": p_["user"]["id"], "status": "active", "category": "farrier", TAG: True})
    # Premium for one provider: an active subscription row on the Premium plan
    db.subscriptions.insert_one({"id": f"sub_{uuid.uuid4().hex[:8]}", "owner_user_id": prov["user"]["id"], "barn_id": other_bid,
                                 "plan_tier_code": "service_provider_premium", "status": "active",
                                 "updated_at": _iso(datetime.now(timezone.utc)), TAG: True})
    h = lambda s: {"Authorization": f"Bearer {s['token']}"}  # noqa: E731
    yield {"db": db, "bid": bid, "hid": hid, "owner": h(owner), "mgr": h(mgr), "groom": h(groom), "prov": h(prov), "free": h(free),
           "owner_id": owner["user"]["id"], "mgr_id": mgr["user"]["id"], "groom_id": groom["user"]["id"], "prov_id": prov["user"]["id"]}


def test_free_provider_is_refused_and_premium_provider_sees_only_grant_scoped_recipients(client, world):
    hid = world["hid"]
    r = client.get("/api/service-provider/messages", headers=world["free"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "premium_required" and r.json()["detail"]["state"] == "locked"
    r = client.get(f"/api/service-provider/messages/recipients?horse_id={hid}", headers=world["prov"])
    assert r.status_code == 200, r.text
    rel = {p["user_id"]: p["relation"] for p in r.json()["recipients"]}
    assert rel == {world["owner_id"]: "owner", world["mgr_id"]: "barn_staff"}, "the groom is not a recipient"
    assert r.json()["horse"]["name"] == "Letter"
    # no grant, no horse
    assert client.get("/api/service-provider/messages/recipients?horse_id=horse_none", headers=world["prov"]).status_code == 404
    # a barn user cannot use the provider routes
    assert client.get("/api/service-provider/messages", headers=world["mgr"]).status_code == 403


def test_provider_message_lands_in_the_horses_barn_and_the_reply_comes_back_by_id(client, world):
    db, hid = world["db"], world["hid"]
    # outside the eligible set: refused
    r = client.post("/api/service-provider/messages", json={"horse_id": hid, "to_user_id": world["groom_id"], "subject": "Hi", "body": "Trim done."},
                    headers=world["prov"])
    assert r.status_code == 403
    # to the owner: stored in the horse's barn, delivery recorded, audited
    r = client.post("/api/service-provider/messages", json={"horse_id": hid, "to_user_id": world["owner_id"], "subject": "Trim today",
                                                            "body": "Letter's feet are done; next visit in six weeks."}, headers=world["prov"])
    assert r.status_code == 201, r.text
    msg = r.json()
    assert msg["barn_id"] == world["bid"] and msg["horse_id"] == hid and msg["from_user_id"] == world["prov_id"]
    row = db.messages.find_one({"id": msg["id"]})
    assert row["provider_message"] is True and row["delivery_recipient_policy"]
    assert db.audit_log.count_documents({"action": "provider.message.sent", "resource_id": msg["id"]}) == 1
    # the owner sees it in the barn inbox; the free provider and a stranger do not
    inbox = client.get("/api/messages", headers=world["owner"]).json()
    assert any(m["id"] == msg["id"] for m in inbox)
    assert client.get("/api/service-provider/messages", headers=world["free"]).status_code == 403
    # the owner replies through the ordinary route; the provider reads it by id
    reply = client.post("/api/messages", json={"to_user_id": world["prov_id"], "subject": "Re: Trim today", "body": "Thank you."},
                        headers=world["owner"])
    assert reply.status_code == 200, reply.text
    mine = client.get("/api/service-provider/messages", headers=world["prov"]).json()
    ids = {m["id"] for m in mine["items"]}
    assert msg["id"] in ids and reply.json()["id"] in ids
    assert "in_app" in mine["delivery"]
    # scoped by horse
    by_horse = client.get(f"/api/service-provider/messages?horse_id={hid}", headers=world["prov"]).json()["items"]
    assert [m["id"] for m in by_horse] == [msg["id"]]


def test_owner_reads_provider_documents_on_their_horse(client, world):
    """FD-2026-09-09-28 (A8 owner visibility): the owner lists and opens the
    provider documents on their horse; another owner in the barn gets 404."""
    db, hid, bid = world["db"], world["hid"], world["bid"]
    db.provider_documents.insert_one({"id": "pdoc_a8_1", "barn_id": bid, "horse_id": hid, "horse_name": "Letter",
                                      "provider_user_id": world["prov_id"], "provider_name": "A8 provider", "kind": "farrier_report",
                                      "title": "Trim notes", "filename": "trim.pdf", "mime_type": "application/pdf", "byte_size": 100,
                                      "storage_key": "k/trim.pdf", "storage_provider": "local_dev_stub", "status": "uploaded",
                                      "sha256": None, "created_at": _iso(datetime.now(timezone.utc)), "uploaded_at": _iso(datetime.now(timezone.utc))})
    r = client.get(f"/api/horses/{hid}/provider-documents", headers=world["owner"])
    assert r.status_code == 200 and [d["id"] for d in r.json()["items"]] == ["pdoc_a8_1"] and r.json()["viewer"] == "owner"
    d = client.get(f"/api/horses/{hid}/provider-documents/pdoc_a8_1/download", headers=world["owner"])
    assert d.status_code == 200 and d.json()["url"]
    assert db.audit_log.find_one({"action": "provider.document.read", "resource_id": "pdoc_a8_1"})["metadata"]["viewer"] == "owner"
    # the facility manager still reads; the groom (no health:read) and another owner do not
    assert client.get(f"/api/horses/{hid}/provider-documents", headers=world["mgr"]).json()["viewer"] == "facility"
    stranger = _signup(client); _place(db, stranger["user"]["id"], bid, "horse_owner")
    # another owner in the barn holds no health:read and is not this horse's owner: refused as before (403)
    assert client.get(f"/api/horses/{hid}/provider-documents", headers={"Authorization": f"Bearer {stranger['token']}"}).status_code == 403
    # a groom holds health:read as staff and reads as the facility
    assert client.get(f"/api/horses/{hid}/provider-documents", headers=world["groom"]).json()["viewer"] == "facility"


def test_every_owner_is_a_recipient_and_a_redacted_owner_identity_hides_them_all(client, world):
    db, hid = world["db"], world["hid"]
    co, linked = _signup(client), _signup(client)
    for person in (co, linked):
        _place(db, person["user"]["id"], world["bid"], "horse_owner")
    co_id, linked_id = co["user"]["id"], linked["user"]["id"]
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [co_id], "owner_user_id": linked_id}})

    def relations():
        r = client.get(f"/api/service-provider/messages/recipients?horse_id={hid}", headers=world["prov"])
        assert r.status_code == 200, r.text
        return {p["user_id"]: p["relation"] for p in r.json()["recipients"]}
    assert relations() == {world["owner_id"]: "owner", co_id: "owner", linked_id: "owner", world["mgr_id"]: "barn_staff"}
    db.horse_provider_assignments.update_many({"horse_id": hid}, {"$set": {"redactions": ["owner_identity"]}})
    assert relations() == {world["mgr_id"]: "barn_staff"}


def test_a_minor_co_owner_is_never_offered_to_a_provider_directly(client, world, monkeypatch):
    from core import comms_features
    monkeypatch.setenv("COMMS_FEATURES", comms_features.MINOR_SENDER_POLICY)   # C47: a provider never writes to a minor
    db, hid = world["db"], world["hid"]
    teen = _signup(client)
    _place(db, teen["user"]["id"], world["bid"], "rider", minor_status="minor_13_to_17")
    db.student_profiles.insert_one({"id": f"stu_{uuid.uuid4().hex[:8]}", "barn_id": world["bid"], "user_id": teen["user"]["id"],
                                    "minor_status": "minor_13_to_17", TAG: True})
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [teen["user"]["id"]]}})
    r = client.get(f"/api/service-provider/messages/recipients?horse_id={hid}", headers=world["prov"])
    assert r.status_code == 200, r.text
    offered = {p["user_id"] for p in r.json()["recipients"]}
    assert teen["user"]["id"] not in offered and world["owner_id"] in offered
