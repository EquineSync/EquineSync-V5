"""C103 and C104: a minor is never an owner independently. They read as an owner does, and an owner's writes are their guardian's acts."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_c103"


def _headers(uid, role="horse_owner"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


def _person(uid, role="horse_owner", **over):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN, "email_verified": True,
            "account_status": "active", "role_status": "active", **over}


def _seed(db, client):
    db.barns.insert_many([{"id": BARN, "name": "C103", "status": "active", "timezone": "America/Denver"},
                          {"id": "barn_c103_b", "name": "Other", "status": "active", "timezone": "America/Denver"}])
    db.users.insert_many([_person("minor", minor_status="minor_13_to_17"), _person("little", minor_status="under_13"),
                          _person("adult", minor_status="adult"), _person("buyer", minor_status="adult"),
                          _person("minor_rider", "rider", minor_status="minor_13_to_17"), _person("no_age", "rider"),
                          _person("said_unknown", "horse_owner", minor_status="unknown"),
                          _person("manager", "barn_manager", minor_status="adult"), _person("guardian", "parent", minor_status="adult"),
                          _person("stranger", "parent", minor_status="adult")])
    db.student_profiles.insert_one({"id": "stu_minor", "barn_id": BARN, "full_name": "Minor", "birthdate": "2011-05-01", "minor_status": "minor_13_17",
                                    "user_id": "minor", "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_minor/guardian-links", headers=_headers("manager", "barn_manager"),
                         json={"guardian_user_id": "guardian", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.horses.insert_many([{"id": "h_minor", "barn_id": BARN, "name": "Minor's", "status": "active", "owner_id": "minor"},
                           {"id": "h_rider", "barn_id": BARN, "name": "Rider's", "status": "active", "owner_id": "minor_rider"},
                           {"id": "h_adult", "barn_id": BARN, "name": "Adult's", "status": "active", "owner_id": "adult"},
                           {"id": "h_no_age", "barn_id": BARN, "name": "No age", "status": "active", "owner_id": "no_age"},
                           {"id": "h_unknown", "barn_id": BARN, "name": "Unknown", "status": "active", "owner_id": "said_unknown"},
                           {"id": "h_both", "barn_id": BARN, "name": "Both", "status": "active", "owner_id": "adult", "secondary_owner_ids": ["minor"]}])


def _transfer(client, uid, horse, to="buyer"):
    return client.post("/api/horse-transfers", headers=_headers(uid), json={"horse_id": horse, "new_owner_user_id": to})


def test_a_minor_owner_cant_start_a_transfer_and_an_adult_co_owner_can(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    refused = _transfer(client, "minor", "h_minor")
    assert refused.status_code == 403 and "guardian" in refused.json()["detail"]
    assert _transfer(client, "minor", "h_both").status_code == 403   # a co-owner too
    assert _transfer(client, "adult", "h_both").status_code != 403


def test_a_guardian_starts_a_transfer_and_the_minor_stays_the_owner_on_record(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    response = _transfer(client, "guardian", "h_minor")
    assert response.status_code in (200, 201), response.text
    row = db.horse_transfer_requests.find_one({"horse_id": "h_minor"})
    assert (row["from_owner_user_id"], row["created_by_user_id"]) == ("minor", "guardian")
    assert _transfer(client, "stranger", "h_adult").status_code == 403


def test_a_minor_with_no_guardian_cant_be_named_as_the_new_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    response = _transfer(client, "adult", "h_adult", to="little")
    assert response.status_code == 409 and "guardian" in response.json()["detail"]


def _holds(monkeypatch):
    from core import transfer_grant_review as review
    real, seen = review.hold_prior_owner_grants, []

    async def spy(db, **kwargs):
        seen.append(kwargs["new_owner_id"])
        return await real(db, **kwargs)

    monkeypatch.setattr(review, "hold_prior_owner_grants", spy)
    return seen


def test_a_horse_reaches_a_minor_only_when_their_guardian_accepts(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    holds = _holds(monkeypatch)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    accept = {"request_id": "c103-accept-0001", "review_version": "x"}
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("minor"), json=accept).status_code == 403
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "adult"
    pending = client.get("/api/horse-transfers/pending", headers=_headers("guardian", "parent")).json()
    listed = pending if isinstance(pending, list) else pending.get("items") or pending.get("transfers")
    assert [t["accepts_as_guardian"] for t in listed] == [True]
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json=accept)
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "minor"   # the minor owns it; the guardian only acted
    assert holds == ["minor"]


def test_in_stages_too_the_guardian_accepts_and_the_minor_becomes_the_owner(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _seed(db, client)
    holds = _holds(monkeypatch)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    preview = client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("guardian", "parent"))
    assert preview.status_code == 200, preview.text
    accept = {"request_id": "c103-accept-0003", "review_version": preview.json()["review_version"]}
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("minor"), json=accept).status_code == 403
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json=accept)
    assert done.status_code == 200, done.text
    horse = db.horses.find_one({"id": "h_adult"})
    assert (horse["owner_id"], horse["owner_user_ids"]) == ("minor", ["minor"])   # never the guardian who acted
    stage = db.horse_transfer_requests.find_one({"id": row["id"]})["continuity"]["stages"]
    assert (stage["acceptance"]["by_user_id"], stage["responsibility_access"]["new_owner_id"]) == ("guardian", "minor")
    assert holds == ["minor"]


def test_a_guardian_whose_link_ended_acts_on_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    refused = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json={"request_id": "c103-accept-0002", "review_version": "x"})
    assert refused.status_code == 404 and db.horses.find_one({"id": "h_adult"})["owner_id"] == "adult"
    assert client.patch("/api/horses/h_minor", headers=_headers("guardian", "parent"), json={"allergies": "x"}).status_code in (403, 404)


def test_a_minor_cant_cancel_a_transfer_they_started(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horse_transfer_requests.insert_one({"id": "t", "horse_id": "h_minor", "source_barn_id": BARN, "status": "pending_acceptance", "to_owner_user_id": "buyer",
                                           "from_owner_user_id": "minor", "created_by_user_id": "minor", "categories": []})
    assert client.post("/api/horse-transfers/t/cancel", headers=_headers("minor"), json={}).status_code == 403
    assert db.horse_transfer_requests.find_one({"id": "t"})["status"] == "pending_acceptance"


def test_a_minor_cant_move_a_horse_or_approve_a_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    started = client.post("/api/horse-moves/facility", headers=_headers("minor"), json={"horse_id": "h_minor", "destination_barn_id": "barn_c103_b"})
    assert started.status_code in (403, 404) and db.horse_move_requests.count_documents({}) == 0
    db.horse_move_requests.insert_one({"id": "m", "horse_id": "h_minor", "kind": "facility", "status": "awaiting_owner", "owner_user_ids": ["minor"],
                                       "source_barn_id": BARN, "initiated_by_user_id": "manager"})
    assert client.post("/api/horse-moves/m/approve", headers=_headers("minor"), json={}).status_code == 403
    assert client.post("/api/horse-moves/m/cancel", headers=_headers("minor"), json={}).status_code == 403
    assert db.horse_move_requests.find_one({"id": "m"})["status"] == "awaiting_owner"


def test_a_minor_reads_what_is_shared_and_cant_change_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert client.get("/api/horses/h_minor/member-sharing", headers=_headers("minor")).status_code == 200
    assert client.put("/api/horses/h_minor/member-sharing", headers=_headers("minor"), json={"health": True}).status_code == 403
    assert "member_sharing" not in db.horses.find_one({"id": "h_minor"})


def test_a_minor_cant_edit_their_horse_and_an_adult_owner_can(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert client.patch("/api/horses/h_minor", headers=_headers("minor"), json={"allergies": "Penicillin"}).status_code == 403
    assert "allergies" not in db.horses.find_one({"id": "h_minor"})
    assert client.patch("/api/horses/h_adult", headers=_headers("adult"), json={"allergies": "Penicillin"}).status_code == 200


def _ask(client, uid, role, horse):
    return client.post(f"/api/horse-ledger/{horse}/owner-service-requests", headers=_headers(uid, role),
                       json={"request_type": "question", "message": "Hello", "preferred_contact": "app", "request_id": f"c103-{uid}-0001"})


@pytest.mark.parametrize("uid,role,horse", [("minor", "horse_owner", "h_minor"), ("minor_rider", "rider", "h_rider")])
def test_a_minor_owner_reads_their_ledger_and_files_no_owner_request(client, isolated_app_database, uid, role, horse):
    db = isolated_app_database
    _seed(db, client)
    assert client.get(f"/api/horse-ledger/{horse}/owner-summary", headers=_headers(uid, role)).json()["owner_writes_closed"] is True
    assert _ask(client, uid, role, horse).status_code == 403
    assert db.service_requests.count_documents({}) == 0


def test_a_minor_leasing_a_horse_keeps_their_requests(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horses.update_one({"id": "h_minor"}, {"$set": {"lessee_user_ids": ["minor"]}})
    db.horse_access_grants.insert_one({"id": "g", "horse_id": "h_minor", "barn_id": BARN, "grant_type": "lessee", "status": "active", "grantee_user_id": "minor"})
    assert client.get("/api/horse-ledger/h_minor/owner-summary", headers=_headers("minor")).json()["owner_writes_closed"] is False
    assert _ask(client, "minor", "horse_owner", "h_minor").status_code == 200


def test_an_adult_owner_and_a_rider_with_no_age_keep_their_writes(client, isolated_app_database):
    """Founder C26: no age at all is an adult's legacy access; closing these would lock real adult owners out."""
    db = isolated_app_database
    _seed(db, client)
    assert _ask(client, "adult", "horse_owner", "h_adult").status_code == 200
    assert _ask(client, "no_age", "rider", "h_no_age").status_code == 200
    assert client.put("/api/horses/h_no_age/member-sharing", headers=_headers("no_age", "rider"), json={"health": True}).status_code == 200


def test_a_guardian_moves_the_horse_and_answers_a_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horse_move_requests.insert_one({"id": "m", "horse_id": "h_minor", "kind": "facility", "status": "awaiting_owner", "owner_user_ids": ["minor"], "owner_guardian_user_ids": ["guardian"],
                                       "source_barn_id": BARN, "destination_barn_id": "barn_c103_b", "initiated_by_user_id": "manager", "history": []})
    seen = client.get("/api/horse-moves", headers=_headers("guardian", "parent")).json()
    assert [(m["id"], m["can_answer"]) for m in seen] == [("m", True)]
    assert client.post("/api/horse-moves/m/approve", headers=_headers("guardian", "parent"), json={}).status_code == 200
    assert db.horse_move_requests.find_one({"id": "m"})["status"] == "awaiting_destination"
    db.horse_move_requests.delete_one({"id": "m"})
    started = client.post("/api/horse-moves/facility", headers=_headers("guardian", "parent"), json={"horse_id": "h_minor", "destination_barn_id": "barn_c103_b"})
    assert started.status_code == 201, started.text
    assert started.json()["status"] == "awaiting_destination" and db.horse_move_requests.find_one({"horse_id": "h_minor"})["owner_guardian_user_ids"] == ["guardian"]


def test_a_guardian_decides_what_is_shared_and_edits_the_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    listed = client.get("/api/horses/member-sharing", headers=_headers("guardian", "parent")).json()
    assert sorted(h["horse_id"] for h in listed) == ["h_both", "h_minor"]   # a horse the minor co-owns too
    assert client.put("/api/horses/h_minor/member-sharing", headers=_headers("guardian", "parent"), json={"health": True}).status_code == 200
    assert client.patch("/api/horses/h_minor", headers=_headers("guardian", "parent"), json={"allergies": "Penicillin"}).status_code == 200
    assert client.get("/api/horses/member-sharing", headers=_headers("stranger", "parent")).json() == []


def test_a_link_to_someone_of_unknown_age_gives_no_owner_writes(client, isolated_app_database):
    """They may be an adult, and they answer for their own horse; only a known minor's guardian acts for them."""
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_no_age", "barn_id": BARN, "full_name": "No age", "minor_status": "unknown", "user_id": "no_age",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.guardian_links.insert_one({**db.guardian_links.find_one({"student_profile_id": "stu_minor"}, {"_id": 0}), "id": "link_no_age", "student_profile_id": "stu_no_age"})
    assert client.patch("/api/horses/h_no_age", headers=_headers("guardian", "parent"), json={"allergies": "x"}).status_code in (403, 404)
    assert client.patch("/api/horses/h_no_age", headers=_headers("no_age", "rider"), json={"allergies": "y"}).status_code == 200


def test_a_minor_co_owners_guardian_acts_on_a_horse_an_adult_co_owns(client, isolated_app_database):
    """Founder C91 and C98: co-owners stand alike and any one decides; C104: for a minor, their guardian."""
    db = isolated_app_database
    _seed(db, client)
    assert client.patch("/api/horses/h_both", headers=_headers("guardian", "parent"), json={"allergies": "Penicillin"}).status_code == 200
    assert client.patch("/api/horses/h_adult", headers=_headers("guardian", "parent"), json={"allergies": "x"}).status_code in (403, 404)


def _open_move(db, **over):
    db.horse_move_requests.insert_one({"id": "m", "horse_id": "h_minor", "kind": "facility", "status": "awaiting_owner", "owner_user_ids": ["minor"], "owner_guardian_user_ids": ["guardian"],
                                       "source_barn_id": BARN, "destination_barn_id": "barn_c103_b", "initiated_by_user_id": "manager", "history": [], **over})


def test_a_minor_cant_decline_a_move_either(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _open_move(db)
    assert client.post("/api/horse-moves/m/decline", headers=_headers("minor"), json={}).status_code == 403
    assert db.horse_move_requests.find_one({"id": "m"})["status"] == "awaiting_owner"
    assert client.post("/api/horse-moves/m/decline", headers=_headers("guardian", "parent"), json={}).status_code == 200


def test_a_guardian_whose_link_ended_sees_and_does_nothing_on_a_move(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _open_move(db)
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    headers = _headers("guardian", "parent")
    assert client.get("/api/horse-moves", headers=headers).json() == []
    for action in ("approve", "decline", "cancel"):
        assert client.post(f"/api/horse-moves/m/{action}", headers=headers, json={}).status_code == 404
    assert db.horse_move_requests.find_one({"id": "m"})["status"] == "awaiting_owner"


def test_a_guardian_whose_link_ended_sees_and_does_nothing_on_a_transfer(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "guardian", "h_minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_minor"})
    headers = _headers("guardian", "parent")
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=headers).status_code == 200
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=headers).status_code == 404
    assert client.get("/api/horse-transfers/pending", headers=headers).json()["items"] == []
    assert client.get(f"/api/horse-transfers/{row['id']}/export-preview", headers=headers).status_code == 404
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=headers, json={}).status_code == 404


def test_a_minor_co_owners_guardian_can_cancel_a_transfer_of_that_horse(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_both"})
    assert row["from_owner_guardian_user_ids"] == ["guardian"]
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers("guardian", "parent"), json={}).status_code == 200


def test_a_link_to_someone_of_unknown_age_shows_no_horse_in_the_sharing_list(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_no_age", "barn_id": BARN, "full_name": "No age", "minor_status": "unknown", "user_id": "no_age",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.guardian_links.insert_one({**db.guardian_links.find_one({"student_profile_id": "stu_minor"}, {"_id": 0}), "id": "link_no_age", "student_profile_id": "stu_no_age"})
    listed = client.get("/api/horses/member-sharing", headers=_headers("guardian", "parent")).json()
    assert "h_no_age" not in [h["horse_id"] for h in listed]


def test_an_explicit_unknown_age_is_refused_as_on_documents(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert client.patch("/api/horses/h_unknown", headers=_headers("said_unknown"), json={"allergies": "x"}).status_code == 403
    assert _transfer(client, "said_unknown", "h_unknown").status_code == 403
    assert _ask(client, "said_unknown", "horse_owner", "h_unknown").status_code == 403


def test_each_person_is_told_what_they_do_with_a_transfer_to_a_minor(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    told = {n["user_id"]: n for n in db.notifications.find({"event_type": "horse_transfer.created"})}
    assert told["minor"]["summary"] == "The current owner started the transfer. Your guardian reviews it and accepts it for you."   # no Accept button
    assert told["guardian"]["summary"] == "Review it and accept it for them in Transfers."
    assert told["guardian"]["title"] == "A transfer to a young rider you look after" and "no_link" not in told["guardian"]
    pending = client.get("/api/horse-transfers/pending", headers=_headers("guardian", "parent")).json()["items"]
    assert [t["horse_name"] for t in pending] == ["Adult's"]


def test_an_adult_new_owner_reads_the_plain_notice(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    told = {n["user_id"]: n for n in db.notifications.find({"event_type": "horse_transfer.created"})}
    assert told["buyer"]["summary"] == "The current owner started the transfer. Review it and accept it in Transfers."


def _far_barn(db, client):
    """A horse at another barn, moving to the minor's: this needs the far barn's approval."""
    db.barns.insert_one({"id": "barn_far", "name": "Far", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{**_person("far_owner", minor_status="adult"), "barn_id": "barn_far"}, {**_person("far_manager", "barn_manager", minor_status="adult"), "barn_id": "barn_far"}])
    db.horses.insert_one({"id": "h_far", "barn_id": "barn_far", "name": "Far", "status": "active", "owner_id": "far_owner"})
    made = client.post("/api/horse-transfers", headers={"Authorization": f"Bearer {create_token('far_owner', 'horse_owner', 'barn_far')}"},
                       json={"horse_id": "h_far", "new_owner_user_id": "minor"})
    assert made.status_code in (200, 201), made.text
    return db.horse_transfer_requests.find_one({"horse_id": "h_far"})


def _approve(client, row):
    done = client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers={"Authorization": f"Bearer {create_token('far_manager', 'barn_manager', 'barn_far')}"}, json={})
    assert done.status_code == 200, done.text


def _told(db, stage):
    return {n["user_id"]: n for n in db.notifications.find({"event_type": f"horse_transfer.{stage}"})}


def test_someone_of_unknown_age_is_told_and_accepts_for_themselves(client, isolated_app_database):
    """They may be an adult and they can act, so they're told; a link to them gives their guardian nothing to do."""
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("kid_unknown"))
    db.student_profiles.insert_one({"id": "stu_unknown", "barn_id": BARN, "full_name": "Kid", "minor_status": "unknown", "user_id": "kid_unknown",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.guardian_links.insert_one({**db.guardian_links.find_one({"student_profile_id": "stu_minor"}, {"_id": 0}), "id": "link_unknown", "student_profile_id": "stu_unknown"})
    assert _transfer(client, "adult", "h_adult", to="kid_unknown").status_code in (200, 201)
    told = _told(db, "created")
    assert told["kid_unknown"]["summary"] == "The current owner started the transfer. Review it and accept it in Transfers."
    assert "Open the app with them" in told["guardian"]["summary"]   # told, as the minor rules say, and not told to accept
    assert told["guardian"]["title"] == "An update for a young rider you look after" and told["guardian"]["no_link"] is True
    assert client.get("/api/horse-transfers/pending", headers=_headers("guardian", "parent")).json()["items"] == []
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("kid_unknown"), json={"request_id": "c103-accept-0009", "review_version": "x"})
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "kid_unknown"


def test_a_transfer_needing_approval_tells_each_person_at_each_stage(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    row = _far_barn(db, client)
    told = _told(db, "created")
    assert told["minor"]["title"].endswith("Ownership of Far is being transferred to you")   # another barn's notice opens with its name
    assert told["minor"]["summary"].endswith("The current owner started the transfer. The barn approves it first, then your guardian can accept.")
    assert told["guardian"]["summary"].endswith("The barn approves it first, then you accept it for them in Transfers.")
    _approve(client, row)
    told = _told(db, "barn_approved_to")
    assert told["minor"]["title"].endswith("The transfer of Far is ready for your guardian to accept")
    assert told["minor"]["summary"].endswith("The barn approved it. Your guardian reviews it and accepts it for you.")
    assert told["guardian"]["summary"].endswith("Review it and accept it for them in Transfers.")


def test_a_minor_who_comes_of_age_before_approval_is_told_to_accept(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    row = _far_barn(db, client)
    db.users.update_one({"id": "minor"}, {"$set": {"minor_status": "adult", "birthdate": "1990-01-01"}})
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"minor_status": "adult", "birthdate": "1990-01-01"}})
    _approve(client, row)
    assert _told(db, "barn_approved_to")["minor"]["title"].endswith("The transfer of Far is ready for you to accept")


def test_the_receiving_barn_doesnt_read_the_horses_name_before_acceptance(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _far_barn(db, client)
    receiving = client.get("/api/horse-transfers/pending", headers=_headers("manager", "barn_manager")).json()["items"]
    assert [t["horse_name"] for t in receiving] == [None]
    sending = client.get("/api/horse-transfers/pending", headers={"Authorization": f"Bearer {create_token('far_manager', 'barn_manager', 'barn_far')}"}).json()["items"]
    assert [t["horse_name"] for t in sending] == ["Far"]
    assert [t["horse_name"] for t in client.get("/api/horse-transfers/pending", headers=_headers("guardian", "parent")).json()["items"]] == ["Far"]


def test_a_held_transfer_tells_both_barns_what_is_left(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _seed(db, client)
    row = _far_barn(db, client)
    _approve(client, row)
    review = client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("guardian", "parent")).json()["review_version"]
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json={"request_id": "c103-accept-0010", "review_version": review})
    assert done.status_code == 200, done.text
    told = _told(db, "accepted_barn")
    assert set(told) >= {"manager", "far_manager"}
    assert told["manager"]["summary"].endswith("still to do in Transfers.") and "move" in told["manager"]["summary"]
    from core.notification_links import link_for
    assert link_for(told["manager"], {"id": "manager", "role": "barn_manager"}) == ("/horse-transfers", "Open transfers")


def _link(db, profile="stu_minor", guardian="guardian", link_id="link_more"):
    db.guardian_links.insert_one({**db.guardian_links.find_one({"guardian_user_id": "guardian"}, {"_id": 0}), "id": link_id, "student_profile_id": profile, "guardian_user_id": guardian})


def test_a_guardian_linked_after_the_transfer_began_can_accept(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("later"))   # no age on file, so they can accept for themselves when it begins
    assert _transfer(client, "adult", "h_adult", to="later").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.users.update_one({"id": "later"}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": "stu_later"}})
    db.student_profiles.insert_one({"id": "stu_later", "barn_id": BARN, "full_name": "Later", "birthdate": "2011-05-01", "minor_status": "minor_13_17", "user_id": "later",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_later")
    headers = _headers("guardian", "parent")
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=headers).status_code == 200
    assert [t["accepts_as_guardian"] for t in client.get("/api/horse-transfers/pending", headers=headers).json()["items"]] == [True]
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=headers, json={"request_id": "c103-accept-0011", "review_version": "x"})
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "later"


def test_a_replacement_guardian_accepts_and_the_one_whose_link_ended_doesnt(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("second", "parent", minor_status="adult"))
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    _link(db, guardian="second")
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    first = {"request_id": "c103-accept-0012", "review_version": "x"}
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("guardian", "parent")).status_code == 404
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json=first).status_code == 404
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("second", "parent"), json=first).status_code == 200
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "minor"


def test_a_guardian_can_accept_once_the_barn_records_the_owners_age(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("recorded"))
    db.student_profiles.insert_one({"id": "stu_recorded", "barn_id": BARN, "full_name": "Recorded", "minor_status": "unknown", "user_id": "recorded",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_recorded")
    assert _transfer(client, "adult", "h_adult", to="recorded").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    headers = _headers("guardian", "parent")
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=headers).status_code == 404   # not a known minor yet
    db.student_profiles.update_one({"id": "stu_recorded"}, {"$set": {"minor_status": "minor_13_17", "birthdate": "2011-05-01"}})
    done = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=headers, json={"request_id": "c103-accept-0013", "review_version": "x"})
    assert done.status_code == 200, done.text
    assert db.horses.find_one({"id": "h_adult"})["owner_id"] == "recorded"


def test_a_transfer_nobody_can_accept_isnt_begun(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_unknown", "barn_id": BARN, "full_name": "Stated", "minor_status": "unknown", "user_id": "said_unknown",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_unknown")
    refused = _transfer(client, "adult", "h_adult", to="said_unknown")   # refused for themselves, and their guardian can't act for an unknown age
    assert refused.status_code == 409 and "verified guardian linked, or their age confirmed" in refused.json()["detail"]
    assert db.horse_transfer_requests.count_documents({}) == 0


def test_a_new_owner_of_unknown_age_hears_when_its_cancelled(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("kid_unknown"))
    db.student_profiles.insert_one({"id": "stu_unknown", "barn_id": BARN, "full_name": "Kid", "minor_status": "unknown", "user_id": "kid_unknown",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_unknown")
    assert _transfer(client, "adult", "h_adult", to="kid_unknown").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers("adult"), json={}).status_code == 200
    assert "kid_unknown" in _told(db, "canceled")


def test_nobody_is_told_about_their_own_act(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="adult").status_code in (200, 201)
    assert "adult" not in _told(db, "created")


def test_the_new_owner_reads_the_name_and_the_receiving_barn_does_after_acceptance(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _seed(db, client)
    row = _far_barn(db, client)
    assert [t["horse_name"] for t in client.get("/api/horse-transfers/pending", headers=_headers("minor")).json()["items"]] == ["Far"]
    _approve(client, row)
    review = client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("guardian", "parent")).json()["review_version"]
    client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json={"request_id": "c103-accept-0014", "review_version": review})
    assert [t["horse_name"] for t in client.get("/api/horse-transfers/pending", headers=_headers("manager", "barn_manager")).json()["items"]] == ["Far"]   # they do the handover


def test_a_guardian_who_started_a_transfer_before_the_flag_stops_when_their_link_ends(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.horse_transfer_requests.insert_one({"id": "t_old", "horse_id": "h_minor", "source_barn_id": BARN, "status": "pending_acceptance", "to_owner_user_id": "buyer",
                                           "from_owner_user_id": "minor", "created_by_user_id": "guardian", "from_owner_guardian_user_ids": ["guardian"], "categories": []})
    headers = _headers("guardian", "parent")
    assert client.get("/api/horse-transfers/t_old", headers=headers).status_code == 200
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/horse-transfers/t_old", headers=headers).status_code == 404
    assert client.get("/api/horse-transfers/pending", headers=headers).json()["items"] == []
    assert client.post("/api/horse-transfers/t_old/cancel", headers=headers, json={}).status_code == 404


def _editor(client, horse, uid, role, request_id, to, **fields):
    from core.recovery_care_editors import SOURCE_VERSION
    headers = _headers(uid, role)
    read = client.get("/api/horse-transfers/editor-sources/care_editor_transfer", headers=headers, params={"subject_id": horse})
    assert read.status_code == 200, read.text
    source = read.json()
    return client.post("/api/horse-transfers/editor-commands/care_editor_transfer/create", headers=headers, json={
        "request_id": request_id, "context": {"subject_id": horse, "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": source["source_version"], "data": {"horse_id": horse, "new_owner_user_id": to, **fields}})


def test_a_refused_transfer_leaves_the_form_free_to_name_someone_else(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    refused = _editor(client, "h_adult", "adult", "horse_owner", "c103-transfer-0001", "little")
    assert refused.status_code == 409
    # The code is what lets the screen release the form, and the message is the sentence it shows (operationError).
    assert refused.json()["detail"] == {"code": "editor_command_rejected",
                                        "message": "Nobody can accept this yet. This new owner needs a verified guardian linked, or their age confirmed."}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    done = _editor(client, "h_adult", "adult", "horse_owner", "c103-transfer-0001", "buyer")
    assert done.status_code == 200, done.text


def test_a_second_transfer_of_the_horse_is_refused_before_the_receipt_too(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    refused = _editor(client, "h_adult", "adult", "horse_owner", "c103-transfer-0002", "buyer")
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "editor_command_rejected", "message": "A pending transfer already exists for this horse."}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def test_the_owners_side_hears_of_approval_only_as_they_can_act(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    row = _awaiting_approval(db, client)   # no age on file, so the owner acts for themselves
    assert client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers("manager", "barn_manager"), json={}).status_code == 200
    told = _told(db, "barn_approved_from")
    assert told["far_kid"]["summary"] == "The new owner can accept it now."   # told themselves, as they're the one who can act
    assert told["guardian"]["no_link"] is True and "Open the app with them" in told["guardian"]["summary"]


def test_a_guardian_on_a_provider_account_can_open_their_transfers(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "guardian"}, {"$set": {"role": "veterinarian"}})
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    listed = client.get("/api/horse-transfers/pending", headers=_headers("guardian", "veterinarian"))
    assert listed.status_code == 200 and [t["accepts_as_guardian"] for t in listed.json()["items"]] == [True]


def test_the_forms_other_refusals_leave_it_free_too(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    no_categories = _editor(client, "h_adult", "adult", "horse_owner", "c103-transfer-0003", "buyer", categories=[])
    wrong_barn = _editor(client, "h_adult", "adult", "horse_owner", "c103-transfer-0004", "buyer", destination_barn_id="barn_typo")
    assert (no_categories.status_code, wrong_barn.status_code) == (422, 422)
    assert no_categories.json()["detail"] == {"code": "editor_command_rejected", "message": "At least one transfer category is required."}
    assert wrong_barn.json()["detail"] == {"code": "editor_command_rejected", "message": "Destination barn must match the new owner's barn."}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def _awaiting_approval(db, client):
    db.users.insert_one({**_person("far_kid"), "barn_id": BARN})
    db.student_profiles.insert_one({"id": "stu_far", "barn_id": BARN, "full_name": "Kid", "minor_status": "unknown", "user_id": "far_kid",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_far", link_id="link_far")
    db.barns.insert_one({"id": "barn_far", "name": "Far", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({**_person("far_new", minor_status="adult"), "barn_id": "barn_far"})
    db.horses.insert_one({"id": "h_kid", "barn_id": BARN, "name": "Kid's", "status": "active", "owner_id": "far_kid"})
    made = client.post("/api/horse-transfers", headers=_headers("far_kid"), json={"horse_id": "h_kid", "new_owner_user_id": "far_new"})
    assert made.status_code in (200, 201), made.text
    return db.horse_transfer_requests.find_one({"horse_id": "h_kid"})


def test_a_failed_lookup_takes_no_ones_link_away(client, isolated_app_database, monkeypatch):
    from core import leasee_grants as owners
    db = isolated_app_database
    _seed(db, client)
    row = _awaiting_approval(db, client)

    async def fails(*_args, **_kwargs):
        raise RuntimeError("lookup down")
    monkeypatch.setattr(owners, "stands_for_owner", fails)
    assert client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers("manager", "barn_manager"), json={}).status_code == 200
    assert "no_link" not in _told(db, "barn_approved_from")["guardian"]


def test_a_guardian_based_at_another_barn_finds_the_transfer_they_can_act_on(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.barns.insert_one({"id": "barn_home", "name": "Home", "status": "active", "timezone": "America/Denver"})
    db.horse_transfer_requests.insert_one({"id": "t_far", "horse_id": "h_minor", "source_barn_id": BARN, "status": "pending_acceptance", "to_owner_user_id": "buyer",
                                           "from_owner_user_id": "minor", "created_by_user_id": "an_earlier_guardian", "created_as_guardian": True,
                                           "from_owner_guardian_user_ids": [], "categories": []})   # this guardian came after it began
    db.users.update_one({"id": "guardian"}, {"$set": {"barn_id": "barn_home"}})
    listed = client.get("/api/horse-transfers/pending", headers=_headers("guardian", "parent"))
    assert listed.status_code == 200 and [t["id"] for t in listed.json()["items"]] == ["t_far"]
