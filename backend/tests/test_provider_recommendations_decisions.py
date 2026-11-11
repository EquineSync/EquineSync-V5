"""Providers Phase 4b (founder 20a, 20c, 20f; lead, 9 Nov 2026): deciding a provider's recommendation.

The owner side decides. Barn management also decides where barn staff would carry it out (medication, feed, turnout,
handling, a restriction). Any decline ends it, and it is accepted once every side it needs has accepted. Each side
decides once and sees the other's decision. A decline may say why: the provider reads those words, never who wrote
them. Accepting changes no care. The horse's trainer is told when exercise or training is accepted. After a decline the
provider may ask again for that kind only after their next completed visit with the horse (20f).

Real application, normal JWT, test DB; the provider-visits screen contract's world."""
from datetime import datetime, timedelta

import pytest

from core.auth import create_token
from test_provider_visits_screen_contract import BARN, FREE, MANAGER, OWNER, VET, seed
from test_provider_visits_screen_contract import h as contract_h

ON = "provider_recommendations"
MINE = "/api/service-provider/recommendations"
MED = {"name": "Bute", "dosage": "1 g", "frequency": "twice daily"}
TRAINER, STRANGER, ELSEWHERE = "pdr-trainer", "pdr-stranger", "pdr-other-manager"
MINOR, BARN_OWNER = "pdr-minor", "pdr-barn-owner"
EXTRA = {TRAINER: ("trainer", BARN), STRANGER: ("horse_owner", BARN), ELSEWHERE: ("barn_manager", "pdr-barn-2"),
         MINOR: ("horse_owner", BARN), BARN_OWNER: ("barn_owner", BARN)}


def h(uid):
    if uid in EXTRA:
        role, barn = EXTRA[uid]
        return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}
    return contract_h(uid)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def _world(db):
    seed(db)
    for uid, (role, barn) in EXTRA.items():
        db.users.insert_one({"id": uid, "barn_id": barn, "role": role, "full_name": uid.title(), "email": f"{uid}@example.invalid",
                             "email_verified": True, "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": barn, "barn_id": barn,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.barns.insert_one({"id": "pdr-barn-2", "name": "Other Barn", "status": "active", "timezone": "America/Chicago"})
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"trainer_id": TRAINER}})
    db.users.update_one({"id": MINOR}, {"$set": {"minor_status": "minor_13_to_17"}})   # a known minor (founder C26)


def _recommend(client, kind="medication", uid=VET, **over):
    body = {"horse_id": "pvs-h1", "kind": kind, "text": "Hand walk ten minutes before work.", **over}
    if kind == "medication":
        body["medication"] = MED
    made = client.post(MINE, headers=h(uid), json=body)
    return made


def _made(client, kind="medication"):
    made = _recommend(client, kind)
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _decide(client, rid, side, decision, uid, explanation=None):
    body = {"side": side, "decision": decision, **({"explanation": explanation} if explanation is not None else {})}
    return client.post(f"/api/provider-recommendations/{rid}/decide", headers=h(uid), json=body)


def _list(client, side, uid):
    return client.get(f"/api/horses/pvs-h1/provider-recommendations?side={side}", headers=h(uid))


def _notices(db, uid, event=None):
    query = {"user_id": uid, **({"event_type": event} if event else {"event_type": {"$regex": "^provider\\.recommendation\\."}})}
    return list(db.notifications.find(query, {"_id": 0}))


def test_the_new_routes_are_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    _world(isolated_app_database)
    assert _list(client, "owner", OWNER).status_code == 404
    assert _decide(client, "prec_x", "owner", "accept", OWNER).status_code == 404


def test_whoever_decides_is_told_when_a_provider_recommends(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    [owner] = _notices(db, OWNER, "provider.recommendation.created")
    assert owner["link"] == "/owner/horses/pvs-h1" and "Pvs-Vet" in owner["title"] and "medication" in owner["title"]
    assert "Barn management decides too" in owner["summary"]
    [manager] = _notices(db, MANAGER, "provider.recommendation.created")
    assert manager["link"] == "/horses/pvs-h1" and manager["event_id"] == f"prec_new:{rid}"
    assert _notices(db, VET) == [] and _notices(db, TRAINER) == []
    _made(client, "exercise")   # the owner side's alone: management isn't told
    assert len(_notices(db, OWNER, "provider.recommendation.created")) == 2
    assert len(_notices(db, MANAGER, "provider.recommendation.created")) == 1


def test_each_side_reads_its_own_and_nobody_else_does(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    med, exercise = _made(client, "medication"), _made(client, "exercise")
    items = _list(client, "owner", OWNER).json()["items"]
    assert {i["id"] for i in items} == {med, exercise}
    row = next(i for i in items if i["id"] == med)
    assert row["created_by_name"] == "Pvs-Vet" and row["can_decide"] is True and row["barn_decides"] is True
    assert "provider_user_id" not in row and "created_by_user_id" not in row and row["owner_decision"] is None
    # management reads only the barn's work: exercise is the owner side's alone
    assert [i["id"] for i in _list(client, "management", MANAGER).json()["items"]] == [med]
    for uid, side in ((STRANGER, "owner"), (MANAGER, "owner"), (OWNER, "management"), (ELSEWHERE, "management"),
                      (FREE, "owner"), (VET, "owner"), (TRAINER, "management")):
        assert _list(client, side, uid).status_code == 404, (uid, side)
    assert _list(client, "neither", OWNER).status_code == 422


@pytest.mark.parametrize("first", ["owner", "management"])
def test_barn_work_is_accepted_once_both_sides_accept_in_either_order(client, isolated_app_database, first):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    second = "management" if first == "owner" else "owner"
    uid = {"owner": OWNER, "management": MANAGER}
    one = _decide(client, rid, first, "accept", uid[first])
    assert one.status_code == 200, one.text
    assert one.json()["status"] == "open" and one.json()["can_decide"] is False
    assert one.json()[f"{first}_decision"]["decision"] == "accepted"
    waiting = _notices(db, uid[second], "provider.recommendation.decided")
    assert len(waiting) == 1 and "needs your decision" in waiting[0]["summary"]
    # the other side sees the first side's decision, and may still decide
    theirs = next(i for i in _list(client, second, uid[second]).json()["items"] if i["id"] == rid)
    assert theirs[f"{first}_decision"]["decision"] == "accepted" and theirs["can_decide"] is True
    assert _notices(db, VET) == []   # nothing for the provider until it's decided

    assert "still needs your decision" in waiting[0]["summary"]   # true whenever it is read
    two = _decide(client, rid, second, "accept", uid[second])
    assert two.status_code == 200 and two.json()["status"] == "accepted" and two.json()["decided_at"]
    stored = db.provider_recommendations.find_one({"id": rid})
    assert stored["open_key"] is None and stored["owner_decision"]["by_user_id"] == OWNER
    [told] = _notices(db, VET)
    assert told["event_type"] == "provider.recommendation.accepted" and told["link"] == "/service-provider/recommendations"
    assert OWNER not in str(told) and MANAGER not in str(told)
    assert db.medications.count_documents({}) == 0 and db.medication_logs.count_documents({}) == 0   # no care changes
    assert _notices(db, TRAINER) == []   # only exercise and training are the trainer's to hear about
    mine = next(i for i in client.get(MINE, headers=h(VET)).json()["items"] if i["id"] == rid)
    assert mine["status"] == "accepted" and "owner_decision" not in mine


def test_a_decline_ends_it_and_the_provider_reads_why_but_not_who(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "feed")
    declined = _decide(client, rid, "management", "decline", MANAGER, "We feed her from the hay plan; ask us first.")
    assert declined.status_code == 200 and declined.json()["status"] == "declined"
    assert _decide(client, rid, "owner", "accept", OWNER).status_code == 409   # management can't be overruled, nor can the owner
    [told] = _notices(db, VET)
    assert told["event_type"] == "provider.recommendation.declined"
    assert "We feed her from the hay plan" in told["summary"] and "Pvs-Manager" not in str(told) and MANAGER not in str(told)
    [owner] = _notices(db, OWNER, "provider.recommendation.decided")
    assert "declined" in owner["title"] and "nothing is waiting on you" in owner["summary"]
    mine = next(i for i in client.get(MINE, headers=h(VET)).json()["items"] if i["id"] == rid)
    assert mine["decline_explanation"] == "We feed her from the hay plan; ask us first."
    silent = _made(client, "turnout")
    _decide(client, silent, "owner", "decline", OWNER)
    [quiet] = [n for n in _notices(db, VET, "provider.recommendation.declined") if n["event_id"] == silent]
    assert "No reason was given" in quiet["summary"]


def test_exercise_is_the_owner_sides_alone_and_the_trainer_is_told(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "exercise")
    refused = _decide(client, rid, "management", "accept", MANAGER)
    assert refused.status_code == 404   # management doesn't read the owner side's kinds at all
    accepted = _decide(client, rid, "owner", "accept", OWNER)
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    [trainer] = _notices(db, TRAINER)
    assert trainer["event_type"] == "provider.recommendation.trainer_told" and "Hand walk ten minutes" in trainer["summary"]
    assert trainer["link"] == "/horses/pvs-h1"
    assert len(_notices(db, VET, "provider.recommendation.accepted")) == 1


def test_each_side_decides_once_and_a_bad_decision_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    assert _decide(client, rid, "owner", "accept", OWNER, explanation="Fine").status_code == 422
    assert _decide(client, rid, "owner", "maybe", OWNER).status_code == 422
    assert _decide(client, rid, "owner", "decline", OWNER, explanation="x" * 1001).status_code == 422
    assert _decide(client, rid, "owner", "accept", OWNER).status_code == 200
    assert _decide(client, rid, "owner", "decline", OWNER).status_code == 409   # decided once
    assert _decide(client, rid, "management", "accept", ELSEWHERE).status_code == 404   # another barn's management
    assert _decide(client, rid, "owner", "accept", STRANGER).status_code == 404
    assert _decide(client, "prec_none", "owner", "accept", OWNER).status_code == 404
    assert db.provider_recommendations.find_one({"id": rid})["status"] == "open"


def _visit(db, vid, recorded_at, outcomes):
    db.provider_visits.insert_one({"id": vid, "barn_id": BARN, "provider_user_id": VET, "horse_ids": ["pvs-h1"],
                                   "status": "planned", "category": "vet", "created_at": recorded_at,
                                   "results": [{"horse_id": "pvs-h1", "version": n + 1, "outcome": o, "recorded_at": recorded_at}
                                               for n, o in enumerate(outcomes)]})


def test_after_a_decline_the_provider_asks_again_only_after_a_completed_visit(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "feed")
    _decide(client, rid, "owner", "decline", OWNER, "Not now.")
    declined_at = db.provider_recommendations.find_one({"id": rid})["decided_at"]
    again = _recommend(client, "feed")
    assert again.status_code == 409 and "next completed visit" in again.json()["detail"]
    assert _recommend(client, "turnout").status_code == 201   # another kind isn't held back
    _visit(db, "v-before", "2020-01-01T00:00:00+00:00", ["completed"])            # before the decline: doesn't count
    after = (datetime.fromisoformat(declined_at) + timedelta(seconds=1)).isoformat()
    _visit(db, "v-undone", after, ["completed", "partial"])                       # corrected after: doesn't count
    # a completed result from before the decline, corrected after it: the same visit, not a new one
    db.provider_visits.insert_one({"id": "v-old", "barn_id": BARN, "provider_user_id": VET, "horse_ids": ["pvs-h1"],
                                   "status": "planned", "category": "vet", "created_at": "2020-01-01T00:00:00+00:00",
                                   "results": [{"horse_id": "pvs-h1", "version": 1, "outcome": "completed", "recorded_at": "2020-01-01T00:00:00+00:00"},
                                               {"horse_id": "pvs-h1", "version": 2, "outcome": "completed", "recorded_at": after}]})
    assert _recommend(client, "feed").status_code == 409
    db.provider_visits.insert_one({"id": "v-cancelled", "barn_id": BARN, "provider_user_id": VET, "horse_ids": ["pvs-h1"],
                                   "status": "cancelled", "category": "vet", "created_at": after,
                                   "results": [{"horse_id": "pvs-h1", "version": 1, "outcome": "completed", "recorded_at": after}]})
    assert _recommend(client, "feed").status_code == 409   # a cancelled visit is no visit
    _visit(db, "v-after", "2999-01-01T00:00:00+00:00", ["completed"])
    assert _recommend(client, "feed").status_code == 201


def test_a_known_minor_owner_is_told_but_never_decides(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horses.insert_one({"id": "pdr-h3", "barn_id": BARN, "name": "Pip", "owner_id": MINOR, "status": "active"})
    db.horse_provider_assignments.insert_one({"id": "pdr-hpa-3", "horse_id": "pdr-h3", "barn_id": BARN,
                                              "provider_user_id": VET, "status": "active", "category": "vet"})
    made = _recommend(client, "exercise", horse_id="pdr-h3")
    assert made.status_code == 201, made.text
    assert client.get("/api/horses/pdr-h3/provider-recommendations?side=owner", headers=h(MINOR)).status_code == 404
    assert _decide(client, made.json()["id"], "owner", "accept", MINOR).status_code == 404
    assert db.provider_recommendations.find_one({"id": made.json()["id"]})["status"] == "open"


def test_a_barn_owner_who_owns_the_horse_decides_as_the_owner_side_from_the_staff_page(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "pvs-h2"}, {"$set": {"owner_id": BARN_OWNER}})
    made = _recommend(client, "exercise", horse_id="pvs-h2")
    assert made.status_code == 201, made.text
    [told] = _notices(db, BARN_OWNER, "provider.recommendation.created")
    assert told["link"] == "/horses/pvs-h2"   # their role doesn't open the owner's page; the staff page shows the owner side
    read = client.get("/api/horses/pvs-h2/provider-recommendations?side=owner", headers=h(BARN_OWNER))
    assert read.status_code == 200 and read.json()["items"][0]["can_decide"] is True
    assert _decide(client, made.json()["id"], "owner", "accept", BARN_OWNER).json()["status"] == "accepted"


@pytest.mark.parametrize("closed", ["withdrawn", "merged"])
def test_a_withdrawn_or_combined_recommendation_is_never_decided(client, isolated_app_database, closed):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    if closed == "withdrawn":
        assert client.post(f"{MINE}/{rid}/withdraw", headers=h(VET)).status_code == 200
    else:   # as core/horse_merge_run closes it into the provider's open one on the kept horse (#1329)
        db.provider_recommendations.update_one({"id": rid}, {"$set": {"status": "merged", "open_key": None,
                                                                      "merged_into": "prec_other"}})
    assert _decide(client, rid, "owner", "accept", OWNER).status_code == 409
    assert _decide(client, rid, "management", "decline", MANAGER).status_code == 409
    assert db.provider_recommendations.find_one({"id": rid})["owner_decision"] is None


def test_one_person_on_both_sides_decides_each_as_its_own_decision(client, isolated_app_database):
    """Lead, 9 Nov 2026 (reading 20a): a barn owner's own horse at their own barn. They may decide both sides, as two
    separate, explicit decisions; one click never counts for both. Each records the role it relied on, and the provider
    is told one person decided both, so it never reads as two people agreeing. Another manager could decide instead."""
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "pvs-h2"}, {"$set": {"owner_id": BARN_OWNER}})
    made = _recommend(client, "medication", horse_id="pvs-h2")
    assert made.status_code == 201, made.text
    rid = made.json()["id"]

    def mine(side):
        got = client.get(f"/api/horses/pvs-h2/provider-recommendations?side={side}", headers=h(BARN_OWNER))
        assert got.status_code == 200, got.text
        return next(i for i in got.json()["items"] if i["id"] == rid)

    assert mine("owner")["also_decided_other_side"] is False
    first = _decide(client, rid, "owner", "accept", BARN_OWNER).json()
    assert first["status"] == "open"   # one click is one side
    assert first["owner_decision"]["as_role"] == "owner"
    second_screen = mine("management")
    assert second_screen["can_decide"] is True and second_screen["also_decided_other_side"] is True
    done = _decide(client, rid, "management", "accept", BARN_OWNER).json()
    assert done["status"] == "accepted" and done["management_decision"]["as_role"] == "barn_owner"
    assert done["owner_decision"]["by_name"] == done["management_decision"]["by_name"] == "Pdr-Barn-Owner"
    [told] = _notices(db, VET, "provider.recommendation.accepted")
    assert "one person deciding both as the owner side and as barn management" in told["summary"]
    assert "Pdr-Barn-Owner" not in str(told) and BARN_OWNER not in str(told)


def test_two_people_accepting_never_reads_as_one(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _decide(client, rid, "owner", "accept", OWNER)
    _decide(client, rid, "management", "accept", MANAGER)
    [told] = _notices(db, VET, "provider.recommendation.accepted")
    assert "one person" not in told["summary"]


def test_a_co_owner_on_an_owner_record_decides_as_an_owner(client, isolated_app_database):
    """Someone on an owner record the horse names owns it in their own right: their decision says "owner", never
    "guardian" (the split decides_as_owner makes)."""
    db = isolated_app_database
    _world(db)
    db.owners.insert_one({"id": "pdr-owner-record", "barn_id": BARN, "name": "Stranger Syndicate", "user_ids": [STRANGER]})
    db.horses.update_one({"id": "pvs-h2"}, {"$set": {"owner_id": "pdr-owner-record"}})
    made = _recommend(client, "exercise", horse_id="pvs-h2")
    assert made.status_code == 201, made.text
    decided = _decide(client, made.json()["id"], "owner", "accept", STRANGER)
    assert decided.status_code == 200, decided.text
    assert decided.json()["owner_decision"]["as_role"] == "owner" and decided.json()["status"] == "accepted"


def test_after_a_move_the_new_barn_decides_and_the_old_barns_trail_stays_behind(client, isolated_app_database):
    """Management is the barn the horse is at now. A move keeps the horse's id and changes its barn
    (core/horse_moves), so the old barn's acceptance of an open recommendation no longer counts, and the new barn's
    management doesn't read the old barn's decided ones (their staff names and decline words)."""
    db = isolated_app_database
    _world(db)
    medication, feed = _made(client, "medication"), _made(client, "feed")
    assert _decide(client, medication, "management", "accept", MANAGER).status_code == 200
    _decide(client, feed, "management", "decline", MANAGER, "Not on our hay plan.")
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_from_barn_id": BARN}})   # as a move does

    after = _decide(client, medication, "owner", "accept", OWNER).json()
    assert after["status"] == "open" and after["management_decision"] is None   # the old barn's accept isn't this barn's
    listed = client.get("/api/horses/pvs-h1/provider-recommendations?side=management", headers=h(ELSEWHERE))
    assert listed.status_code == 200, listed.text
    assert [i["id"] for i in listed.json()["items"]] == [medication]   # the old barn's declined feed stays behind
    assert listed.json()["items"][0]["can_decide"] is True and "Pvs-Manager" not in str(listed.json())
    assert _list(client, "management", MANAGER).status_code == 404   # the old barn no longer reads the horse
    done = _decide(client, medication, "management", "accept", ELSEWHERE).json()
    assert done["status"] == "accepted" and done["management_decision"]["by_name"] == "Pdr-Other-Manager"
    assert db.provider_recommendations.find_one({"id": medication})["management_decision"]["barn_id"] == "pdr-barn-2"


def test_a_provider_who_owns_the_horse_cant_decide_their_own(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "pvs-h2"}, {"$set": {"owner_id": VET}})
    made = _recommend(client, "exercise", horse_id="pvs-h2")
    assert made.status_code == 201, made.text
    refused = _decide(client, made.json()["id"], "owner", "accept", VET)
    assert refused.status_code == 403 and "your own" in refused.json()["detail"]


def _stamp():
    from datetime import timezone
    return datetime.now(timezone.utc).isoformat()


def test_an_ownership_change_lapses_the_old_owners_decision(client, isolated_app_database):
    """The owner side is the owners the horse has now. A transfer stamps ownership_transfer_last_at (routes/horses.py,
    core/horse_ownership_transfers), so a decision the old owner made before it no longer counts: the new owner decides,
    and management's accept alone never completes it."""
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    assert _decide(client, rid, "owner", "accept", OWNER).json()["status"] == "open"
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": _stamp()}})
    assert _list(client, "owner", OWNER).status_code == 404   # no longer the owner
    theirs = next(i for i in _list(client, "owner", STRANGER).json()["items"] if i["id"] == rid)
    assert theirs["owner_decision"] is None and theirs["can_decide"] is True and "Pvs-Owner" not in str(theirs)
    assert _decide(client, rid, "management", "accept", MANAGER).json()["status"] == "open"   # the old owner's accept doesn't count
    done = _decide(client, rid, "owner", "accept", STRANGER).json()
    assert done["status"] == "accepted" and done["owner_decision"]["by_name"] == "Pdr-Stranger"


def test_a_horse_moved_away_and_back_brings_no_old_acceptance_back(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _decide(client, rid, "management", "accept", MANAGER)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_at": _stamp()}})   # to B
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": BARN, "moved_at": _stamp()}})           # and back to A
    mine = next(i for i in _list(client, "management", MANAGER).json()["items"] if i["id"] == rid)
    assert mine["management_decision"] is None and mine["can_decide"] is True
    assert _decide(client, rid, "owner", "accept", OWNER).json()["status"] == "open"
    assert _decide(client, rid, "management", "accept", MANAGER).json()["status"] == "accepted"


def test_a_manager_or_trainer_the_owner_removed_is_never_told(client, isolated_app_database):
    """FD-27: someone the owner removed from the horse can't read it, and isn't told about it either (as
    core/care_owner_requests)."""
    db = isolated_app_database
    _world(db)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"removed_custodian_user_ids": [MANAGER, TRAINER]}})
    rid = _made(client, "medication")
    assert _notices(db, MANAGER) == []
    exercise = _made(client, "exercise")
    _decide(client, exercise, "owner", "accept", OWNER)
    assert _notices(db, TRAINER) == []
    assert _notices(db, OWNER, "provider.recommendation.created")   # the owner side is still told
    assert db.provider_recommendations.find_one({"id": rid})["status"] == "open"


def test_a_side_deciding_again_after_a_lapse_is_heard_by_the_other_side(client, isolated_app_database):
    """One notice per decision, not per side: barn A accepted, the horse moved, and barn B's decline is a new decision
    the owner side must hear of (it ends it)."""
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _decide(client, rid, "management", "accept", MANAGER)
    assert len(_notices(db, OWNER, "provider.recommendation.decided")) == 1
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_at": _stamp()}})
    _decide(client, rid, "owner", "accept", OWNER)
    assert _decide(client, rid, "management", "decline", ELSEWHERE, "Not at our barn.").json()["status"] == "declined"
    told = _notices(db, OWNER, "provider.recommendation.decided")
    [ended] = [n for n in told if "declined" in n["title"]]
    assert len(told) == 2 and "nothing is waiting on you" in ended["summary"]


def test_new_owners_dont_read_the_old_owners_decided_history(client, isolated_app_database):
    """The owner side is the owners the horse has now: an earlier owner's decided recommendations (their name and decline
    words) stay theirs, as a move leaves a barn's trail behind. Open ones still need the new owners' decision."""
    db = isolated_app_database
    _world(db)
    feed, turnout = _made(client, "feed"), _made(client, "turnout")
    _decide(client, feed, "owner", "decline", OWNER, "Private reason from the old owner.")
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": _stamp()}})
    items = _list(client, "owner", STRANGER).json()["items"]
    assert [i["id"] for i in items] == [turnout] and "Private reason" not in str(items) and "Pvs-Owner" not in str(items)
    _decide(client, turnout, "owner", "decline", STRANGER, "Not now.")
    assert {i["id"] for i in _list(client, "owner", STRANGER).json()["items"]} == {turnout}   # their own decisions stay


def test_a_long_recommendation_reaches_the_trainer_plainly_shortened(client, isolated_app_database):
    """The trainer has no screen with the provider's words, so a long one is never cut mid-sentence as if it were all."""
    db = isolated_app_database
    _world(db)
    long_text = "Hand walk twenty minutes twice daily for two weeks, then five minutes of trot. " * 8
    made = _recommend(client, "exercise", text=long_text.strip())
    assert made.status_code == 201, made.text
    _decide(client, made.json()["id"], "owner", "accept", OWNER)
    [trainer] = _notices(db, TRAINER)
    assert len(trainer["summary"]) <= 300 and trainer["summary"].endswith("… The owner has the full recommendation.")
