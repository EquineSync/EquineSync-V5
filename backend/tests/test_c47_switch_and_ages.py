"""Founder C47 behind its switch, and recording a missing age (3 Nov 2026).

``COMMS_FEATURES=minor_sender_policy`` puts the rule in effect; unset, every
send and read behaves as before C47, so a promotion changes nothing.
``minor_sender_policy_setup`` opens only the "Runs a training program" setting
and the age prompt. In-process, real app, except where a pure function is
enough."""
from __future__ import annotations

import asyncio

import pytest

from core import minor_communication as mc
from test_c47_minor_sender_policy import BARN, _h, _seed, _set_flag, _to_teen


@pytest.fixture(autouse=True)
def _switch_off(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)


def _on(monkeypatch, value="minor_sender_policy"):
    monkeypatch.setenv("COMMS_FEATURES", value)


# ------------------------------------------------------------- switch off

def test_with_the_switch_off_a_groom_messages_a_teen_as_before(client, isolated_app_database):
    _seed(isolated_app_database, client)
    sent = _to_teen(client, "c47_groom")
    assert sent.status_code == 200, sent.text
    assert isolated_app_database.audit_log.find_one({"action": "minor_communication.sender_not_permitted"}) is None


def test_with_the_switch_off_a_minor_still_reads_barn_wide_messages(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert client.post("/api/messages", headers=_h("c47_mgr"),
                       json={"subject": "Arena closed", "body": "Footing work", "visibility": "owner_visible"}).status_code == 200
    assert "Arena closed" in {m["subject"] for m in client.get("/api/messages", headers=_h("c47_teen")).json()}


def test_with_the_switch_off_the_setting_and_the_age_prompt_are_not_there(client, isolated_app_database):
    _seed(isolated_app_database, client)
    assert client.get("/api/staff/training-program-runners", headers=_h("c47_owner")).status_code == 404
    assert _set_flag(client, "c47_owner", "c47_mgr").status_code == 404
    assert client.get("/api/me/ages-to-record", headers=_h("c47_owner")).status_code == 404
    assert client.put("/api/me/ages-to-record/account/c47_teen", headers=_h("c47_owner"),
                      json={"birthdate": "2000-01-01"}).status_code == 404
    assert isolated_app_database.training_program_runners.count_documents({}) == 0


def test_a_minor_with_no_guardian_is_held_only_once_the_rule_is_in_effect(monkeypatch):
    resolved = [{"user_id": "teen", "rule": mc.RULE_GUARDIAN_COPY, "guardian_user_ids": [], "student_profile_id": "sp"}]
    ids, _ = mc.apply_recipient_list_rules(["teen", "adult"], resolved)
    assert ids == ["teen", "adult"]                                   # as before C47
    _on(monkeypatch)
    ids, summary = mc.apply_recipient_list_rules(["teen", "adult"], resolved)
    assert ids == ["adult"] and summary["held_from_user_ids"] == ["teen"]


def test_setup_opens_the_setting_but_the_rule_stays_off(client, isolated_app_database, monkeypatch):
    _on(monkeypatch, "minor_sender_policy_setup")
    _seed(isolated_app_database, client)
    assert client.get("/api/staff/training-program-runners", headers=_h("c47_owner")).status_code == 200
    assert _set_flag(client, "c47_owner", "c47_mgr").status_code == 200
    assert _to_teen(client, "c47_groom").status_code == 200


# --------------------------------------------- review findings, rule on

def test_a_minor_listed_as_a_guardian_does_not_get_past_the_sender_check(client, isolated_app_database, monkeypatch):
    """C47 review finding 1: guardian_user_ids is client-sent, so a minor listed there is checked too."""
    _on(monkeypatch)
    db = isolated_app_database
    _seed(db, client)
    sent = client.post("/api/messages", headers=_h("c47_groom"), json={
        "subject": "Pickup", "body": "Boots in the tack room", "to_user_id": "c47_parent", "student_profile_id": "stu_teen",
        "participant_user_ids": ["c47_parent"], "guardian_user_ids": ["c47_teen"], "visibility": "staff_only"})
    assert sent.status_code == 403, sent.text
    assert sent.json()["detail"]["code"] == "MINOR_MESSAGING_NOT_PERMITTED"
    assert db.messages.count_documents({}) == 0


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_a, **_k):
        return self

    def __aiter__(self):
        async def gen():
            for row in self.rows:
                yield row
        return gen()


class _Users:
    def __init__(self, rows):
        self.rows = {r["id"]: r for r in rows}

    async def find_one(self, q, _p=None):
        return self.rows.get(q.get("id"))

    def find(self, *_a, **_k):
        return _Cursor([])


def test_a_provider_is_offered_a_minor_owners_guardian_instead_of_the_minor(monkeypatch):
    """C47 review finding 2: a provider holds no role in the barn, so with the rule on a minor owner is
    reached through their guardians, and the minor is not listed."""
    from core import minor_sender_policy, provider_messaging as pm

    class _DB:
        users = _Users([{"id": "teen", "full_name": "Tina", "role": "horse_owner"},
                        {"id": "parent", "full_name": "Pat", "role": "parent"},
                        {"id": "coach", "full_name": "Cole", "role": "trainer"}])

    async def horse(*_a, **_k):
        return {"id": "h1", "name": "Pony", "barn_id": "b1", "owner_id": "teen", "trainer_id": "coach"}

    async def resolve(_db, *, barn_id, user_ids):
        return [{"user_id": "teen", "guardian_user_ids": ["parent"]}] if "teen" in user_ids else []

    async def may_not(*_a, **_k):
        return False

    monkeypatch.setattr(pm, "require_provider_horse_access", horse)
    monkeypatch.setattr(mc, "resolve_minor_recipients", resolve)
    monkeypatch.setattr(minor_sender_policy, "may_message_minors", may_not)
    out = asyncio.run(pm.recipients_for_horse(_DB(), {"id": "farrier"}, "h1"))
    assert out["recipient_ids"] == ["coach", "parent"]
    assert [(p["user_id"], p["relation"]) for p in out["recipients"]] == [("coach", "trainer"), ("parent", "guardian_of_owner")]


# ----------------------------------------------------- recording an age

def _unknown_riders(db):
    for uid in ("c47_new", "c47_rowrider", "c47_profrider"):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("c47_", "").title(), "role": "rider",
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "row-1", "barn_id": BARN, "full_name": "Rowrider", "user_id": "c47_rowrider"})
    db.student_profiles.insert_one({"id": "stu_unknown", "barn_id": BARN, "display_name": "Profrider", "user_id": "c47_profrider",
                                    "status": "draft", "created_at": "2026-09-01T00:00:00+00:00"})
    db.guardian_links.insert_one({"id": "gl-unknown", "guardian_user_id": "c47_parent", "student_profile_id": "stu_unknown",
                                  "barn_id": BARN, "status": "active"})


def test_management_and_guardians_are_asked_to_record_a_missing_age(client, isolated_app_database, monkeypatch):
    _on(monkeypatch, "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    _unknown_riders(db)
    listed = client.get("/api/me/ages-to-record", headers=_h("c47_mgr"))
    assert listed.status_code == 200, listed.text
    by_name = {i["name"]: (i["kind"], i["target_id"]) for i in listed.json()["items"]}
    assert by_name == {"New": ("account", "c47_new"), "Rowrider": ("rider", "row-1"), "Profrider": ("student_profile", "stu_unknown")}
    assert "birthdate" not in listed.text
    parent = client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]
    assert [(i["kind"], i["target_id"], i["relation"]) for i in parent] == [("student_profile", "stu_unknown", "guardian")]
    assert client.get("/api/me/ages-to-record", headers=_h("c47_groom")).json()["items"] == []

    saved = client.put("/api/me/ages-to-record/account/c47_new", headers=_h("c47_mgr"), json={"birthdate": "1999-02-03"})
    assert saved.status_code == 200 and saved.json()["minor_status"] == "adult", saved.text
    assert db.users.find_one({"id": "c47_new"})["birthdate"] == "1999-02-03"
    audit = db.audit_log.find_one({"action": "account.birthdate_recorded", "resource_id": "c47_new"}, {"_id": 0})
    # The year must not reach the audit row. Its random id and microsecond timestamp can contain "1999" by chance
    # (a UUID ending ...1611999bf1 failed a gate on 9 Nov 2026), so they are left out of the check.
    logged = {key: value for key, value in audit.items() if key not in ("id", "ts", "_id")}
    assert audit["metadata"] == {"minor_status": "adult", "source": "barn_staff_entry"} and "1999" not in str(logged)
    assert client.put("/api/me/ages-to-record/account/c47_new", headers=_h("c47_mgr"),
                      json={"birthdate": "2015-02-03"}).status_code == 409          # never replaced here

    by_parent = client.put("/api/me/ages-to-record/student_profile/stu_unknown", headers=_h("c47_parent"), json={"birthdate": "2012-06-01"})
    assert by_parent.status_code == 200 and by_parent.json()["minor_status"] == "minor_13_to_17", by_parent.text
    assert db.student_profiles.find_one({"id": "stu_unknown"})["minor_status"] == "minor_13_to_17"
    left = {i["name"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_mgr")).json()["items"]}
    assert left == {"Rowrider"}                                       # the rider record keeps its own route


def test_recording_an_age_is_refused_to_anyone_else_and_for_a_record_that_speaks_for_it(client, isolated_app_database, monkeypatch):
    _on(monkeypatch, "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    _unknown_riders(db)
    body = {"birthdate": "1999-02-03"}
    assert client.put("/api/me/ages-to-record/account/c47_new", headers=_h("c47_groom"), json=body).status_code == 404
    assert client.put("/api/me/ages-to-record/student_profile/stu_unknown", headers=_h("c47_adult"), json=body).status_code == 404
    # the account of a rider whose student profile holds the age is not written: the profile is
    assert client.put("/api/me/ages-to-record/account/c47_profrider", headers=_h("c47_mgr"), json=body).status_code == 409
    assert client.put("/api/me/ages-to-record/rider/row-1", headers=_h("c47_mgr"), json=body).status_code == 422
    assert client.put("/api/me/ages-to-record/account/c47_new", headers=_h("c47_mgr"), json={"birthdate": "soon"}).status_code == 422
    assert db.users.find_one({"id": "c47_new"}).get("birthdate") is None


def test_a_rider_row_whose_profile_is_kept_by_another_barn_gets_the_age_on_the_account(client, isolated_app_database, monkeypatch):
    """Review: the classifier reads a rider row's profile only in the row's own barn, otherwise an unknown stand-in,
    so the account's own age is what decides; writing the far profile would never be read."""
    _on(monkeypatch, "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    db.users.insert_one({"id": "c47_far", "email": "c47_far@example.test", "full_name": "Far", "role": "rider", "barn_id": BARN,
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.insert_one({"id": "row-far", "barn_id": BARN, "full_name": "Far", "user_id": "c47_far", "student_profile_id": "stu_far"})
    db.student_profiles.insert_one({"id": "stu_far", "barn_id": "other_barn", "display_name": "Far", "status": "draft"})
    items = {i["name"]: (i["kind"], i["target_id"]) for i in client.get("/api/me/ages-to-record", headers=_h("c47_mgr")).json()["items"]}
    assert items["Far"] == ("account", "c47_far")
    assert client.put("/api/me/ages-to-record/account/c47_far", headers=_h("c47_mgr"), json={"birthdate": "1990-01-01"}).status_code == 200
    assert "Far" not in {i["name"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_mgr")).json()["items"]}


def test_an_account_that_says_unknown_itself_is_filled_with_its_profile(client, isolated_app_database, monkeypatch):
    """Review: an account's own "unknown" is stricter than any profile, so it gets the age the profile gets."""
    _on(monkeypatch, "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    _unknown_riders(db)
    db.users.update_one({"id": "c47_profrider"}, {"$set": {"minor_status": "unknown"}})
    assert client.put("/api/me/ages-to-record/student_profile/stu_unknown", headers=_h("c47_mgr"),
                      json={"birthdate": "1990-01-01"}).status_code == 200
    assert db.users.find_one({"id": "c47_profrider"})["minor_status"] == "adult"
    assert "Profrider" not in {i["name"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_mgr")).json()["items"]}


def test_a_profile_is_not_given_an_under_13_age_and_another_barns_profile_is_not_listed(client, isolated_app_database, monkeypatch):
    _on(monkeypatch, "minor_sender_policy_setup")
    db = isolated_app_database
    _seed(db, client)
    _unknown_riders(db)
    refused = client.put("/api/me/ages-to-record/student_profile/stu_unknown", headers=_h("c47_parent"), json={"birthdate": "2020-01-01"})
    assert refused.status_code == 422 and "under 13" in refused.text
    assert db.student_profiles.find_one({"id": "stu_unknown"}).get("birthdate") is None
    db.student_profiles.update_one({"id": "stu_unknown"}, {"$set": {"barn_id": "other_barn"}})
    assert "Profrider" not in {i["name"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_mgr")).json()["items"]}
    assert [i["target_id"] for i in client.get("/api/me/ages-to-record", headers=_h("c47_parent")).json()["items"]] == ["stu_unknown"]
