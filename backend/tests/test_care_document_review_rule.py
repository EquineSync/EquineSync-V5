"""Who reviews a horse document (FF-10-R007 slice 3, founder C90), behind CARE_DOCUMENT_REVIEW_ENABLED: the barn owner and
admin while the owner's grant is in force, and a trainer on a horse enrolled with them. The upload and document routes run in
the real app; the switched queue and accept run through their router over the same real MongoDB."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
from test_care_document_review import ACCEPT, EXPIRES, ISSUED, accept_body, actor_of, on, run  # noqa: E402,F401
from test_horse_documents_a9 import _place, _signup, _upload, world  # noqa: E402,F401,F811

from core import care_document_review as review  # noqa: E402
from core import recovery_documents  # noqa: E402

QUEUE = "/api/documents/review-queue"


def person(client, world, role):
    account = _signup(client)
    _place(world["db"], account["user"]["id"], world["bid"], role)
    return ({"id": account["user"]["id"], "role": role, "barn_id": world["bid"], "full_name": role},
            {"Authorization": f"Bearer {account['token']}"})


def grant(world, granted=True):
    world["db"].horse_health_review_grants.update_one(
        {"barn_id": world["bid"], "horse_id": world["hid"]},
        {"$set": {"granted": granted, "set_by_user_id": world["owner_id"], "version": 1,
                  "set_at": datetime.now(timezone.utc).isoformat()}, "$setOnInsert": {"id": "hrg_test"}}, upsert=True)


def queued(db, who):
    async def steps(as_, _db):
        return [d["id"] for d in (await as_(who, "get", QUEUE)).json()["items"]]
    return run(db, steps)


def accepting(db, who, hid, doc, key="who-accept-1"):
    async def steps(as_, _db):
        return (await as_(who, "post", ACCEPT, json=accept_body(hid, doc, key))).status_code
    return run(db, steps)


def test_the_barn_owner_reviews_only_while_the_owner_has_granted_it(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, headers = person(client, world, "barn_owner")
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 404
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).status_code == 404
    grant(world)
    assert queued(db, who) == [doc["id"]]
    listed = client.get(f"/api/horses/{hid}/documents", headers=headers)
    assert listed.status_code == 200 and [d["id"] for d in listed.json()["items"]] == [doc["id"]]
    assert listed.json()["viewer"] == "facility"
    assert accepting(db, who, hid, doc) == 200
    assert db.horse_documents.find_one({"id": doc["id"]})["review"]["state"] == "accepted"


def test_withdrawing_takes_effect_at_once_for_the_barn_owner(client, world, on):
    """FD-27 cannot remove someone with the barn_owner role, so this is the owner's only control over them."""
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, headers = person(client, world, "barn_owner")
    grant(world)
    assert queued(db, who) == [doc["id"]]
    grant(world, granted=False)
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 404
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).status_code == 404
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=headers).status_code == 404
    assert db.horse_documents.find_one({"id": doc["id"]})["review"] == {"state": "awaiting"}


def test_a_grant_opens_the_list_and_the_document_and_nothing_else(client, world, on, monkeypatch):
    hid = world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    _, headers = person(client, world, "barn_owner")
    grant(world)
    monkeypatch.setattr("core.media_export.enabled", lambda: True)
    assert client.get(f"/api/horses/{hid}/documents", headers=world["mgr"]).json()["can_export"] is True
    listed = client.get(f"/api/horses/{hid}/documents", headers=headers).json()
    assert listed["requests"] == [] and listed["history"] == [] and "can_export" not in listed
    assert not any(listed[k] for k in ("can_upload", "can_archive", "can_request", "can_decline", "can_revoke", "can_correct"))
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=headers).status_code != 404
    base = f"/api/horses/{hid}"
    assert client.get(f"{base}/documents/export-manifest", headers=world["mgr"]).status_code == 200   # the switch is on
    for method, path, body in (("post", f"{base}/documents/{doc['id']}/decline", {"reason": "No"}),
                               ("post", f"{base}/documents/{doc['id']}/revoke", {"reason": "No"}),
                               ("post", f"{base}/document-requests", {"kind": "coggins"}),
                               ("post", f"{base}/documents/{doc['id']}/share", {}),
                               ("get", f"{base}/document-requests", None),
                               ("get", f"{base}/documents/export-manifest", None),
                               ("get", f"{base}/emergency-authorization", None),
                               ("put", f"{base}/emergency-authorization", {"authorized": True})):
        got = getattr(client, method)(path, headers=headers, **({} if body is None else {"json": body}))
        assert got.status_code in (403, 404), path


@pytest.mark.parametrize("stamp", ["ownership_transfer_last_at", "moved_at"], ids=["sale", "move"])
def test_a_grant_stops_at_a_move_and_a_sale_on_the_next_read(client, world, on, stamp):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "barn_owner")
    grant(world)
    assert queued(db, who) == [doc["id"]]
    later = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()
    db.horses.update_one({"id": hid}, {"$set": {stamp: later}})
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 404


def test_admin_stands_as_the_barn_owner(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "admin")
    assert queued(db, who) == []
    grant(world)
    assert queued(db, who) == [doc["id"]]
    assert accepting(db, who, hid, doc) == 200


def test_someone_on_the_horses_owner_record_never_reviews_it_even_with_a_grant(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "barn_owner")
    grant(world)
    assert queued(db, who) == [doc["id"]]
    db.owners.insert_one({"id": "rec-own", "barn_id": world["bid"], "user_id": who["id"]})
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": ["rec-own"]}})
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 404


def test_a_minor_owners_guardian_never_reviews_it_either(client, world, on):
    from core import care_health_review_grant as grants
    db, hid, bid = world["db"], world["hid"], world["bid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "barn_owner")
    db.users.update_one({"id": world["owner_id"]}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "s_minor"}})
    db.student_profiles.insert_one({"id": "s_minor", "barn_id": bid, "minor_status": "minor_13_to_17", "user_id": world["owner_id"]})
    db.guardian_links.insert_one({"id": "gl_minor", "barn_id": bid, "guardian_user_id": who["id"], "student_profile_id": "s_minor",
                                  "status": "active", "authority_scopes": ["CARE"]})
    grant(world)
    db.horse_health_review_grants.update_one({"horse_id": hid}, {"$set": {"set_by_user_id": who["id"]}})   # they gave it

    async def live(as_, _db):
        return await grants.in_force(_db, db.horses.find_one({"id": hid}, {"_id": 0}))
    assert run(db, live) is True                                            # only the exclusion stops them
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 403                              # they read it as its owner (C104)


def test_a_paying_link_on_the_owner_record_is_no_owner_and_may_review(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "barn_owner")
    grant(world)
    db.owners.insert_one({"id": "rec-pay", "barn_id": world["bid"], "user_id": world["owner_id"], "account_user_id": who["id"]})
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": ["rec-pay"]}})
    assert queued(db, who) == [doc["id"]]


def test_a_review_only_reader_opens_what_is_listed_and_not_the_history(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    db.horse_documents.update_one({"id": doc["id"]}, {"$set": {"status": "superseded"}})
    _, headers = person(client, world, "barn_owner")
    grant(world)
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=headers).status_code == 404
    assert client.get(f"/api/horses/{hid}/documents/{doc['id']}/download", headers=world["mgr"]).status_code != 404


def test_a_delegate_with_only_write_is_shown_no_control_a_grant_does_not_open(client, world, on, monkeypatch):
    _, headers = person(client, world, "barn_owner")
    grant(world)
    monkeypatch.setattr("core.horse_documents.has_capability", lambda user, cap: cap == "health:write")
    listed = client.get(f"/api/horses/{world['hid']}/documents", headers=headers).json()
    assert not any(listed[k] for k in ("can_request", "can_decline", "can_revoke"))


def queued_status(db, who):
    async def steps(as_, _db):
        return (await as_(who, "get", QUEUE)).status_code
    return run(db, steps)


@pytest.mark.parametrize("role", ["groom", "working_student"])
def test_no_one_else_reviews_on_the_grant_and_each_keeps_their_read(client, world, on, role):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, headers = person(client, world, role)
    grant(world)
    assert queued_status(db, who) == 403
    assert accepting(db, who, hid, doc) == 403
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).status_code == 200


def test_a_manager_needs_a_delegation_on_top_of_the_grant_and_keeps_their_read(client, world, on):
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, headers = person(client, world, "barn_manager")
    grant(world)
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 403
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).status_code == 200


def test_a_trainer_reviews_a_horse_enrolled_with_them_with_no_grant_and_keeps_their_read(client, world, on):
    from core import training_programs as tp
    db, hid = world["db"], world["hid"]
    doc = _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, headers = person(client, world, "trainer")
    db.horses.update_one({"id": hid}, {"$set": {"trainer_id": who["id"]}})   # assigned is not enrolled
    grant(world)                                                             # nor does the barn owner's grant reach them
    assert queued(db, who) == []
    assert accepting(db, who, hid, doc) == 403
    assert client.get(f"/api/horses/{hid}/documents", headers=headers).status_code == 200
    grant(world, granted=False)
    db[tp.ENROLLMENTS].insert_one({"id": "en1", "barn_id": world["bid"], "horse_id": hid, "trainer_user_id": who["id"],
                                   "state": tp.ACCEPTED, "effective_from": ISSUED, "effective_to": None})
    assert queued(db, who) == [doc["id"]]
    assert accepting(db, who, hid, doc) == 200


def test_another_trainers_enrollment_and_one_not_accepted_give_nothing(client, world, on):
    from core import training_programs as tp
    db, hid = world["db"], world["hid"]
    _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "trainer")
    db[tp.ENROLLMENTS].insert_many([
        {"id": "en1", "barn_id": world["bid"], "horse_id": hid, "trainer_user_id": "someone-else", "state": tp.ACCEPTED,
         "effective_from": ISSUED, "effective_to": None},
        {"id": "en2", "barn_id": world["bid"], "horse_id": hid, "trainer_user_id": who["id"], "state": tp.PROPOSED,
         "effective_from": ISSUED, "effective_to": None}])
    assert queued(db, who) == []


def test_a_trainer_who_owns_the_horse_never_reviews_it(client, world, on):
    from core import training_programs as tp
    db, hid = world["db"], world["hid"]
    _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "trainer")
    db.horses.update_one({"id": hid}, {"$set": {"secondary_owner_ids": [who["id"]]}})
    db[tp.ENROLLMENTS].insert_one({"id": "en1", "barn_id": world["bid"], "horse_id": hid, "trainer_user_id": who["id"],
                                   "state": tp.ACCEPTED, "effective_from": ISSUED, "effective_to": None})
    assert queued(db, who) == []


def test_the_accept_draft_follows_the_same_rule(client, world, on):
    db, hid = world["db"], world["hid"]
    who, _ = person(client, world, "barn_owner")
    context = {"adapter": "document_editor_review", "subject_id": hid, "source_version": "everyday-editor:v1"}

    async def opened(as_, _db):
        await recovery_documents.authorize(_db, who, context)

    async def refused(as_, _db):
        with pytest.raises(HTTPException) as raised:
            await recovery_documents.authorize(_db, who, context)
        return raised.value.status_code
    assert run(db, refused) == 404
    grant(world)
    run(db, opened)


def test_no_grant_reaches_a_reader_with_the_lane_off(client, world):
    _, headers = person(client, world, "barn_owner")
    grant(world)
    assert client.get(f"/api/horses/{world['hid']}/documents", headers=headers).status_code == 404


def test_the_queue_decides_on_the_whole_horse_row(client, world, on, monkeypatch):
    """A projection would drop the stamps the grant's lapse rules read, and keep an ended grant in force."""
    db, hid = world["db"], world["hid"]
    _upload(client, world["owner"], hid, issued_at=ISSUED, expires_at=EXPIRES)
    who, _ = person(client, world, "barn_owner")
    seen = []
    real = review.may_review

    async def spy(_db, user, horse):
        seen.append(dict(horse))
        return await real(_db, user, horse)
    monkeypatch.setattr(review, "may_review", spy)
    queued(db, who)
    assert seen and seen[0] == db.horses.find_one({"id": hid}, {"_id": 0})
