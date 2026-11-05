"""Co-owners hold the owner's standing on the ledger and on owner requests (founder C91, C97), and a minor still does not
write alone (C103). Reads use ``is_owner_of``; a write goes through ``may_write_as_owner``. What a co-owner must not get is
tested beside what they must: another horse's requests, a lessee's, and anything through a trainer or rider field.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.ai_horse_week import _owned
from core.auth import create_token

BARN = "barn_csr"
FIELDS = ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")
LIST_FIELDS = ("secondary_owner_ids", "owner_user_ids")
ROLES = {"first": "horse_owner", "member": "horse_owner", "outsider": "horse_owner", "tenant": "horse_owner",
         "teen": "rider", "mum": "parent", "mgr": "barn_manager"}
LINK = {"student_profile_id": "sp_csr", "barn_id": BARN, "status": "active", "authority_scopes": ["COMMUNICATION"]}


def h(uid):
    return {"Authorization": f"Bearer {create_token(uid, ROLES[uid], BARN)}"}


def named(field, uid):
    return {field: [uid] if field in LIST_FIELDS else uid}


def horse(hid, field="secondary_owner_ids", uid="member", **extra):
    first = {} if field == "owner_id" else {"owner_id": "first"}
    return {"id": hid, "barn_id": BARN, "name": hid.title(), "status": "active", **first, **named(field, uid), **extra}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Requests", "status": "active"})
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role, "barn_id": BARN,
                            "email_verified": True, "account_status": "active", "role_status": "active",
                            **({"minor_status": "minor_13_to_17", "student_profile_id": "sp_csr"} if uid == "teen"
                               else {"minor_status": "adult"})})
    d.student_profiles.insert_one({"id": "sp_csr", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "teen"})
    d.guardian_links.insert_one({"id": "gl_csr", "guardian_user_id": "mum", **LINK})
    return d


def lease(db, hid, uid="tenant"):
    ends = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    db.horse_access_grants.insert_one({"id": f"lease_{hid}", "barn_id": BARN, "horse_id": hid, "grant_type": "lessee",
                                       "grantee_user_id": uid, "status": "active", "scope": ["read", "request"], "ends_at": ends})
    db.horses.update_one({"id": hid}, {"$set": {"lessee_user_ids": [uid]}})


def ask(client, hid, uid, message="Could the vet look at this"):
    return client.post(f"/api/horse-ledger/{hid}/owner-service-requests", headers=h(uid),
                       json={"request_type": "question", "message": message})


def requests_seen(client, hid, uid):
    r = client.get(f"/api/horse-ledger/{hid}/owner-service-requests", headers=h(uid))
    assert r.status_code == 200, r.text
    return sorted(row["message"] for row in r.json()["items"])


@pytest.mark.parametrize("field", FIELDS)
def test_the_owner_named_in_each_field_reads_the_ledger_and_its_requests(client, db, field):
    db.horses.insert_one(horse("h_each", field))
    assert client.get("/api/horse-ledger/h_each", headers=h("member")).status_code == 200
    assert client.get("/api/horse-ledger/h_each/care-plan-changes", headers=h("member")).status_code == 200
    assert client.get("/api/horse-ledger/h_each/owner-summary", headers=h("member")).status_code == 200
    assert requests_seen(client, "h_each", "member") == []


@pytest.mark.parametrize("field", ("trainer_id", "trainer_user_id", "rider_id", "guardian_user_id"))
def test_a_name_on_another_field_opens_nothing(client, db, field):
    db.horses.insert_one(horse("h_other", "owner_id", "first", **{field: "outsider"}))
    for path in ("", "/care-plan-changes", "/owner-summary", "/owner-service-requests"):
        assert client.get(f"/api/horse-ledger/h_other{path}", headers=h("outsider")).status_code == 404, path
    assert ask(client, "h_other", "outsider").status_code == 404


@pytest.mark.parametrize("field", FIELDS[1:])
def test_co_owners_see_each_others_requests_and_only_on_this_horse(client, db, field):
    db.horses.insert_many([horse("h_shared", field), horse("h_elsewhere", "owner_id", "first")])
    assert ask(client, "h_shared", "first", "From the first owner").status_code == 200
    assert ask(client, "h_shared", "member", "From the co-owner").status_code == 200
    assert ask(client, "h_elsewhere", "first", "About another horse").status_code == 200
    both = ["From the co-owner", "From the first owner"]
    assert requests_seen(client, "h_shared", "member") == both and requests_seen(client, "h_shared", "first") == both
    summary = client.get("/api/horse-ledger/h_shared/owner-summary", headers=h("member")).json()
    assert sorted(r["message"] for r in summary["recent_owner_requests"]) == both
    assert summary["care_status"] == "follow_up_available"


def test_a_co_owner_sees_the_request_of_whoever_asked_with_their_id(client, db):
    db.horses.insert_one(horse("h_who"))
    ask(client, "h_who", "first", "Named")
    row = client.get("/api/horse-ledger/h_who/owner-service-requests", headers=h("member")).json()["items"][0]
    assert row["owner_user_id"] == "first"


def test_a_managers_note_stays_with_the_owner_it_answered(client, db):
    db.horses.insert_one(horse("h_note"))
    rid = ask(client, "h_note", "first", "Is the farrier booked").json()["id"]
    r = client.patch(f"/api/horse-ledger/h_note/owner-service-requests/{rid}", headers=h("mgr"), json={"staff_note": "Private answer"})
    assert r.status_code == 200, r.text
    path = "/api/horse-ledger/h_note"
    assert "Private answer" in client.get(f"{path}/owner-service-requests", headers=h("first")).text
    assert "Private answer" in client.get(f"{path}/owner-summary", headers=h("first")).text
    for read in ("owner-service-requests", "owner-summary"):
        seen = client.get(f"{path}/{read}", headers=h("member"))
        assert "Is the farrier booked" in seen.text and "Private answer" not in seen.text, read
    assert "Private answer" in client.get(f"{path}/owner-service-requests", headers=h("mgr")).text
    assert "Private answer" in client.get(f"{path}/owner-summary", headers=h("mgr")).text


def test_a_lessee_sees_their_own_requests_and_owners_do_not_gain_theirs(client, db):
    db.horses.insert_one(horse("h_leased"))
    lease(db, "h_leased")
    assert ask(client, "h_leased", "tenant", "From the lessee").status_code == 200
    assert ask(client, "h_leased", "first", "From the owner").status_code == 200
    assert requests_seen(client, "h_leased", "tenant") == ["From the lessee"]
    assert requests_seen(client, "h_leased", "member") == ["From the owner"]


def test_a_minor_co_owner_reads_and_does_not_write_alone(client, db):
    db.horses.insert_one(horse("h_teen", "owner_user_ids", "teen"))
    assert ask(client, "h_teen", "first", "From the adult").status_code == 200
    assert client.get("/api/horse-ledger/h_teen", headers=h("teen")).status_code == 200
    assert requests_seen(client, "h_teen", "teen") == ["From the adult"]
    r = ask(client, "h_teen", "teen", "On my own")
    assert r.status_code == 403, r.text
    assert requests_seen(client, "h_teen", "first") == ["From the adult"]


def test_a_verified_guardian_asks_for_a_minor_co_owner_and_the_owners_see_it(client, db):
    db.horses.insert_one(horse("h_ward", "secondary_owner_ids", "teen"))
    assert ask(client, "h_ward", "mum", "For my daughter").status_code == 200
    assert requests_seen(client, "h_ward", "first") == ["For my daughter"]
    assert ask(client, "h_ward", "first", "From the adult").status_code == 200
    assert requests_seen(client, "h_ward", "mum") == ["For my daughter", "From the adult"]


@pytest.mark.parametrize("field", FIELDS)
def test_the_horse_week_reads_for_the_owner_named_in_each_field(db, field):
    db.horses.insert_one(horse("h_week", field))
    reader = {"id": "member", "role": "horse_owner", "barn_id": BARN}
    assert db.horses.count_documents(_owned(reader, "h_week")) == 1
    assert db.horses.count_documents(_owned({**reader, "id": "outsider"}, "h_week")) == 0


def test_a_removed_guardian_keeps_their_own_requests_and_reads_nobody_elses(client, db):
    db.horses.insert_one(horse("h_fence", "secondary_owner_ids", "teen"))
    assert ask(client, "h_fence", "mum", "From the guardian").status_code == 200
    assert ask(client, "h_fence", "first", "From the adult").status_code == 200
    db.horses.update_one({"id": "h_fence"}, {"$set": {"removed_custodian_user_ids": ["mum"]}})
    assert requests_seen(client, "h_fence", "mum") == ["From the guardian"]


def test_a_manager_who_also_owns_the_horse_keeps_the_notes_on_the_summary(client, db):
    db.horses.insert_one(horse("h_mgr", "secondary_owner_ids", "mgr"))
    rid = ask(client, "h_mgr", "first", "Is the farrier booked").json()["id"]
    client.patch(f"/api/horse-ledger/h_mgr/owner-service-requests/{rid}", headers=h("mgr"), json={"staff_note": "Private answer"})
    assert "Private answer" in client.get("/api/horse-ledger/h_mgr/owner-summary", headers=h("mgr")).text


def member_horses(uid, role, writing=False):
    import asyncio
    import os

    import motor.motor_asyncio

    from core import community_help as ch

    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await ch.member_horse_ids(client[os.environ["DB_NAME"]], BARN, {"id": uid, "role": role}, writing=writing)
        finally:
            client.close()
    return asyncio.run(go())


@pytest.mark.parametrize("role", ["parent", "horse_owner", "rider"])
def test_community_help_covers_a_verified_guardian_whatever_their_role(db, role):
    db.horses.insert_one(horse("h_ward", "owner_id", "teen"))
    db.users.update_one({"id": "mum"}, {"$set": {"role": role}})
    assert member_horses("mum", role, writing=True) == {"h_ward"}
    assert member_horses("mum", role) == {"h_ward"}                 # the board reads what they may report on


def test_community_help_covers_no_guardian_the_owner_removed(db):
    # FD-27: a guardian isn't an owner, so the list reaches them, here as it does on the ledger.
    db.horses.insert_one(horse("h_ward", "owner_id", "teen", removed_custodian_user_ids=["mum"]))
    assert member_horses("mum", "parent", writing=True) == set() and member_horses("mum", "parent") == set()


def test_community_help_gives_a_revoked_guardian_link_nothing(db):
    db.horses.insert_one(horse("h_ridden", "owner_id", "first", rider_id="teen"))
    assert member_horses("mum", "parent") == {"h_ridden"}
    db.guardian_links.update_one({"id": "gl_csr"}, {"$set": {"status": "revoked"}})
    assert member_horses("mum", "parent") == set()


def test_community_help_covers_no_guardian_of_someone_of_unknown_age(db):
    db.horses.insert_one(horse("h_ward", "owner_id", "teen"))
    db.users.update_one({"id": "teen"}, {"$unset": {"minor_status": ""}})
    db.student_profiles.update_one({"id": "sp_csr"}, {"$set": {"minor_status": "unknown"}})
    assert member_horses("mum", "parent", writing=True) == set()


# Real editor commands: the browser reaches a report and an alert this way, and a refusal must not leave a pending receipt.

def community_world(db):
    db.horses.insert_one(horse("h_own", "owner_id", "teen"))
    db.lessons.insert_one({"id": "l_own", "barn_id": BARN, "trainer_id": "coach", "horse_id": "h_own", "rider_id": "someone"})
    db.community_help_settings.insert_one({"id": "st", "barn_id": BARN, "scope": "trainer", "trainer_user_id": "coach", "enabled": True})
    db.community_help_members.insert_one({"id": "mb", "barn_id": BARN, "user_id": "teen", "opted_in": True})
    db.tasks.insert_one({"id": "t_own", "barn_id": BARN, "title": "Feed", "category": "feed", "status": "scheduled",
                         "linked_horse_ids": ["h_own"], "scheduled_at": datetime.now(timezone.utc).isoformat()})


@pytest.mark.parametrize("adapter,action,subject,data", [
    ("care_editor_community_task", "report", "t_own", {"client_report_id": "report-000001", "outcome": "done"}),
    ("care_editor_community_alert", "alert", BARN, {"horse_id": "h_own", "kind": "injury", "message": "She is lame"}),
])
def test_a_minor_owners_refused_command_is_refused_before_its_receipt(client, db, adapter, action, subject, data):
    community_world(db)
    prefix = "/api/community-help"
    source = client.get(f"{prefix}/editor-sources/{adapter}", params={"subject_id": subject}, headers=h("teen"))
    assert source.status_code == 200, source.text                    # the read stands: only the write is refused
    r = client.post(f"{prefix}/editor-commands/{adapter}/{action}", headers=h("teen"), json={
        "request_id": f"minor-{action}-1", "base_version": source.json()["source_version"], "data": data,
        "context": {"subject_id": subject, "record_id": None, "source_version": "everyday-editor:v1"}})
    assert r.status_code == 403, r.text
    receipt = client.get(f"{prefix}/editor-commands/{adapter}/{action}/minor-{action}-1", headers=h("teen"))
    assert receipt.status_code == 404 or receipt.json().get("state") != "pending", receipt.text
    assert db.community_help_reports.count_documents({}) == 0 and db.community_help_alerts.count_documents({}) == 0


def test_a_minor_owners_report_isnt_approved_on_their_ownership_alone(db):
    # They may have filed it while they rode a horse on this roster; once they don't, owning one doesn't carry it (C103).
    import asyncio
    import os

    import motor.motor_asyncio

    from core import community_help_v2 as v2

    community_world(db)

    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await v2.reporter_still_eligible(client[os.environ["DB_NAME"]], BARN, {"reported_by_user_id": "teen", "task_id": "t_own"})
        finally:
            client.close()
    assert asyncio.run(go()) == "The member who reported this has left community help."
    db.horses.update_one({"id": "h_own"}, {"$set": {"rider_id": "teen"}})
    assert asyncio.run(go()) is None


def scope_of(uid, role, writing=False):
    import asyncio
    import os

    import motor.motor_asyncio

    from core import community_help as ch

    async def go():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await ch.resolve_alert_scope(client[os.environ["DB_NAME"]], BARN, {"id": uid, "role": role}, writing=writing)
        finally:
            client.close()
    return asyncio.run(go())


def test_a_program_doesnt_bring_back_a_horse_the_owner_removed_someone_from(db):
    # FD-27: one ward's horse connects the guardian to the roster, and the roster still leaves out the horse they were removed from.
    from core import community_help as ch
    community_world(db)
    db.horses.insert_one(horse("h_two", "owner_id", "teen", removed_custodian_user_ids=["mum"]))
    db.lessons.insert_one({"id": "l_two", "barn_id": BARN, "trainer_id": "coach", "horse_id": "h_two", "rider_id": "someone"})
    db.community_help_members.insert_one({"id": "mb2", "barn_id": BARN, "user_id": "mum", "opted_in": True})
    for writing in (False, True):
        scope = scope_of("mum", "parent", writing)
        assert scope["horse_ids"] == ["h_own"], scope
        assert not ch.horse_in_scope(scope, "h_two") and not ch.task_in_scope(scope, {"linked_horse_ids": ["h_two"]})


def test_a_task_on_a_removed_horse_and_another_stays_out(db):
    # It can't be split, and reporting it would be reporting on the horse they were removed from.
    from core import community_help as ch
    community_world(db)
    db.horses.insert_one(horse("h_two", "owner_id", "teen", removed_custodian_user_ids=["mum"]))
    db.lessons.insert_one({"id": "l_two", "barn_id": BARN, "trainer_id": "coach", "horse_id": "h_two", "rider_id": "someone"})
    db.community_help_members.insert_one({"id": "mb2", "barn_id": BARN, "user_id": "mum", "opted_in": True})
    scope = scope_of("mum", "parent")
    assert ch.task_in_scope(scope, {"linked_horse_ids": ["h_own"]})
    assert not ch.task_in_scope(scope, {"linked_horse_ids": ["h_own", "h_two"]})


def test_a_barn_wide_program_doesnt_bring_it_back_either(client, db):
    from core import community_help as ch
    community_world(db)
    db.community_help_settings.delete_many({})
    db.community_help_settings.insert_one({"id": "fs", "barn_id": BARN, "scope": "facility", "enabled": True})
    db.horses.insert_one(horse("h_two", "owner_id", "teen", removed_custodian_user_ids=["mum"]))
    db.tasks.insert_one({"id": "t_two", "barn_id": BARN, "title": "Hay", "category": "feed", "status": "scheduled",
                         "linked_horse_ids": ["h_two"], "scheduled_at": datetime.now(timezone.utc).isoformat()})
    db.community_help_members.insert_one({"id": "mb2", "barn_id": BARN, "user_id": "mum", "opted_in": True})
    scope = scope_of("mum", "parent")
    assert scope["mode"] == "facility" and not ch.horse_in_scope(scope, "h_two") and ch.horse_in_scope(scope, "h_own")
    board = client.get("/api/community-help/board", headers=h("mum")).json()
    assert "t_two" not in [t["id"] for t in board["tasks"]] and "t_own" in [t["id"] for t in board["tasks"]]
    assert [row["id"] for row in board["alertable_horses"]] == ["h_own"]


def test_a_guardian_link_that_doesnt_stand_gives_no_reach_through_a_ward_who_rides(db):
    db.horses.insert_one(horse("h_ridden", "owner_id", "first", rider_id="teen"))
    assert member_horses("mum", "parent") == {"h_ridden"}
    db.guardian_links.update_one({"id": "gl_csr"}, {"$set": {"expires_at": "2020-01-01T00:00:00+00:00"}})
    assert member_horses("mum", "parent") == set()


@pytest.mark.parametrize("other,reach", [({"status": "suspended"}, False), ({"status": "active", "disputed": True}, False),
                                         ({"status": "active", "expires_at": "2020-01-01T00:00:00+00:00"}, True)])
def test_every_row_counts_when_a_guardian_has_two_links_to_one_ward(db, other, reach):
    # Lead, 1 Nov: a suspended or disputed row outweighs a clean duplicate. A row that has lapsed doesn't.
    db.horses.insert_one(horse("h_ridden", "owner_id", "first", rider_id="teen"))
    db.guardian_links.insert_one({"id": "gl_two", "guardian_user_id": "mum", **{**LINK, **other}})
    assert member_horses("mum", "parent") == ({"h_ridden"} if reach else set())


def test_a_report_a_qualification_stops_is_refused_before_its_receipt(client, db, monkeypatch):
    from core import community_help_programs as programs

    async def as_is(_db, _barn, _user, scope):
        return scope
    monkeypatch.setattr(programs, "enabled", lambda: True)
    monkeypatch.setattr(programs, "apply_admission", as_is)
    monkeypatch.setattr(programs, "task_allowed", lambda scope, task: False)
    community_world(db)
    db.horses.update_one({"id": "h_own"}, {"$set": {"rider_id": "teen"}})
    adapter, prefix = "care_editor_community_task", "/api/community-help"
    source = client.get(f"{prefix}/editor-sources/{adapter}", params={"subject_id": "t_own"}, headers=h("teen"))
    assert source.status_code == 200, source.text
    r = client.post(f"{prefix}/editor-commands/{adapter}/report", headers=h("teen"), json={
        "request_id": "qualification-1", "base_version": source.json()["source_version"],
        "data": {"client_report_id": "report-000002", "outcome": "done"},
        "context": {"subject_id": "t_own", "record_id": None, "source_version": "everyday-editor:v1"}})
    assert r.status_code == 403 and "qualification" in r.text
    assert client.get(f"{prefix}/editor-commands/{adapter}/report/qualification-1", headers=h("teen")).status_code == 404
    answers = iter([True, False])    # the board offers it through one program, and the write scope's program doesn't allow it
    monkeypatch.setattr(programs, "task_allowed", lambda scope, task: next(answers))
    board = client.get(f"{prefix}/board", headers=h("teen")).json()
    assert [t["id"] for t in board["tasks"]] == ["t_own"] and board["report_task_ids"] == []


def test_a_horse_gone_from_scope_is_not_found_and_not_a_matter_for_a_guardian(client, db):
    community_world(db)
    db.horses.update_one({"id": "h_own"}, {"$set": {"rider_id": "teen"}})
    db.horses.insert_one(horse("h_gone", "owner_id", "first"))
    adapter, prefix = "care_editor_community_alert", "/api/community-help"
    source = client.get(f"{prefix}/editor-sources/{adapter}", params={"subject_id": BARN}, headers=h("teen"))
    r = client.post(f"{prefix}/editor-commands/{adapter}/alert", headers=h("teen"), json={
        "request_id": "gone-alert-1", "base_version": source.json()["source_version"],
        "data": {"horse_id": "h_gone", "kind": "injury", "message": "She is lame"},
        "context": {"subject_id": BARN, "record_id": None, "source_version": "everyday-editor:v1"}})
    assert r.status_code == 404 and "guardian" not in r.text

