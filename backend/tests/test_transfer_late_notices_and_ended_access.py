"""A person who becomes able to accept is told, a link or a place that ended ends access on a row of any age, and a cancel the
form can't make leaves it free."""
from __future__ import annotations

from core import comms_features
from core.notification_links import link_for
from test_c103_minor_owner_writes import BARN, _headers, _link, _person, _seed, _told, _transfer

MANAGER = ("manager", "barn_manager")


def _unknown_age_owner(db, uid="kid", guardian=True):
    db.users.insert_one(_person(uid))
    db.student_profiles.insert_one({"id": f"stu_{uid}", "barn_id": BARN, "full_name": uid, "minor_status": "unknown", "user_id": uid,
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    if guardian:
        _link(db, f"stu_{uid}", link_id=f"link_{uid}")


def _links(client, profile, guardian):
    linked = client.post(f"/api/student-profiles/{profile}/guardian-links", headers=_headers(*MANAGER),
                         json={"guardian_user_id": guardian, "relationship": "parent", "is_primary": False})
    assert linked.status_code in (200, 201), linked.text


def test_a_replacement_guardian_is_told_they_can_accept(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    db.users.insert_one(_person("second_parent", "parent", minor_status="adult"))
    _links(client, "stu_minor", "second_parent")
    told = _told(db, "can_accept")
    assert set(told) == {"second_parent"}   # the first guardian heard when it began
    assert told["second_parent"]["summary"] == "You can accept it for them now, in Transfers."
    assert link_for(told["second_parent"], {"id": "second_parent", "role": "parent"}) == ("/horse-transfers", "Open transfers")


def test_a_link_to_a_ward_of_unknown_age_tells_nobody_yet(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _unknown_age_owner(db, guardian=False)
    assert _transfer(client, "adult", "h_adult", to="kid").status_code in (200, 201)
    _links(client, "stu_kid", "guardian")
    assert _told(db, "can_accept") == {}


def test_a_transfer_is_told_of_only_once_the_barn_has_approved_it(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "minor"}, {"$set": {"barn_id": "barn_c103_b"}})   # another barn, so the barn approves first
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert row["status"] == "owner_approved"
    db.users.insert_many([_person(p, "parent", minor_status="adult") for p in ("second_parent", "third_parent", "fourth_parent")])
    _links(client, "stu_minor", "second_parent")
    assert _told(db, "can_accept") == {}
    assert client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers(*MANAGER), json={}).status_code == 200
    _links(client, "stu_minor", "third_parent")
    assert set(_told(db, "can_accept")) == {"third_parent"}   # the second was told by the approval
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers("adult"), json={}).status_code == 200
    _links(client, "stu_minor", "fourth_parent")
    assert "fourth_parent" not in _told(db, "can_accept")


def test_a_guardian_of_another_ward_isnt_told_again(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    db.users.insert_one(_person("sibling", minor_status="minor_13_to_17"))
    db.student_profiles.insert_one({"id": "stu_sibling", "barn_id": BARN, "full_name": "Sibling", "birthdate": "2011-05-01", "minor_status": "minor_13_17",
                                    "user_id": "sibling", "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _links(client, "stu_sibling", "guardian")
    assert _told(db, "can_accept") == {}


def test_recording_a_wards_age_tells_their_guardian_who_can_then_accept(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(comms_features.ENV_VAR, comms_features.MINOR_SENDER_POLICY_SETUP)
    db = isolated_app_database
    _seed(db, client)
    _unknown_age_owner(db)
    assert _transfer(client, "adult", "h_adult", to="kid").status_code in (200, 201)
    recorded = client.put("/api/me/ages-to-record/student_profile/stu_kid", headers=_headers("guardian", "parent"), json={"birthdate": "2011-05-01"})
    assert recorded.status_code == 200, recorded.text
    assert _told(db, "can_accept")["guardian"]["summary"] == "You can accept it for them now, in Transfers."
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    accepted = client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("guardian", "parent"), json={"request_id": "late-accept-0001"})
    assert accepted.status_code == 200, accepted.text


def test_someone_already_told_isnt_told_again_when_their_age_is_recorded(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv(comms_features.ENV_VAR, comms_features.MINOR_SENDER_POLICY_SETUP)
    db = isolated_app_database
    _seed(db, client)
    _unknown_age_owner(db)
    assert _transfer(client, "adult", "h_adult", to="kid").status_code in (200, 201)
    recorded = client.put("/api/me/ages-to-record/student_profile/stu_kid", headers=_headers("guardian", "parent"), json={"birthdate": "1990-05-01"})
    assert recorded.status_code == 200, recorded.text
    assert _told(db, "can_accept") == {}   # they stood alone when it began, and heard then


def test_turning_18_tells_the_new_adult_they_accept_now(client, isolated_app_database):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import adulthood
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": "2008-01-01", "linked_user_id": "minor"}})
    db.users.update_one({"id": "minor"}, {"$set": {"birthdate": "2008-01-01", "student_profile_id": "stu_minor"}})   # as issue-login writes them
    db[adulthood.COLLECTION].insert_one({"id": "case_1", "student_profile_id": "stu_minor", "barn_id": BARN, "status": adulthood.SCHEDULED, "adult_on": "2026-01-01"})

    async def completes():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await adulthood.complete(mongo[db.name], "case_1")
        finally:
            mongo.close()
    asyncio.run(completes())
    told = _told(db, "can_accept")
    assert set(told) == {"minor"} and told["minor"]["title"] == "You can accept the transfer of Adult's now"


def _adult_case(db):
    from core import adulthood
    db.student_profiles.update_one({"id": "stu_minor"}, {"$set": {"birthdate": "2008-01-01", "linked_user_id": "minor"}})
    db.users.update_one({"id": "minor"}, {"$set": {"birthdate": "2008-01-01", "student_profile_id": "stu_minor"}})
    db[adulthood.COLLECTION].insert_one({"id": "case_2", "student_profile_id": "stu_minor", "barn_id": BARN, "status": adulthood.SCHEDULED, "adult_on": "2026-01-01"})


def test_the_adulthood_notice_comes_before_the_case_closes(client, isolated_app_database, monkeypatch):
    """A retry reclaims a case still completing, and can't reach anything after it closes."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import adulthood, hlc_notices
    db = isolated_app_database
    _seed(db, client)
    _adult_case(db)
    seen = []

    async def noted(*_args, **_kwargs):
        seen.append(db[adulthood.COLLECTION].find_one({"id": "case_2"})["status"])
    monkeypatch.setattr(hlc_notices, "an_age_was_recorded", noted)

    async def completes():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await adulthood.complete(mongo[db.name], "case_2")
        finally:
            mongo.close()
    asyncio.run(completes())
    assert seen == [adulthood.COMPLETING]
    assert db[adulthood.COLLECTION].find_one({"id": "case_2"})["status"] == adulthood.COMPLETED


def test_a_failed_notice_doesnt_hold_up_turning_18(client, isolated_app_database, monkeypatch):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import adulthood, hlc_notices
    db = isolated_app_database
    _seed(db, client)
    _adult_case(db)

    async def fails(*_args, **_kwargs):
        raise RuntimeError("notices down")
    monkeypatch.setattr(hlc_notices, "an_age_was_recorded", fails)

    async def completes():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await adulthood.complete(mongo[db.name], "case_2")
        finally:
            mongo.close()
    asyncio.run(completes())
    assert db[adulthood.COLLECTION].find_one({"id": "case_2"})["status"] == adulthood.COMPLETED


def test_a_stale_owner_gets_no_care_labels_from_the_continuity_preview(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    assert client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("adult")).status_code == 200
    db.horses.update_one({"id": "h_adult"}, {"$set": {"owner_id": "stranger"}})   # management recorded it before this switch went on
    assert client.get(f"/api/horse-transfers/{row['id']}/continuity-preview", headers=_headers("adult")).status_code == 404


def test_a_parent_who_no_longer_owns_the_horse_accepts_without_its_care_labels(client, isolated_app_database, monkeypatch):
    from core import hlc_features
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
    db = isolated_app_database
    _seed(db, client)
    db.horses.insert_one({"id": "h_parent", "barn_id": BARN, "name": "Parent's", "status": "active", "owner_id": "guardian"})
    db.medications.insert_one({"id": "med_1", "horse_id": "h_parent", "barn_id": BARN, "name": "PRIVATE-MED"})
    made = client.post("/api/horse-transfers", headers=_headers("guardian", "parent"), json={"horse_id": "h_parent", "new_owner_user_id": "minor"})
    assert made.status_code in (200, 201), made.text
    row = db.horse_transfer_requests.find_one({"horse_id": "h_parent"})
    url, headers = f"/api/horse-transfers/{row['id']}/continuity-preview", _headers("guardian", "parent")
    assert "PRIVATE-MED" in client.get(url, headers=headers).text
    db.horses.update_one({"id": "h_parent"}, {"$set": {"owner_id": "stranger"}})   # management recorded it before this switch went on
    stale = client.get(url, headers=headers)
    assert stale.status_code == 200 and "PRIVATE-MED" not in stale.text
    assert stale.json()["critical_items"] == [{"id": "medication:med_1", "kind": "medication"}]


def test_the_barn_waiting_notice_doesnt_count_as_told(client, isolated_app_database):
    """It said the barn approves first. Their link ends, the barn approves, and they're linked again: they hear it then."""
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "minor"}, {"$set": {"barn_id": "barn_c103_b"}})
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    link = db.guardian_links.find_one({"guardian_user_id": "guardian", "student_profile_id": "stu_minor"})
    db.guardian_links.update_one({"id": link["id"]}, {"$set": {"status": "revoked"}})
    assert client.post(f"/api/horse-transfers/{row['id']}/barn-approve", headers=_headers(*MANAGER), json={}).status_code == 200
    assert "guardian" not in _told(db, "barn_approved_to")
    _links(client, "stu_minor", "guardian")
    assert _told(db, "can_accept")["guardian"]["summary"] == "You can accept it for them now, in Transfers."


def test_staff_recording_a_riders_age_counts_too(client, isolated_app_database):
    """``user_id`` on the rider is a legacy row: no route writes one now, but the age rules still read it."""
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("rode"))
    db.riders.insert_one({"id": "rider_rode", "barn_id": BARN, "name": "Rode", "user_id": "rode", "created_at": "2026-09-01T00:00:00+00:00"})
    db.student_profiles.insert_one({"id": "stu_rode", "barn_id": BARN, "full_name": "Rode", "minor_status": "unknown", "user_id": "rode",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_rode", link_id="link_rode")
    assert _transfer(client, "adult", "h_adult", to="rode").status_code in (200, 201)
    saved = client.put("/api/riders/rider_rode/age", headers=_headers(*MANAGER), json={"age": 15, "birthdate": None})
    assert saved.status_code == 200, saved.text
    assert "guardian" in _told(db, "can_accept")


def test_a_failed_late_notice_leaves_the_link_made(client, isolated_app_database, monkeypatch):
    from core import leasee_grants as owners
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult", to="minor").status_code in (200, 201)

    async def fails(*_args, **_kwargs):
        raise RuntimeError("lookup down")
    monkeypatch.setattr(owners, "owner_guardians", fails)
    db.users.insert_one(_person("second_parent", "parent", minor_status="adult"))
    _links(client, "stu_minor", "second_parent")
    assert db.guardian_links.count_documents({"guardian_user_id": "second_parent"}) == 1


def test_a_guardian_behind_a_record_loses_an_old_row_when_their_link_ends(client, isolated_app_database):
    """A row from before created_as_guardian, where the snapshot of guardians can't name them either."""
    db = isolated_app_database
    _seed(db, client)
    db.owners.insert_one({"id": "rec_kid", "barn_id": BARN, "name": "Kid", "user_id": "minor"})
    db.horses.insert_one({"id": "h_rec", "barn_id": BARN, "name": "Record", "status": "active", "owner_id": "rec_kid"})
    db.horse_transfer_requests.insert_one({"id": "t_old", "horse_id": "h_rec", "source_barn_id": BARN, "status": "pending_acceptance", "to_owner_user_id": "buyer",
                                           "from_owner_user_id": "rec_kid", "created_by_user_id": "guardian", "from_owner_guardian_user_ids": [], "categories": []})
    headers = _headers("guardian", "parent")
    assert client.get("/api/horse-transfers/t_old", headers=headers).status_code == 200
    db.guardian_links.update_many({"guardian_user_id": "guardian"}, {"$set": {"status": "revoked"}})
    assert client.get("/api/horse-transfers/t_old", headers=headers).status_code == 404
    assert client.get("/api/horse-transfers/pending", headers=headers).json()["items"] == []
    assert client.post("/api/horse-transfers/t_old/cancel", headers=headers, json={}).status_code == 404


def test_someone_who_stopped_owning_the_horse_stops_seeing_the_transfer(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("co", minor_status="adult"))
    db.horses.update_one({"id": "h_both"}, {"$set": {"secondary_owner_ids": ["co"]}})
    assert _transfer(client, "co", "h_both").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_both"})
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("co")).status_code == 200
    db.horses.update_one({"id": "h_both"}, {"$set": {"owner_id": "buyer", "secondary_owner_ids": []}})   # as a transfer management recorded would leave it
    for who in ("co", "adult"):
        assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers(who)).status_code == 404
        assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers(who), json={}).status_code == 404


def test_the_owners_keep_a_finished_transfer(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("co", minor_status="adult"))
    db.horses.update_one({"id": "h_both"}, {"$set": {"secondary_owner_ids": ["co"]}})
    assert _transfer(client, "adult", "h_both").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_both"})
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"), json={"request_id": "late-accept-0002"}).status_code == 200
    for who in ("adult", "co"):
        assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers(who)).status_code == 200
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("stranger", "parent")).status_code == 404


def test_the_owner_keeps_a_finished_row_from_before_the_list_was_kept(client, isolated_app_database):
    """A legacy row: accepted before from_owner_people existed, so the row's own owner is all it can say."""
    db = isolated_app_database
    _seed(db, client)
    db.horse_transfer_requests.insert_one({"id": "t_old", "horse_id": "h_adult", "source_barn_id": BARN, "status": "accepted", "to_owner_user_id": "buyer",
                                           "from_owner_user_id": "adult", "created_by_user_id": "adult", "categories": []})
    assert client.get("/api/horse-transfers/t_old", headers=_headers("adult")).status_code == 200


def test_a_cancel_gives_nothing_back_to_someone_who_had_stopped_owning(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"owner_id": "stranger"}})   # as a transfer management recorded would leave it
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers(*MANAGER), json={}).status_code == 200
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("adult")).status_code == 404
    told = _told(db, "canceled")
    assert "adult" not in told and "stranger" in told   # the notice follows who owns it, as the page does


def test_someone_who_had_stopped_owning_hears_nothing_of_the_acceptance(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"owner_id": "stranger"}})   # as a transfer management recorded would leave it
    assert client.post(f"/api/horse-transfers/{row['id']}/accept", headers=_headers("buyer"), json={"request_id": "late-accept-0003"}).status_code == 200
    told = _told(db, "accepted")
    assert "adult" not in told and "stranger" in told


def test_the_owners_keep_a_canceled_transfer_too(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("co", minor_status="adult"))
    db.horses.update_one({"id": "h_both"}, {"$set": {"secondary_owner_ids": ["co"]}})
    assert _transfer(client, "co", "h_both").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_both"})
    assert client.post(f"/api/horse-transfers/{row['id']}/cancel", headers=_headers("co"), json={}).status_code == 200
    assert client.get(f"/api/horse-transfers/{row['id']}", headers=_headers("co")).status_code == 200


def _cancel_on_screen(client, horse, uid, role, transfer_id, request_id):
    from core.recovery_care_editors import SOURCE_VERSION
    headers = _headers(uid, role)
    source = client.get("/api/horse-transfers/editor-sources/care_editor_transfer", headers=headers, params={"subject_id": horse})
    assert source.status_code == 200, source.text
    return client.post("/api/horse-transfers/editor-commands/care_editor_transfer/cancel", headers=headers, json={
        "request_id": request_id, "context": {"subject_id": horse, "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": source.json()["source_version"], "data": {"transfer_id": transfer_id}})


def test_a_cancel_refused_on_screen_leaves_the_form_free(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    db = isolated_app_database
    _seed(db, client)
    assert _transfer(client, "adult", "h_adult").status_code in (200, 201)
    row = db.horse_transfer_requests.find_one({"horse_id": "h_adult"})
    db.horse_transfer_requests.update_one({"id": row["id"]}, {"$set": {"status": "canceled"}})
    refused = _cancel_on_screen(client, "h_adult", "adult", "horse_owner", row["id"], "late-cancel-0001")
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"code": "editor_command_rejected", "message": "Only active transfers can be canceled."}
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0


def test_the_refusal_names_the_fix_that_would_work(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    db.student_profiles.insert_one({"id": "stu_said", "barn_id": BARN, "full_name": "Said", "minor_status": "unknown", "user_id": "said_unknown",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.users.update_one({"id": "said_unknown"}, {"$set": {"student_profile_id": "stu_said"}})   # as issue-login writes it
    assert _transfer(client, "adult", "h_adult", to="said_unknown").json()["detail"].endswith("age needs confirming first.")
    _link(db, "stu_said", link_id="link_said")   # a guardian can't stand for an age nobody has recorded, so the fix is the same
    assert _transfer(client, "adult", "h_adult", to="said_unknown").json()["detail"].endswith("age needs confirming first.")
    db.users.insert_one(_person("known_kid", minor_status="minor_13_to_17"))
    assert _transfer(client, "adult", "h_adult", to="known_kid").json()["detail"] == "Nobody can accept this yet. This new owner needs a verified guardian linked."


def test_a_person_linked_by_a_rider_row_counts_when_the_profiles_age_is_recorded(client, isolated_app_database, monkeypatch):
    """``user_id`` on a rider is a legacy row, as above, and the age prompt writes to the profile, so the people behind it are read too."""
    monkeypatch.setenv(comms_features.ENV_VAR, comms_features.MINOR_SENDER_POLICY_SETUP)
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one(_person("via_rider"))
    db.student_profiles.insert_one({"id": "stu_via", "barn_id": BARN, "full_name": "Via", "minor_status": "unknown",
                                    "status": "lesson_ready", "created_at": "2026-09-01T00:00:00+00:00"})
    db.riders.insert_one({"id": "rider_via", "barn_id": BARN, "name": "Via", "user_id": "via_rider", "student_profile_id": "stu_via", "created_at": "2026-09-01T00:00:00+00:00"})
    _link(db, "stu_via", link_id="link_via")
    assert _transfer(client, "adult", "h_adult", to="via_rider").status_code in (200, 201)
    recorded = client.put("/api/me/ages-to-record/student_profile/stu_via", headers=_headers("guardian", "parent"), json={"birthdate": "2011-05-01"})
    assert recorded.status_code == 200, recorded.text
    assert "guardian" in _told(db, "can_accept")


def test_a_legacy_accepted_row_resends_its_notice_to_its_own_owner(client, isolated_app_database):
    """A legacy shape: accepted once the acceptance notices existed but before from_owner_people did, so its
    notices are still due with no people list kept. A resend falls back to the row's own owner. The row is
    seeded as that shape (no route writes "due" without the list); the resend runs through the API, as the new
    owner's retry, and tells from_owner_user_id -- the branch no fresh accept can reach."""
    db = isolated_app_database
    _seed(db, client)
    db.horse_transfer_requests.insert_one({"id": "t_legacy", "horse_id": "h_adult", "source_barn_id": BARN, "status": "accepted",
                                           "to_owner_user_id": "buyer", "from_owner_user_id": "adult", "created_by_user_id": "adult",
                                           "categories": [], "accepted_at": "2026-10-20T00:00:00+00:00", "acceptance_notices": "due"})
    retry = client.post("/api/horse-transfers/t_legacy/accept", headers=_headers("buyer"), json={"request_id": "legacy-resend-0001"})
    assert retry.status_code == 409   # already accepted; the retry only resends the notice still due
    assert set(_told(db, "accepted")) == {"adult"}   # from_owner_people is absent, so the row's own owner is told
