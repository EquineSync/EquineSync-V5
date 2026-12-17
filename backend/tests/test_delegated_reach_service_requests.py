"""#1780, the service-request family (the lead on #1700, 17 Dec 2026, 7805253041): delegated authority reaches no
further than the delegator's own, for approving and declining a service request.

With ``IDENTITY_FEATURES=delegated_reach``, a decision on a request about a horse needs that action's own capability
(``service_request:approve`` or ``service_request:decline``) for that horse (``core.delegation.holds_for_horse``):
by the decider's own role, or from a delegator who holds it for that horse now, their own delegators followed. That holds for
the REST routes, for the editor's decision commands, and for reading and retrying an arena decision's notice, which go
by the capability of the decision that was saved. A reach refusal is ``require``'s 403, before the request's status is
read: the request is still on the delegate's list.

The decider's own removal (FD-27) stays as #1787 made it, switch on or off: an id that does not exist (404; the editor
409), checked first, so a removed person never gets the 403. A horse the decider owns is never fenced from them through
a delegator's removal (FD-28). A request that names no horse is never refused by reach. With the switch off, nothing
changes.

Live with no switch, and not about delegation: the editor asks for the action's own capability, in each command's
preflight, before it looks or claims. Before, it asked for decline whichever action was sent, so an approve-only holder
could not approve through it, and a decline-only holder's approve was claimed and then refused by the route, leaving a
receipt held. The editor's source, drafts and receipts admit either decision, so a receipt stays readable to its maker.

Real app and MongoDB, with synthetic people, horses and requests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_sr_reach"
USERS = {"owner_f": "horse_owner", "mgr_removed": "barn_manager", "mgr_other": "barn_manager",
         "tr_demoted": "trainer", "groom_d": "groom", "groom_mid": "groom", "groom_removed": "groom",
         "groom_owner": "groom", "groom_a": "groom", "groom_dl": "groom", "rider_r": "rider"}
APPROVE, DECLINE = "service_request:approve", "service_request:decline"
WORDS = {"approve": "Insufficient role to approve service requests",
         "decline": "Insufficient role to decline service requests"}   # core.permissions.require's, word for word
NOT_FOUND = (404, "Service request not found")
NO_LONGER = {"code": "editor_command_rejected", "message": "This request is no longer pending"}


def refused_in_editor(action):   # the editor wraps every refusal it answers; the words are require's
    return {"code": "editor_command_rejected", "message": WORDS[action]}
DECIDED = {"approve": "approved", "decline": "declined"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Request Reach Barn", "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_many([
        {"id": "h_fenced", "barn_id": BARN, "name": "Fenced", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["mgr_removed", "groom_removed"]},
        {"id": "h_open", "barn_id": BARN, "name": "Open", "status": "active", "owner_user_id": "owner_f"},
        {"id": "h_own", "barn_id": BARN, "name": "Own", "status": "active", "owner_user_id": "groom_owner",
         "removed_custodian_user_ids": ["mgr_removed"]}])
    now = datetime.now(timezone.utc).isoformat()

    def request(rid, horse, kind="farrier", **extra):
        row = {"id": rid, "barn_id": BARN, "type": kind, "details": "Shoes", "requested_by": "rider_r",
               "requester_name": "Rider_R", "status": "pending", "created_at": now, **extra}
        if horse:
            row.update(horse_id=horse, horse_name=horse)
        return row
    db.service_requests.insert_many([
        request("sr_fenced", "h_fenced"), request("sr_fenced2", "h_fenced"), request("sr_open", "h_open"),
        request("sr_open2", "h_open"), request("sr_own", "h_own"), request("sr_own2", "h_own"),
        request("sr_gone", "h_gone"), request("sr_no_horse2", None),
        request("sr_no_horse", None, "arena_use", arena_name="Indoor", requested_date="2026-12-03",
                requested_time="08:00", rental_duration="60"),
        request("sr_arena", "h_fenced", "arena_use", arena_name="Indoor", requested_date="2026-12-02",
                requested_time="09:00", rental_duration="60")])
    return db


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps=(APPROVE, DECLINE), *, status="active"):
    """A delegation as core/delegation.grant stores it, live for a day either side of now."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": f"dlg_{frm}_{to}", "barn_id": BARN, "status": status, "from_user_id": frm, "from_role": USERS[frm],
        "to_user_id": to, "to_role": USERS[to], "capabilities": list(caps), "reason": "Away at a show",
        "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat(),
        "created_at": now.isoformat()})


def rest(client, user, rid, action):
    return client.post(f"/api/service-requests/{rid}/{action}", headers=h(user), json={})


def editor(client, user, rid, action, n=1, adapter="service_decision_portal"):
    source = client.get(f"/api/editor-sources/{adapter}", headers=h(user), params={"subject_id": BARN})
    assert source.status_code == 200, source.text
    return client.post(f"/api/editor-commands/{adapter}/{action}", headers=h(user), json={
        "request_id": f"srreach-{rid}-{action}-{n:04d}", "base_version": source.json()["source_version"],
        "context": {"subject_id": BARN, "source_version": "everyday-editor:v1"},
        "data": {"target_id": rid, "reason": ""}})


def answer(response):
    return response.status_code, response.json().get("detail")


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def status(db, rid):
    return db.service_requests.find_one({"id": rid})["status"]


# ---------------- a delegator removed from the horse ----------------

@pytest.mark.parametrize("action", ["approve", "decline"])
def test_a_delegate_whose_only_delegator_was_removed_is_refused_on_that_horse_by_route_and_editor(client, db, reach,
                                                                                                   action):
    delegate(db, "mgr_removed", "groom_d")
    assert answer(rest(client, "groom_d", "sr_fenced", action)) == (403, WORDS[action])
    assert answer(editor(client, "groom_d", "sr_fenced2", action)) == (403, refused_in_editor(action))
    assert (status(db, "sr_fenced"), status(db, "sr_fenced2")) == ("pending", "pending")
    assert ok(rest(client, "groom_d", "sr_open", action))["status"] == DECIDED[action]   # the manager reaches it


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_a_reach_refusal_comes_before_the_status_is_read(client, db, reach, action):
    db.service_requests.update_many({"id": {"$in": ["sr_fenced", "sr_fenced2"]}}, {"$set": {"status": "approved"}})
    delegate(db, "mgr_removed", "groom_d")
    assert answer(rest(client, "groom_d", "sr_fenced", action)) == (403, WORDS[action])   # not "already approved"
    for adapter in ("service_decision_portal", "service_decision_notice"):   # not "no longer pending"
        refused = editor(client, "groom_d", "sr_fenced2", action, adapter=adapter)
        assert answer(refused) == (403, refused_in_editor(action)), adapter


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_a_second_delegator_who_still_qualifies_authorizes(client, db, reach, action):
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_d", caps=("service_request:" + action,))
    assert ok(rest(client, "groom_d", "sr_fenced", action))["status"] == DECIDED[action]
    assert editor(client, "groom_d", "sr_fenced2", action).status_code == 200
    assert status(db, "sr_fenced2") == DECIDED[action]


# ---------------- a delegator demoted, and delegators of delegators ----------------

def test_a_delegator_demoted_but_still_current_passes_on_nothing(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})
    assert answer(rest(client, "groom_d", "sr_open", "approve")) == (403, WORDS["approve"])
    assert status(db, "sr_open") == "pending"
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "trainer"}})   # restored: it passes on again
    assert ok(rest(client, "groom_d", "sr_open", "approve"))["status"] == "approved"


def test_a_delegator_who_holds_it_by_delegation_is_followed(client, db, reach):
    delegate(db, "mgr_other", "groom_mid")
    delegate(db, "groom_mid", "groom_d")
    assert ok(rest(client, "groom_d", "sr_fenced", "decline"))["status"] == "declined"
    db.horses.update_one({"id": "h_open"}, {"$set": {"removed_custodian_user_ids": ["mgr_other"]}})
    assert answer(rest(client, "groom_d", "sr_open", "approve")) == (403, WORDS["approve"])   # the source was removed


# ---------------- the decider's own role, and their own removal ----------------

def test_a_decider_who_holds_it_by_their_own_role_is_not_asked(client, db, reach):
    delegate(db, "mgr_removed", "mgr_other")   # a delegation they don't need
    assert ok(rest(client, "mgr_other", "sr_fenced", "approve"))["status"] == "approved"


def test_the_deciders_own_removal_stays_an_id_that_does_not_exist_and_comes_first(client, db, reach):
    delegate(db, "mgr_removed", "groom_removed")   # removed themselves, and so is their delegator
    for user in ("mgr_removed", "groom_removed"):
        for action in ("approve", "decline"):
            assert answer(rest(client, user, "sr_fenced", action)) == NOT_FOUND, (user, action)
            assert answer(editor(client, user, "sr_fenced", action)) == (409, NO_LONGER), (user, action)
    assert status(db, "sr_fenced") == "pending"


# ---------------- FD-28: a horse the decider owns ----------------

def test_a_delegate_who_owns_the_horse_decides_on_it_but_not_on_one_beside_it(client, db, reach):
    delegate(db, "mgr_removed", "groom_owner")   # mgr_removed was removed from both horses
    assert ok(rest(client, "groom_owner", "sr_own", "approve"))["status"] == "approved"
    assert editor(client, "groom_owner", "sr_own2", "decline").status_code == 200
    assert status(db, "sr_own2") == "declined"
    assert answer(rest(client, "groom_owner", "sr_fenced", "approve")) == (403, WORDS["approve"])


# ---------------- each action by its own capability (live, no switch) ----------------

@pytest.mark.parametrize("held,allowed,refused", [(APPROVE, "approve", "decline"), (DECLINE, "decline", "approve")])
def test_a_holder_of_one_action_takes_that_action_and_only_that_one_by_route_and_editor(client, db, held, allowed,
                                                                                        refused):
    holder = "groom_a" if held == APPROVE else "groom_dl"
    delegate(db, "mgr_other", holder, caps=(held,))
    assert ok(rest(client, holder, "sr_open", allowed))["status"] == DECIDED[allowed]
    done = editor(client, holder, "sr_open2", allowed)
    assert done.status_code == 200, done.text
    assert status(db, "sr_open2") == DECIDED[allowed]
    assert answer(rest(client, holder, "sr_fenced", refused)) == (403, WORDS[refused])
    assert answer(editor(client, holder, "sr_fenced2", refused)) == (403, refused_in_editor(refused))
    assert (status(db, "sr_fenced"), status(db, "sr_fenced2")) == ("pending", "pending")
    # refused before anything is claimed, so no receipt is left held
    held = {"request_id": f"srreach-sr_fenced2-{refused}-0001"}
    assert db.registered_editor_command_receipts.count_documents(held) == 0


def test_a_decision_receipt_still_reads_for_its_maker_who_now_holds_only_the_other_decision(client, db):
    """The command asks for its own action before it looks; its receipt is read under the editor's own authorize, which
    admits either decision. So a receipt someone made stays readable to them, and one left held can be cleared."""
    delegate(db, "mgr_other", "groom_a", caps=(APPROVE,))
    assert editor(client, "groom_a", "sr_open", "approve").status_code == 200
    db.delegations.update_one({"id": "dlg_mgr_other_groom_a"}, {"$set": {"capabilities": [DECLINE]}})
    read = client.get("/api/editor-commands/service_decision_portal/approve/srreach-sr_open-approve-0001",
                      headers=h("groom_a"))
    assert read.status_code == 200, read.text
    assert read.json()["state"] == "completed" and read.json()["result"]["status"] == "approved"


# ---------------- an arena decision's notice ----------------

@pytest.mark.parametrize("action", ["approve", "decline"])
def test_reading_and_retrying_a_notice_go_by_the_capability_of_the_saved_decision(client, db, reach, monkeypatch,
                                                                                   action):
    from core import in_app_notices
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    monkeypatch.setattr(in_app_notices, "_in_effect", lambda: False)
    delegate(db, "mgr_removed", "groom_d")
    delegate(db, "mgr_other", "groom_mid", caps=("service_request:" + action,))   # this action only
    delegate(db, "groom_mid", "groom_d", caps=("service_request:" + action,))
    made = editor(client, "groom_d", "sr_arena", action)
    assert made.status_code == 200, made.text
    notice = f"/api/arena-decision-notices/service_decision_portal/{action}/srreach-sr_arena-{action}-0001"
    assert client.get(notice, headers=h("groom_d")).status_code == 200
    db.delegations.update_one({"id": "dlg_groom_mid_groom_d"}, {"$set": {"status": "revoked"}})
    assert answer(client.get(notice, headers=h("groom_d"))) == (403, WORDS[action])
    assert answer(client.post(notice + "/retry", headers=h("groom_d"))) == (403, WORDS[action])


def test_a_notice_for_a_decision_that_is_not_an_arena_one_is_not_found_whatever_the_reach(client, db, reach,
                                                                                         monkeypatch):
    from core import in_app_notices
    monkeypatch.setenv("FACILITY_FEATURES", "arena_notices")
    monkeypatch.setattr(in_app_notices, "_in_effect", lambda: False)
    delegate(db, "mgr_other", "groom_mid")
    delegate(db, "groom_mid", "groom_d")
    assert editor(client, "groom_d", "sr_fenced", "approve").status_code == 200   # a farrier request, not arena
    notice = "/api/arena-decision-notices/service_decision_portal/approve/srreach-sr_fenced-approve-0001"
    assert answer(client.get(notice, headers=h("groom_d"))) == (404, "Decision not found")
    db.delegations.update_one({"id": "dlg_groom_mid_groom_d"}, {"$set": {"status": "revoked"}})
    delegate(db, "mgr_removed", "groom_d")   # still holds approve, but not for this horse
    assert answer(client.get(notice, headers=h("groom_d"))) == (404, "Decision not found")


# ---------------- a horse the store can't read, or no longer on file ----------------

def test_a_horse_the_store_cannot_read_is_the_familys_503_and_nothing_is_decided(client, db, reach, monkeypatch):
    from core import delegation, horse_ledger_grants
    monkeypatch.setattr(horse_ledger_grants, "FENCE_FIELDS", {"removed_custodian_user_ids": {"$unknown": 1}})
    delegate(db, "mgr_other", "groom_d")
    assert answer(rest(client, "groom_d", "sr_fenced", "approve")) == (503, delegation.REACH_UNCHECKED)
    assert status(db, "sr_fenced") == "pending"


def test_a_request_whose_horse_is_no_longer_on_file_is_asked_as_a_horse_that_fences_nobody(client, db, reach):
    delegate(db, "mgr_removed", "groom_d")   # removed from h_fenced only; h_gone has no record to remove anyone
    assert ok(rest(client, "groom_d", "sr_gone", "approve"))["status"] == "approved"


# ---------------- a request that names no horse ----------------

def test_a_request_naming_no_horse_is_never_refused_by_reach(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    db.users.update_one({"id": "tr_demoted"}, {"$set": {"role": "groom"}})   # passes on nothing for any horse
    assert answer(rest(client, "groom_d", "sr_open", "decline")) == (403, WORDS["decline"])
    assert ok(rest(client, "groom_d", "sr_no_horse", "decline"))["status"] == "declined"
    assert editor(client, "groom_d", "sr_no_horse2", "approve").status_code == 200
    assert status(db, "sr_no_horse2") == "approved"


# ---------------- the switch off ----------------

def test_with_the_switch_off_a_delegate_of_a_removed_manager_decides_as_before(client, db, monkeypatch):
    from core import delegation
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    asked, real = [], delegation.require_for_horse

    async def counted(*args, **kwargs):
        asked.append(args[2])
        return await real(*args, **kwargs)
    monkeypatch.setattr(delegation, "require_for_horse", counted)
    delegate(db, "mgr_removed", "groom_d")
    assert ok(rest(client, "groom_d", "sr_fenced", "approve"))["status"] == "approved"
    assert editor(client, "groom_d", "sr_fenced2", "decline").status_code == 200
    assert answer(rest(client, "mgr_removed", "sr_open", "approve"))[0] == 200   # their own fence: only h_fenced
    assert asked == []   # the reach check is never asked, so nothing is read for it
