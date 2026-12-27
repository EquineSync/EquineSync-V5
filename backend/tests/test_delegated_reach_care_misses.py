"""#1780, the second family (the acting lead's decision of 7 Dec on #1780): delegated authority reaches no further than
the delegator's own, for acknowledging missed care.

With ``IDENTITY_FEATURES=delegated_reach``, acknowledging a missed-care record needs ``care:acknowledge_miss`` for
every horse the record names. That holds for the route and for the care editor (its source, its command, its saved
receipt and its private recovery drafts). The actor holds it for a horse by their own role, or by a live delegation
whose delegator holds it for that horse now (``core.delegation.holds_for_horse``, the first family's check).

A delegator the horse's owner removed (FD-27) passes on nothing for that horse, and a miss naming it is one their
delegate cannot acknowledge, as the delegator can't. So does a delegator now in a role without the capability. Another
delegator who does qualify still authorizes, and so does the actor's own role. The actor's own removal stays a 404,
the list of misses is unchanged, and the delegation itself is left as it was. With the switch off, nothing changes.

Real app and MongoDB, with synthetic people, horses and misses."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_miss_reach"
USERS = {"owner_f": "horse_owner", "mgr_removed": "barn_manager", "mgr_other": "barn_manager",
         "tr_demoted": "trainer", "tr_direct": "trainer", "groom_d": "groom", "groom_removed": "groom"}
ACK = {"reason": "Feed room locked", "action_taken": "Fed at 7:40"}
REFUSED = "Insufficient permissions"   # core.permissions.require's refusal for care:acknowledge_miss, word for word
MISSES = {"miss_open": ["h_open"], "miss_open_2": ["h_open"], "miss_fenced": ["h_fenced"],
          "miss_both": ["h_open", "h_fenced"], "miss_none": []}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": BARN, "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "groom_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_user_id": "owner_f"}])
    for miss_id, horses in MISSES.items():
        add_miss(db, miss_id, horses)
    return db


def add_miss(db, miss_id, horses):
    """A missed-care record as core.care_lifecycle.sweep_missed_care writes it."""
    now = datetime.now(timezone.utc)
    db.care_misses.insert_one({
        "id": miss_id, "barn_id": BARN, "tenant_id": "default", "task_id": f"task_{miss_id}",
        "task_title": "Evening feed", "category": "feeding", "horse_ids": list(horses),
        "scheduled_at": (now - timedelta(hours=3)).isoformat(), "window_end": (now - timedelta(hours=2)).isoformat(),
        "assignee_user_id": None, "missed_at": (now - timedelta(hours=1)).isoformat(), "acknowledged_at": None})


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps=("care:acknowledge_miss",), *, did=None):
    """A live delegation as core/delegation.grant stores it."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": did or f"dlg_{frm}_{to}", "barn_id": BARN, "status": "active", "from_user_id": frm,
        "from_role": USERS.get(frm), "to_user_id": to, "to_role": USERS.get(to), "capabilities": list(caps),
        "reason": "Away at a show", "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=24)).isoformat(), "created_at": now.isoformat()})


def ack(client, miss_id, uid, body=None):
    return client.post(f"/api/care/missed/{miss_id}/acknowledge", headers=h(uid), json=body or ACK)


def acknowledged(db, miss_id):
    return db.care_misses.find_one({"id": miss_id}, {"_id": 0})["acknowledged_at"] is not None


# ---------------- the route ----------------

def test_a_delegate_of_a_removed_manager_acknowledges_no_miss_on_that_horse_but_still_on_others(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    before = db.care_misses.find_one({"id": "miss_fenced"}, {"_id": 0})
    refused = ack(client, "miss_fenced", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert db.care_misses.find_one({"id": "miss_fenced"}, {"_id": 0}) == before
    assert ack(client, "miss_open", "groom_d").status_code == 200   # the manager still reaches this horse
    assert acknowledged(db, "miss_open")


def test_a_miss_naming_several_horses_needs_the_reach_for_every_one(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    refused = ack(client, "miss_both", "groom_d")   # the manager reaches one of its horses, not the other
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert not acknowledged(db, "miss_both")
    # The manager themselves can't see it: the route's own fence leaves out a miss naming a horse they were removed from.
    assert ack(client, "miss_both", "mgr_removed").status_code == 404


@pytest.mark.parametrize("unreached", ["h_fenced", "h_open"])
def test_a_miss_is_refused_whichever_of_its_horses_the_delegator_does_not_reach(client, db, reach, unreached):
    if unreached == "h_open":   # mgr_other reaches h_fenced, and the owner removed them from h_open
        db.horses.update_one({"id": "h_open"}, {"$set": {"removed_custodian_user_ids": ["mgr_other"]}})
        delegate(db, "mgr_other", "groom_d")
    else:
        delegate(db, "mgr_removed", "groom_d")
    refused = ack(client, "miss_both", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert not acknowledged(db, "miss_both")


def test_another_current_delegator_who_reaches_every_horse_still_authorizes(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_d")
    assert ack(client, "miss_both", "groom_d").status_code == 200
    assert ack(client, "miss_fenced", "groom_d").status_code == 200


def test_the_reach_for_each_horse_may_come_from_a_different_delegator(client, db, reach):
    # Each horse is judged on its own: one delegator reaching h_open and another reaching h_fenced cover the miss.
    db.horses.update_one({"id": "h_open"}, {"$set": {"removed_custodian_user_ids": ["mgr_other"]}})
    delegate(db, "mgr_removed", "groom_d")   # reaches h_open, not h_fenced
    delegate(db, "mgr_other", "groom_d")     # reaches h_fenced, not h_open
    assert ack(client, "miss_both", "groom_d").status_code == 200


def test_the_actors_own_role_is_not_fenced_by_a_removed_delegator(client, db, reach):
    delegate(db, "mgr_removed", "tr_direct")
    assert ack(client, "miss_both", "tr_direct").status_code == 200


def test_the_actors_own_removal_stays_a_404_whoever_delegated(client, db, reach):
    delegate(db, "mgr_other", "groom_removed")
    for uid in ("groom_removed", "mgr_removed"):
        for miss_id in ("miss_fenced", "miss_both"):
            refused = ack(client, miss_id, uid)
            assert refused.status_code == 404 and refused.json()["detail"] == "Missed-care record not found", refused.text
    assert not acknowledged(db, "miss_fenced") and not acknowledged(db, "miss_both")


def test_a_delegator_demoted_to_a_role_without_it_passes_on_nothing_while_it_is_absent(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    assert ack(client, "miss_open", "groom_d").status_code == 200
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    # Still a current member, so the session still carries the capability; the horse's check refuses it.
    me = client.get("/api/auth/me", headers=h("groom_d"))
    assert me.status_code == 200 and "care:acknowledge_miss" in me.json()["delegated_capabilities"], me.text
    refused = ack(client, "miss_open_2", "groom_d")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert not acknowledged(db, "miss_open_2")
    row = db.delegations.find_one({"id": "dlg_tr_demoted_groom_d"}, {"_id": 0})
    assert row["status"] == "active" and row["capabilities"] == ["care:acknowledge_miss"]   # the grant is kept
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})
    assert ack(client, "miss_open_2", "groom_d").status_code == 200   # the authority is back, and so is the grant's


def test_the_owner_exemption_holds_for_the_delegator(client, db, reach):
    # A co-owner on the horse's removed list is not fenced (FD-27 never reaches an owner).
    db.horses.insert_one({"id": "h_co", "barn_id": BARN, "name": "Co", "status": "active", "owner_user_id": "owner_f",
                          "secondary_owner_ids": ["tr_direct"], "removed_custodian_user_ids": ["tr_direct"]})
    add_miss(db, "miss_co", ["h_co"])
    delegate(db, "tr_direct", "groom_d")
    assert ack(client, "miss_co", "groom_d").status_code == 200


def test_a_miss_naming_no_horse_or_a_horse_no_longer_on_file_is_not_fenced(client, db, reach):
    # Removal is from a horse: a miss naming none, or naming a horse no longer on file, fences nobody, so the removed
    # manager reaches it, and so does their delegate.
    add_miss(db, "miss_gone", ["h_gone"])
    delegate(db, "mgr_removed", "groom_d")
    assert ack(client, "miss_none", "groom_d").status_code == 200
    assert ack(client, "miss_gone", "groom_d").status_code == 200


def test_a_miss_naming_no_horse_still_needs_a_delegator_who_holds_it_now(client, db, reach):
    # No horse to fence, but the delegator's authority is still checked: one demoted passes on nothing, for a miss
    # naming no horse as for one naming a horse no longer on file.
    add_miss(db, "miss_gone", ["h_gone"])
    delegate(db, "tr_demoted", "groom_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    for miss_id in ("miss_none", "miss_gone"):
        refused = ack(client, miss_id, "groom_d")
        assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
        assert not acknowledged(db, miss_id)
    refused = _source(client, "miss_none", "groom_d")
    assert refused.status_code == 403, refused.text
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})
    assert ack(client, "miss_none", "groom_d").status_code == 200


def test_the_reach_refusal_comes_before_the_already_acknowledged_and_the_wording_checks(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    refused = ack(client, "miss_fenced", "groom_d", {"reason": " ", "action_taken": ""})
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert ack(client, "miss_fenced", "mgr_other").status_code == 200
    refused = ack(client, "miss_fenced", "groom_d")   # acknowledged already: the refusal still comes first
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text
    assert db.care_misses.find_one({"id": "miss_fenced"})["acknowledged_by_user_id"] == "mgr_other"


def test_the_list_of_misses_is_unchanged(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    listed = client.get("/api/care/missed", headers=h("groom_d"))
    assert listed.status_code == 200, listed.text
    assert sorted(m["id"] for m in listed.json()["misses"]) == sorted(MISSES)


def test_with_the_switch_off_nothing_changes(client, db, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    delegate(db, "mgr_removed", "groom_d")
    assert ack(client, "miss_fenced", "groom_d").status_code == 200
    source = _source(client, "miss_both", "groom_d")
    assert source.status_code == 200, source.text
    done = _command(client, "miss_both", "groom_d", "miss-off-1", source.json()["source_version"])
    assert done.status_code == 200, done.text
    receipt = client.get("/api/editor-commands/care_editor_miss/acknowledge/miss-off-1", headers=h("groom_d"))
    assert receipt.status_code == 200, receipt.text


# ---------------- the care editor ----------------

def _source(client, miss_id, uid):
    return client.get("/api/editor-sources/care_editor_miss", headers=h(uid), params={"subject_id": miss_id})


def _command(client, miss_id, uid, rid, base, data=None):
    from core.recovery_care_editors import SOURCE_VERSION
    return client.post("/api/editor-commands/care_editor_miss/acknowledge", headers=h(uid), json={
        "request_id": rid, "context": {"subject_id": miss_id, "record_id": None, "source_version": SOURCE_VERSION},
        "base_version": base, "data": data or ACK})


def test_the_care_editor_opens_no_source_or_command_for_a_miss_the_delegator_does_not_reach(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    for miss_id in ("miss_fenced", "miss_both"):
        refused = _source(client, miss_id, "groom_d")
        assert refused.status_code == 403 and "Fenced" not in refused.text, refused.text
        base = _source(client, miss_id, "mgr_other").json()["source_version"]
        refused = _command(client, miss_id, "groom_d", f"miss-{miss_id}-1", base)
        assert refused.status_code == 403 and refused.json()["detail"] == {"code": "editor_command_rejected", "message": REFUSED}, refused.text
        assert not acknowledged(db, miss_id)
    assert _source(client, "miss_open", "groom_d").status_code == 200


def test_the_care_editor_still_acknowledges_for_a_delegate_whose_delegator_reaches_every_horse(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    base = _source(client, "miss_open", "groom_d").json()["source_version"]
    done = _command(client, "miss_open", "groom_d", "miss-open-2", base)
    assert done.status_code == 200, done.text
    assert acknowledged(db, "miss_open")


def test_a_saved_acknowledgement_receipt_is_refused_once_the_delegators_reach_ends(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")
    base = _source(client, "miss_open", "groom_d").json()["source_version"]
    assert _command(client, "miss_open", "groom_d", "miss-open-3", base).status_code == 200
    path = "/api/editor-commands/care_editor_miss/acknowledge/miss-open-3"
    assert client.get(path, headers=h("groom_d")).status_code == 200
    db.users.update_one({"id": "mgr_removed"}, {"$set": {"role": "groom"}})   # demoted: their reach ends
    refused = client.get(path, headers=h("groom_d"))
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text


@pytest.fixture
def recovery(monkeypatch):
    import json
    from core import input_recovery
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "test-v1")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"test-v1": input_recovery.b64(bytes(range(32)))}))
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", "test-only-not-production-authority")


def test_a_private_acknowledgement_draft_is_neither_opened_nor_read_for_a_miss_the_delegator_does_not_reach(
        client, db, reach, recovery):
    from core.recovery_care_editors import SOURCE_VERSION
    delegate(db, "tr_demoted", "groom_d")
    context = {"adapter": "care_editor_miss", "record_id": None, "source_version": SOURCE_VERSION}
    opened = client.post("/api/recovery-drafts/open", headers=h("groom_d"), json={**context, "subject_id": "miss_both"})
    assert opened.status_code == 200, opened.text
    draft = {**context, "subject_id": "miss_both", "draft_id": opened.json()["draft_id"]}
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})   # demoted: their reach ends
    refused = client.post("/api/recovery-drafts/open", headers=h("groom_d"), json={**context, "subject_id": "miss_open"})
    assert refused.status_code == 403, refused.text
    reopened = client.post("/api/recovery-drafts/open", headers=h("groom_d"), json=draft)
    assert reopened.status_code == 403, reopened.text
    read = client.get(f"/api/recovery-drafts/{draft['draft_id']}", headers=h("groom_d"))
    assert read.status_code == 403, read.text


def test_a_store_that_cannot_answer_refuses_the_route_and_the_editor_with_503_and_writes_nothing(
        client, db, reach, monkeypatch):
    from core import delegation
    delegate(db, "mgr_other", "groom_d")
    base = _source(client, "miss_both", "groom_d").json()["source_version"]

    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering)
    words = delegation.REACH_UNCHECKED_HORSES
    for refused, detail in ((ack(client, "miss_both", "groom_d"), words),
                            (_command(client, "miss_both", "groom_d", "miss-503", base),
                             {"code": "editor_command_rejected", "message": words})):
        assert refused.status_code == 503 and refused.json()["detail"] == detail, refused.text
    assert not acknowledged(db, "miss_both")
    assert db.registered_editor_command_receipts.count_documents({}) == 0   # the editor claimed nothing either


def test_each_horse_the_miss_names_is_checked_once(client, db, reach, monkeypatch):
    from core import delegation
    original = delegation.holds_for_horse
    calls = []

    async def counted(db_, person, capability, horse):
        calls.append(horse.get("id"))
        return await original(db_, person, capability, horse)
    monkeypatch.setattr(delegation, "holds_for_horse", counted)
    assert ack(client, "miss_both", "mgr_other").status_code == 200
    assert sorted(calls) == ["h_fenced", "h_open"]   # each horse the miss names, once


def test_horses_no_one_was_removed_from_are_answered_together(client, db, reach, monkeypatch):
    from core import delegation
    many = [f"h_many_{i:02d}" for i in range(30)]   # a barn-wide feed task names every horse
    db.horses.insert_many([{"id": i, "barn_id": BARN, "name": i, "status": "active", "owner_user_id": "owner_f"}
                           for i in many])
    add_miss(db, "miss_many", [*many, "h_fenced", "h_fenced"])
    delegate(db, "mgr_other", "groom_d")
    original = delegation.holds_for_horse
    calls = []

    async def counted(db_, person, capability, horse):
        calls.append(horse.get("id"))
        return await original(db_, person, capability, horse)
    monkeypatch.setattr(delegation, "holds_for_horse", counted)
    assert ack(client, "miss_many", "groom_d").status_code == 200
    # One answer for the thirty horses nobody was removed from, and one for h_fenced, named twice.
    assert len(calls) == 2 and calls.count("h_fenced") == 1, calls


# ---------------- the shared check, for a record naming several horses ----------------

class _Unanswering:
    """A store whose every read fails."""
    def __getitem__(self, name):
        return self

    def __getattr__(self, name):
        raise RuntimeError("the store cannot answer")


DELEGATE = {"id": "groom_d", "role": "groom", "barn_id": BARN, "delegated_capabilities": ["care:acknowledge_miss"]}


@pytest.mark.parametrize("horse_ids,detail", [
    (["h_open"], "REACH_UNCHECKED"),
    (["h_open", "h_fenced"], "REACH_UNCHECKED_HORSES"),
    ([], "AUTHORITY_UNCHECKED"),
], ids=["one-horse", "several-horses", "no-horse"])
def test_a_store_that_cannot_answer_refuses_with_503_and_says_what_could_not_be_checked(reach, horse_ids, detail):
    import asyncio
    from fastapi import HTTPException
    from core import delegation
    with pytest.raises(HTTPException) as refused:
        asyncio.run(delegation.require_for_horse_ids(_Unanswering(), DELEGATE, "care:acknowledge_miss", horse_ids))
    assert refused.value.status_code == 503 and refused.value.detail == getattr(delegation, detail)


def test_with_the_switch_off_the_check_reads_nothing(monkeypatch):
    import asyncio
    from core import delegation
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    for horse_ids in (["h_open", "h_fenced"], []):
        asyncio.run(delegation.require_for_horse_ids(_Unanswering(), DELEGATE, "care:acknowledge_miss", horse_ids))
