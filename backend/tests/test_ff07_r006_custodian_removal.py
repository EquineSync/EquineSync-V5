"""FF-07-R006: owner-approved custodian removal with an impact preview, an
effect time, a hold for stale requests, guarded writes, and the choice to end
the access the removed custodian gave.

- GET .../custodian-removals/{id}/impact shows, before approval, the
  target's current custody, whether the request is stale, the effect (on
  approval; forward access ends; nothing authored or owed is removed), the
  grants the target issued on this horse, their open tasks for it, and the
  trainer hand-over. Read only.
- Approval records effective_at; a request whose target no longer holds the
  custody it named is refused (409 removal_stale_rereview) and nothing moves;
  approve and cancel write only while the request is still open as read.
- Approval may end listed grants the target issued; anything else is refused
  (422) before anything moves; the ended grantees are told.
- The panel names people from custodian_candidates instead of raw ids.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402

_quiet_audit = fd27._quiet_audit


def _requested(db, target="trainer-1", by=fd27.OWNER):
    r = fd27._removal(db, by, target_user_id=target, reason="Moving to a dressage program")
    assert r.status_code == 200, r.text
    return r.json()["removal"]


def _impact(db, rid, by=fd27.OWNER):
    return fd27._client(db, by).get(f"/api/horses/h-bella/custodian-removals/{rid}/impact")


def _approve(db, rid, by=fd27.OWNER, **body):
    return fd27._client(db, by).post(f"/api/horses/h-bella/custodian-removals/{rid}/approve",
                                     json={"successor_user_id": "trainer-2", **body})


def test_the_impact_shows_what_approval_would_do_and_writes_nothing():
    db = fd27._db()
    issued = fd27._grant(db, fd27.TRAINER, user_id="vet-1").json()["grant"]["id"]
    db.tasks.rows += [
        {"id": "t-open", "linked_horse_ids": ["h-bella"], "assignee_user_id": "trainer-1", "status": "pending",
         "title": "Lunge", "scheduled_at": "2026-11-03T09:00:00+00:00"},
        {"id": "t-done", "linked_horse_ids": ["h-bella"], "assignee_user_id": "trainer-1", "status": "completed"},
        {"id": "t-other", "linked_horse_ids": ["h-duke"], "assignee_user_id": "trainer-1", "status": "pending"}]
    row = _requested(db)
    db.written.clear()
    r = _impact(db, row["id"])
    assert r.status_code == 200, r.text
    impact = r.json()
    assert impact["target"]["current_role"] == "trainer" and impact["stale"] is False
    assert "On approval" in impact["effect"] and "nothing they authored" in impact["effect"]
    assert [g["id"] for g in impact["issued_grants"]] == [issued]
    assert impact["issued_grants"][0]["grantee"]["full_name"] == "Vic"
    assert [t["id"] for t in impact["open_tasks"]] == ["t-open"] and impact["open_tasks_note"]
    assert impact["trainer_handover"]
    assert db.written == set()
    # The owner and the person who opened it may look; nobody else.
    assert _impact(db, row["id"], by=fd27.GROOM).status_code == 403
    assert _impact(db, row["id"], by=fd27.TRAINER_2).status_code == 403


def test_approval_records_its_effect_time_and_may_end_the_access_the_custodian_gave(_quiet_audit):
    db = fd27._db()
    issued = fd27._grant(db, fd27.TRAINER, user_id="vet-1").json()["grant"]["id"]
    kept = fd27._grant(db, fd27.TRAINER, user_id="farrier-1").json()["grant"]["id"]
    by_owner = fd27._grant(db, fd27.OWNER, user_id="sp-1").json()["grant"]["id"]
    row = _requested(db)
    # Only access this person gave on this horse can be ended with the approval.
    refused = _approve(db, row["id"], end_issued_grant_ids=[by_owner])
    assert refused.status_code == 422
    assert fd27._horse(db).get("removed_custodian_user_ids") in (None, [])
    assert next(r for r in db.custodian_removal_requests.rows if r["id"] == row["id"])["status"] == "pending_owner_approval"
    r = _approve(db, row["id"], end_issued_grant_ids=[issued])
    assert r.status_code == 200, r.text
    done = r.json()["removal"]
    assert done["status"] == "approved" and done["effective_at"] == done["approved_at"]
    assert done["ended_grant_ids"] == [issued]
    grants = {g["id"]: g for g in db.horse_access_grants.rows}
    assert grants[issued]["status"] == "revoked" and grants[issued]["revoke_reason"] == hlg.REMOVAL_GRANT_END_REASON
    assert grants[kept]["status"] == "active" and grants[by_owner]["status"] == "active"
    told = [n for n in db.notifications.rows if n["event_type"] == "ledger_grant.revoked"]
    assert [n["user_id"] for n in told] == ["vet-1"]
    approved = next(a for a in _quiet_audit if a["action"] == "custodian_removal.approved")
    assert approved["metadata"]["ended_grant_ids"] == [issued] and approved["metadata"]["effective_at"]


@pytest.mark.parametrize("change", ["trainer_replaced", "manager_left"])
def test_a_stale_request_is_held_and_nothing_moves(change):
    db = fd27._db()
    if change == "trainer_replaced":
        row = _requested(db)
        fd27._horse(db)["trainer_id"] = "trainer-2"       # already replaced by someone else
    else:
        row = _requested(db, target="mgr-1")
        next(u for u in db.users.rows if u["id"] == "mgr-1")["barn_id"] = "barn-9"   # left the barn
    impact = _impact(db, row["id"]).json()
    assert impact["stale"] is True and impact["stale_message"]
    before = dict(fd27._horse(db))
    r = _approve(db, row["id"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == hlg.STALE_CODE
    assert fd27._horse(db) == before
    assert next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])["status"] == "pending_owner_approval"
    # The owner may still cancel it.
    assert fd27._client(db, fd27.OWNER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel",
                                             json={}).status_code == 200


def test_approve_and_cancel_never_both_apply():
    db = fd27._db()
    row = _requested(db)
    stale_read = next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"]).copy()
    assert fd27._client(db, fd27.OWNER).post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel",
                                             json={}).status_code == 200
    horse = fd27._horse(db)
    successor = next(u for u in db.users.rows if u["id"] == "trainer-2")
    with pytest.raises(hlg.RemovalConflict):
        asyncio.run(hlg.approve_removal(db, row=stale_read, owner=fd27.OWNER, horse=horse, successor=successor))
    assert not fd27._horse(db).get("removed_custodian_user_ids")
    assert next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])["status"] == "cancelled"


def test_people_are_named_from_candidates_not_typed():
    db = fd27._db()
    listing = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()
    candidates = listing["custodian_candidates"]
    targets = {c["id"] for c in candidates["targets"]}
    assert {"trainer-1", "mgr-1", "admin-1"} <= targets and "trainer-2" not in targets and "groom-1" not in targets
    assert {"trainer-1", "trainer-2", "mgr-1"} <= {c["id"] for c in candidates["successors"]}
    fd27._horse(db)["removed_custodian_user_ids"] = ["mgr-1"]
    again = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()["custodian_candidates"]
    assert "mgr-1" not in {c["id"] for c in again["targets"]} | {c["id"] for c in again["successors"]}


def test_ending_a_pending_grant_inside_an_approval_never_carries_the_commands_completion(monkeypatch):
    """An email-only grant's revoke is final on its own; inside an approval
    it is one step, so it must not carry the command's completion proof."""
    db = fd27._db()
    pending = fd27._grant(db, fd27.TRAINER, user_id=None, email="new@clinic.test").json()["grant"]["id"]
    row = _requested(db)
    finals = []
    real = hlg.access_update

    async def watch(db_, collection, query, updates, *, final_result=None, **kw):
        finals.append((collection, final_result))
        return await real(db_, collection, query, updates, final_result=final_result, **kw)
    monkeypatch.setattr(hlg, "access_update", watch)
    assert _approve(db, row["id"], end_issued_grant_ids=[pending]).status_code == 200
    assert next(g for g in db.horse_access_grants.rows if g["id"] == pending)["status"] == "revoked"
    assert all(final is None for collection, final in finals if collection == hlg.COLLECTION)


def test_a_failure_after_the_claim_leaves_it_approving_and_approving_again_finishes_it(monkeypatch):
    db = fd27._db()
    issued = fd27._grant(db, fd27.TRAINER, user_id="vet-1").json()["grant"]["id"]
    row = _requested(db)
    real = hlg.revoke
    calls = {"n": 0}

    async def fail_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("store unavailable")
        return await real(*a, **k)
    monkeypatch.setattr(hlg, "revoke", fail_once)
    client = fd27._client(db, fd27.OWNER)
    with pytest.raises(RuntimeError):
        client.post(f"/api/horses/h-bella/custodian-removals/{row['id']}/approve",
                    json={"successor_user_id": "trainer-2", "end_issued_grant_ids": [issued]})
    stored = next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])
    assert stored["status"] == "approving" and stored["ended_grant_ids"] == [issued]
    # Cancel cannot undo a part-done approval; approving again finishes it as approved.
    assert client.post(f"/api/horses/h-bella/custodian-removals/{row['id']}/cancel", json={}).status_code == 409
    again = _approve(db, row["id"], successor_user_id="mgr-1")   # the stored successor wins
    assert again.status_code == 200, again.text
    done = again.json()["removal"]
    assert done["status"] == "approved" and done["successor_user_id"] == "trainer-2"
    assert fd27._horse(db)["removed_custodian_user_ids"] == ["trainer-1"] and fd27._horse(db)["trainer_id"] == "trainer-2"
    assert next(g for g in db.horse_access_grants.rows if g["id"] == issued)["status"] == "revoked"


@pytest.mark.parametrize("successor_change", ["other_barn", "removed", "ended"])
def test_care_passes_only_to_a_current_custodian_of_the_barn(successor_change):
    db = fd27._db()
    row = _requested(db)
    theo = next(u for u in db.users.rows if u["id"] == "trainer-2")
    if successor_change == "other_barn":
        theo["barn_id"] = "barn-9"
    elif successor_change == "removed":
        fd27._horse(db)["removed_custodian_user_ids"] = ["trainer-2"]
    else:
        theo["account_status"] = "deleted"
    assert _approve(db, row["id"]).status_code == 422
    assert next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])["status"] == "pending_owner_approval"
    if successor_change == "ended":
        assert "trainer-2" not in {c["id"] for c in fd27._client(db, fd27.OWNER).get(
            "/api/horses/h-bella/ledger-access").json()["custodian_candidates"]["successors"]}


def _guest_manager(db, *, role="barn_manager", status="active"):
    db.users.rows.append({"id": "guest-1", "email": "guest@example.test", "full_name": "Gale", "role": "groom", "barn_id": "barn-9",
                          "email_verified": True, "account_status": "active", "role_status": "active"})
    db.account_memberships.rows.append({"id": "am-guest", "user_id": "guest-1", "account_type": "facility", "barn_id": fd27._horse(db)["barn_id"],
                                        "membership_status": status, "role": role, "role_status": "active"})


def test_c89_a_manager_here_by_an_active_membership_can_take_over():
    db = fd27._db()
    _guest_manager(db)
    row = _requested(db)
    assert "guest-1" in {c["id"] for c in fd27._client(db, fd27.OWNER).get(
        "/api/horses/h-bella/ledger-access").json()["custodian_candidates"]["successors"]}
    approved = _approve(db, row["id"], successor_user_id="guest-1")
    assert approved.status_code == 200, approved.text
    done = next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])
    assert done["successor_user_id"] == "guest-1" and done["successor_role"] == "barn_manager"
    listing = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()
    shown = next(r for r in listing["custodian_removals"] if r["id"] == row["id"])
    assert shown["successor"]["role"] == "barn_manager"   # the role held here, never their home role


def test_c89_a_manager_by_membership_can_be_removed_in_turn():
    db = fd27._db()
    _guest_manager(db)
    targets = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()["custodian_candidates"]["targets"]
    assert "guest-1" in {t["id"] for t in targets}
    row = _requested(db, target="guest-1")
    assert row["target_role"] == "barn_manager"
    assert _approve(db, row["id"]).status_code == 200


def test_c89_a_part_done_approval_finishes_by_the_role_it_was_approved_under():
    db = fd27._db()
    _guest_manager(db)
    next(u for u in db.users.rows if u["id"] == "guest-1")["role"] = "trainer"   # a trainer at home, a manager here
    row = _requested(db)
    stored = next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])
    stored.update({"status": "approving", "successor_user_id": "guest-1", "successor_role": "barn_manager", "ended_grant_ids": []})
    assert _approve(db, row["id"]).status_code == 200
    assert fd27._horse(db).get("trainer_id") != "guest-1"   # a manager doesn't become the horse's trainer


@pytest.mark.parametrize("change", [{"role": "groom"}, {"status": "ended"}])
def test_c89_only_a_managers_active_membership_counts(change):
    db = fd27._db()
    _guest_manager(db, **change)
    row = _requested(db)
    assert _approve(db, row["id"], successor_user_id="guest-1").status_code == 422
    assert "guest-1" not in {c["id"] for c in fd27._client(db, fd27.OWNER).get(
        "/api/horses/h-bella/ledger-access").json()["custodian_candidates"]["successors"]}


def test_an_initiator_who_lost_their_place_cannot_read_the_impact():
    db = fd27._db()
    row = _requested(db, target="trainer-1", by=fd27.MANAGER)
    assert _impact(db, row["id"], by=fd27.MANAGER).status_code == 200
    fd27._horse(db)["removed_custodian_user_ids"] = ["mgr-1"]
    assert _impact(db, row["id"], by=fd27.MANAGER).status_code in (403, 404)


def test_a_part_done_approval_blocks_a_second_request_for_the_same_person():
    db = fd27._db()
    row = _requested(db, target="mgr-1")
    next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])["status"] = "approving"
    again = fd27._removal(db, fd27.OWNER, target_user_id="mgr-1", reason="Second attempt meanwhile")
    assert again.status_code == 409


def test_a_suspended_successor_cannot_take_custody():
    db = fd27._db()
    row = _requested(db)
    next(u for u in db.users.rows if u["id"] == "trainer-2")["account_status"] = "suspended"
    assert _approve(db, row["id"]).status_code == 422


def test_every_other_owner_is_told_any_one_approves_and_the_rest_learn_who(_quiet_audit):
    # Founder C98: any one co-owner decides, and the history names who.
    db = fd27._db()
    fd27._horse(db)["secondary_owner_ids"] = [fd27.BUYER["id"], fd27.DEP_OWNER["id"]]
    db.account_memberships.rows.append({"id": "am-buyer", "user_id": fd27.BUYER["id"], "account_type": "individual_owner",
                                        "barn_id": None, "membership_status": "active"})
    row = _requested(db, by=fd27.MANAGER)
    asked = {n["user_id"] for n in db.notifications.rows if n.get("event_type") == "custodian_removal.requested"}
    assert asked == {fd27.OWNER["id"], fd27.BUYER["id"], fd27.DEP_OWNER["id"]}
    r = _approve(db, row["id"], by=fd27.BUYER)
    assert r.status_code == 200, r.text
    done = r.json()["removal"]
    assert done["approved_by_user_id"] == fd27.BUYER["id"]
    assert fd27.BUYER["id"] in [h.get("actor_user_id") for h in done["history"]]
    told = {n["user_id"]: n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.approved"}
    assert fd27.BUYER["id"] not in told
    for uid in (fd27.OWNER["id"], fd27.DEP_OWNER["id"]):
        assert fd27.BUYER["full_name"] in told[uid]["summary"]


def test_an_owner_who_asks_is_not_told_their_own_request_but_a_co_owner_is(_quiet_audit):
    db = fd27._db()
    fd27._horse(db)["secondary_owner_ids"] = [fd27.DEP_OWNER["id"]]
    _requested(db, by=fd27.OWNER)
    asked = {n["user_id"] for n in db.notifications.rows if n.get("event_type") == "custodian_removal.requested"}
    assert asked == {fd27.DEP_OWNER["id"]}



def _listed_removal(db, rid):
    listing = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access")
    assert listing.status_code == 200, listing.text
    return listing, next(r for r in listing.json()["custodian_removals"] if r["id"] == rid)


def test_a_named_target_shows_the_role_held_here_never_their_home_role():
    """The lead, 15 Nov: Gale is a groom at barn-9 and a manager here by membership. The listing names her with the
    role the request records (target_role), never her home role, and nothing names barn-9."""
    db = fd27._db()
    _guest_manager(db)
    row = _requested(db, target="guest-1")
    listing, shown = _listed_removal(db, row["id"])
    assert shown["target"] == {"full_name": "Gale", "role": "barn_manager"}
    assert "groom" not in str(shown["target"]) and "barn-9" not in listing.text


def test_a_named_successor_shows_the_role_held_here_never_their_home_role():
    db = fd27._db()
    _guest_manager(db)
    row = _requested(db)
    assert _approve(db, row["id"], successor_user_id="guest-1").status_code == 200
    listing, shown = _listed_removal(db, row["id"])
    assert shown["successor"] == {"full_name": "Gale", "role": "barn_manager"}
    assert "barn-9" not in listing.text


def test_a_named_person_whose_row_records_no_role_shows_the_name_alone():
    db = fd27._db()
    _guest_manager(db)
    row = _requested(db, target="guest-1")
    stored = next(x for x in db.custodian_removal_requests.rows if x["id"] == row["id"])
    stored["target_role"] = None
    _, shown = _listed_removal(db, row["id"])
    assert shown["target"] == {"full_name": "Gale"}


def test_a_grantee_is_named_with_no_role_in_the_listing_and_the_impact():
    """A grant row records no role for its grantee (only the grant's category), so a grantee is named alone,
    never with their home role (Vic is a veterinarian at barn-2)."""
    db = fd27._db()
    granted = fd27._grant(db, fd27.TRAINER, user_id="vet-1")
    assert granted.status_code == 200, granted.text
    listing = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access")
    grant = next(g for g in listing.json()["items"] if g.get("grantee"))
    assert grant["grantee"] == {"full_name": "Vic"} and "barn-2" not in listing.text
    row = _requested(db)
    impact = _impact(db, row["id"]).json()
    assert [g["grantee"] for g in impact["issued_grants"]] == [{"full_name": "Vic"}]
