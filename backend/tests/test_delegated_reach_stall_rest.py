"""#1780, the first family (the acting lead's decision of 7 Dec on #1780): delegated authority reaches no further than
the delegator's own.

With ``IDENTITY_FEATURES=delegated_reach``, starting or ending stall rest on a horse needs ``stall_rest:manage`` for
that horse. That holds for the route and for the care editor (its source, its command and its saved receipt). The
actor holds it for the horse by their own role, or by a live delegation whose delegator holds it for that horse now.
The delegator may hold it by their role here, or by a live delegation of their own that does.

A delegator the horse's owner removed (FD-27) passes on nothing for that horse. So does one now in a role without the
capability. Another delegator who does qualify still authorizes, and so does the actor's own role. The actor's own
removal stays a 404, the stall-rest history reader is unchanged, and the delegation itself is left as it was. With
the switch off, nothing changes.

Real app and MongoDB, with synthetic people and horses."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_reach"
OTHER_BARN = "barn_reach_other"
USERS = {"owner_f": "horse_owner", "mgr_removed": "barn_manager", "mgr_other": "barn_manager",
         "tr_demoted": "trainer", "tr_direct": "trainer", "groom_d": "groom", "groom_removed": "groom",
         "groom_a": "groom", "rider_d": "rider"}
REST = {"reason": "Tendon strain", "turnout": "none"}
END = {"reason": "Vet cleared", "outcome": "returned_to_work"}
REFUSED = "Insufficient permissions"   # core.permissions.require's refusal for stall_rest:manage, word for word


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    for barn in (BARN, OTHER_BARN):
        db.barns.insert_one({"id": barn, "name": barn, "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "groom_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_user_id": "owner_f"}])
    return db


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps=("stall_rest:manage",), *, status="active", barn=BARN, starts=-1, ends=24, did=None):
    """A delegation as core/delegation.grant stores it, its window in hours from now."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": did or f"dlg_{frm}_{to}", "barn_id": barn, "status": status, "from_user_id": frm,
        "from_role": USERS[frm], "to_user_id": to, "to_role": USERS[to], "capabilities": list(caps),
        "reason": "Away at a show", "starts_at": (now + timedelta(hours=starts)).isoformat(),
        "ends_at": (now + timedelta(hours=ends)).isoformat(), "created_at": now.isoformat()})


def start(client, horse, uid):
    return client.post(f"/api/horses/{horse}/stall-rest", headers=h(uid), json=REST)


def end(client, horse, uid):
    return client.post(f"/api/horses/{horse}/stall-rest/end", headers=h(uid), json=END)


def open_orders(db, horse):
    return db.stall_rest_orders.count_documents({"horse_id": horse, "ended_at": None})


# ---------------- the routes ----------------

def test_a_delegate_of_a_removed_manager_starts_no_stall_rest_on_that_horse_but_still_on_others(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    before = db.horses.find_one({"id": "h_fenced"}, {"_id": 0})
    refused = start(client, "h_fenced", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert db.stall_rest_orders.count_documents({}) == 0
    assert db.horses.find_one({"id": "h_fenced"}, {"_id": 0}) == before
    assert start(client, "h_open", "groom_d").status_code == 200   # the manager still reaches this horse


def test_a_delegate_of_a_removed_manager_ends_no_stall_rest_on_that_horse(client, db, reach):
    assert start(client, "h_fenced", "mgr_other").status_code == 200
    delegate(db, "mgr_removed", "groom_d")
    refused = end(client, "h_fenced", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert open_orders(db, "h_fenced") == 1
    assert db.horses.find_one({"id": "h_fenced"})["status"] == "stall_rest"


def test_another_current_delegator_who_reaches_the_horse_still_authorizes(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_d")
    assert start(client, "h_fenced", "groom_d").status_code == 200
    assert end(client, "h_fenced", "groom_d").status_code == 200


@pytest.mark.parametrize("second", [
    {"status": "pending"},                       # an offer not yet answered grants nothing
    {"status": "revoked"},
    {"starts": 2, "ends": 24},                   # not yet started
    {"starts": -48, "ends": -1},                 # already over
    {"caps": ("health:write",)},                 # another capability
    {"barn": OTHER_BARN},                        # another barn
], ids=["pending", "revoked", "not-started", "over", "another-capability", "another-barn"])
def test_a_second_delegation_that_grants_nothing_now_does_not_authorize(client, db, reach, second):
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_d", did="dlg_second", **second)
    refused = start(client, "h_fenced", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert db.stall_rest_orders.count_documents({}) == 0


def test_a_second_delegator_who_is_not_a_current_member_does_not_authorize(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_d")
    db.users.update_one({"id": "mgr_other"}, {"$set": {"role_status": "suspended"}})
    assert start(client, "h_fenced", "groom_d").status_code == 403


def test_the_actors_own_role_is_not_fenced_by_a_removed_delegator(client, db, reach):
    delegate(db, "mgr_removed", "tr_direct")
    assert start(client, "h_fenced", "tr_direct").status_code == 200
    assert end(client, "h_fenced", "tr_direct").status_code == 200


def test_the_actors_own_removal_stays_a_404_whoever_delegated(client, db, reach):
    delegate(db, "mgr_other", "groom_removed")
    for uid in ("groom_removed", "mgr_removed"):
        refused = start(client, "h_fenced", uid)
        assert refused.status_code == 404 and refused.json()["detail"] == "Horse not found", refused.text
    assert db.stall_rest_orders.count_documents({}) == 0


def test_a_delegator_demoted_to_a_role_without_it_passes_on_nothing_while_it_is_absent(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    assert start(client, "h_open", "groom_d").status_code == 200
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    # Still a current member, so the session still carries the capability; the horse's check refuses it.
    me = client.get("/api/auth/me", headers=h("groom_d"))
    assert me.status_code == 200 and "stall_rest:manage" in me.json()["delegated_capabilities"], me.text
    refused = end(client, "h_open", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert open_orders(db, "h_open") == 1
    row = db.delegations.find_one({"id": "dlg_tr_demoted_groom_d"}, {"_id": 0})
    assert row["status"] == "active" and row["capabilities"] == ["stall_rest:manage"]   # the grant is kept
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})
    assert end(client, "h_open", "groom_d").status_code == 200   # the authority is back, and so is the grant's


def test_the_stall_rest_history_reader_is_unchanged(client, db, reach):
    assert start(client, "h_fenced", "mgr_other").status_code == 200
    delegate(db, "mgr_removed", "groom_d")
    read = client.get("/api/horses/h_fenced/stall-rest", headers=h("groom_d"))
    assert read.status_code == 200 and read.json()["current"]["reason"] == REST["reason"], read.text
    listed = client.get("/api/care/stall-rest", headers=h("groom_d"))
    assert listed.status_code == 200 and [o["horse_id"] for o in listed.json()["orders"]] == ["h_fenced"], listed.text


def test_with_the_switch_off_nothing_changes(client, db, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "tr_demoted", "rider_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    assert start(client, "h_fenced", "groom_d").status_code == 200
    assert end(client, "h_fenced", "groom_d").status_code == 200
    assert start(client, "h_open", "rider_d").status_code == 200
    source = client.get("/api/editor-sources/care_editor_stall_start", headers=h("groom_d"),
                        params={"subject_id": "h_fenced"})
    assert source.status_code == 200, source.text


# ---------------- the care editor ----------------

def _source(client, name, horse, uid):
    return client.get(f"/api/editor-sources/care_editor_{name}", headers=h(uid), params={"subject_id": horse})


def _command(client, name, action, horse, uid, data, rid, base):
    from core.recovery_care_editors import SOURCE_VERSION
    return client.post(f"/api/editor-commands/care_editor_{name}/{action}", headers=h(uid), json={
        "request_id": rid, "context": {"subject_id": horse, "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": base, "data": data})


def test_the_care_editor_opens_no_stall_rest_source_or_command_for_that_horse(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    for name in ("stall_start", "stall_end"):
        refused = _source(client, name, "h_fenced", "groom_d")
        assert refused.status_code == 403 and "Fenced" not in refused.text, refused.text
        assert _source(client, name, "h_open", "groom_d").status_code == 200
    base = _source(client, "stall_start", "h_fenced", "mgr_other").json()["source_version"]
    refused = _command(client, "stall_start", "start", "h_fenced", "groom_d", REST, "reach-start-1", base)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert db.stall_rest_orders.count_documents({}) == 0
    assert start(client, "h_fenced", "mgr_other").status_code == 200
    base = _source(client, "stall_end", "h_fenced", "mgr_other").json()["source_version"]
    refused = _command(client, "stall_end", "end", "h_fenced", "groom_d", END, "reach-end-1", base)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert open_orders(db, "h_fenced") == 1


def test_the_care_editor_still_starts_stall_rest_for_a_delegate_whose_delegator_reaches_the_horse(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    base = _source(client, "stall_start", "h_open", "groom_d").json()["source_version"]
    done = _command(client, "stall_start", "start", "h_open", "groom_d", REST, "reach-start-2", base)
    assert done.status_code == 200, done.text
    assert open_orders(db, "h_open") == 1


def test_a_saved_stall_rest_receipt_is_refused_once_the_delegators_reach_ends(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    base = _source(client, "stall_start", "h_open", "groom_d").json()["source_version"]
    assert _command(client, "stall_start", "start", "h_open", "groom_d", REST, "reach-start-3", base).status_code == 200
    path = "/api/editor-commands/care_editor_stall_start/start/reach-start-3"
    assert client.get(path, headers=h("groom_d")).status_code == 200
    db.horses.update_one({"id": "h_open"}, {"$set": {"removed_custodian_user_ids": ["mgr_removed"]}})   # the owner removes them
    refused = client.get(path, headers=h("groom_d"))
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text


# ---------------- the shared check ----------------

def _holds(db, person, capability, horse_id):
    from core import delegation
    from test_provider_recommendations_orders import _core

    async def call(mdb):
        horse = await mdb.horses.find_one({"id": horse_id}, {"_id": 0})
        role = (await mdb.users.find_one({"id": person}, {"_id": 0, "role": 1}))["role"]   # their role now
        return await delegation.holds_for_horse(mdb, {"id": person, "role": role, "barn_id": BARN}, capability, horse)
    return _core(db, call)


def test_each_capability_is_judged_on_its_own(db):
    delegate(db, "tr_demoted", "rider_d", ("stall_rest:manage", "health:write"))
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})   # a groom holds health:write, not stall rest
    assert _holds(db, "rider_d", "health:write", "h_open") is True
    assert _holds(db, "rider_d", "stall_rest:manage", "h_open") is False


def test_a_delegator_who_holds_it_by_their_own_delegation_passes_it_on_as_far_as_that_reaches(db):
    delegate(db, "tr_demoted", "groom_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    delegate(db, "mgr_other", "tr_demoted")
    assert _holds(db, "groom_d", "stall_rest:manage", "h_fenced") is True
    db.delegations.delete_one({"id": "dlg_mgr_other_tr_demoted"})
    delegate(db, "mgr_removed", "tr_demoted")
    assert _holds(db, "groom_d", "stall_rest:manage", "h_fenced") is False
    assert _holds(db, "groom_d", "stall_rest:manage", "h_open") is True


def test_delegations_that_name_each_other_grant_nothing_and_the_check_ends(db):
    delegate(db, "groom_a", "groom_d")
    delegate(db, "groom_d", "groom_a")
    assert _holds(db, "groom_d", "stall_rest:manage", "h_open") is False


def test_a_delegation_naming_a_capability_that_cannot_be_delegated_grants_nothing(db):
    delegate(db, "mgr_other", "groom_d", ("barn:manage",))   # never stored by grant, which refuses it
    assert _holds(db, "groom_d", "barn:manage", "h_open") is False


def test_a_person_with_no_id_or_an_unknown_capability_holds_nothing(db):
    from core import delegation
    from test_provider_recommendations_orders import _core
    horse = {"id": "h_open", "barn_id": BARN}

    async def call(mdb):
        return (await delegation.holds_for_horse(mdb, {"role": "barn_manager", "barn_id": BARN}, "stall_rest:manage", horse),
                await delegation.holds_for_horse(mdb, {"id": "mgr_other", "role": "barn_manager", "barn_id": BARN},
                                                 "stall_rest:everything", horse))
    assert _core(db, call) == (False, False)


class _Unanswering:
    """A store whose every read fails."""
    def __getitem__(self, name):
        return self

    def __getattr__(self, name):
        raise RuntimeError("the store cannot answer")


def test_a_store_that_cannot_answer_refuses_a_delegate_with_503_and_reads_nothing_for_a_role_holder(reach):
    import asyncio
    from fastapi import HTTPException
    from core import delegation
    horse = {"id": "h_open", "barn_id": BARN}
    asyncio.run(delegation.require_for_horse(_Unanswering(), {"id": "mgr_other", "role": "barn_manager", "barn_id": BARN},
                                             "stall_rest:manage", horse))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(delegation.require_for_horse(_Unanswering(), {"id": "groom_d", "role": "groom", "barn_id": BARN,
                                                                  "delegated_capabilities": ["stall_rest:manage"]},
                                                 "stall_rest:manage", horse))
    assert refused.value.status_code == 503 and refused.value.detail == delegation.REACH_UNCHECKED


def test_with_the_switch_off_the_check_reads_nothing(monkeypatch):
    import asyncio
    from core import delegation
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    asyncio.run(delegation.require_for_horse(_Unanswering(), {"id": "groom_d", "role": "groom", "barn_id": BARN},
                                             "stall_rest:manage", {"id": "h_open", "barn_id": BARN}))
