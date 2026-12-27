"""Providers Phase 4c (founder 20b; lead, 9-10 Nov 2026): an accepted medication recommendation becomes the barn's
medication order only by barn management's own action, through Care's own path (core/medication_orders), and only while
both acceptances still stand for the horse as it is now: the owners it has now, and the barn it is at now. No dose is
recorded. The provider's route is used as given; where they gave none, the manager may name one or leave it blank
(founder C54). The order carries the recommendation as its source, so a retry never makes a second order.

Real application, normal JWT, test DB; the 4b decisions world."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from test_provider_recommendations_decisions import (BARN_OWNER, ELSEWHERE, MED, STRANGER, TRAINER, _decide, _list,
                                                     _made, _notices, _recommend, _world, h)
from test_provider_visits_screen_contract import FREE, MANAGER, OWNER, VET

ON = "provider_recommendations"


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _order(client, rid, uid=MANAGER, body=None):
    return client.post(f"/api/provider-recommendations/{rid}/order", headers=h(uid), json=body or {})


def _accepted(client, kind="medication"):
    rid = _made(client, kind)
    assert _decide(client, rid, "owner", "accept", OWNER).status_code == 200
    if kind in ("medication", "feed", "turnout", "handling", "restriction"):
        done = _decide(client, rid, "management", "accept", MANAGER)
        assert done.status_code == 200 and done.json()["status"] == "accepted", done.text
    return rid


def _mine(client, side, uid, rid):
    return next(i for i in _list(client, side, uid).json()["items"] if i["id"] == rid)


def test_the_order_route_is_404_while_the_switch_is_off(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    _world(isolated_app_database)
    assert _order(client, "prec_x").status_code == 404


def test_management_adds_an_accepted_medication_to_the_barns_list_once(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    offered = _mine(client, "management", MANAGER, rid)
    assert offered["can_order"] is True and offered["order"] is None
    assert _mine(client, "owner", OWNER, rid)["can_order"] is False   # management's action, not the owner side's
    mine = client.get("/api/service-provider/recommendations", headers=h(VET)).json()["items"]
    assert next(i for i in mine if i["id"] == rid)["on_medication_list"] is False
    assert db.medications.count_documents({}) == 0   # accepting changed no care

    made = _order(client, rid)
    assert made.status_code == 200, made.text
    order = made.json()["order"]
    [stored] = list(db.medications.find({}, {"_id": 0}))
    assert stored["id"] == order["id"] and stored["horse_id"] == "pvs-h1" and stored["barn_id"] == "pvs-barn"
    assert (stored["name"], stored["dosage"], stored["frequency"]) == (MED["name"], MED["dosage"], MED["frequency"])
    assert stored["route"] is None   # the provider named none and the manager chose none (C54: never filled in)
    assert stored["notes"] == "Hand walk ten minutes before work."
    assert stored["source"] == {"kind": "provider_recommendation", "id": rid}   # never the provider's account id (option A)
    assert db.medication_logs.count_documents({}) == 0   # no dose
    assert made.json()["order"] == {"id": stored["id"]} and VET not in str(made.json())   # never the provider's account id
    view = made.json()["recommendation"]
    assert view["order"]["id"] == order["id"] and view["can_order"] is False
    assert db.provider_recommendations.find_one({"id": rid})["order"]["by_user_id"] == MANAGER
    # sorted: a find with no sort promises no order (a likely cause of one uncaptured local failure)
    assert sorted(a["action"] for a in db.audit_log.find({"action": {"$in": ["medication.order_created",
                                                                           "provider.recommendation.ordered"]}})) \
        == ["medication.order_created", "provider.recommendation.ordered"]

    mine = client.get("/api/service-provider/recommendations", headers=h(VET)).json()["items"]
    assert next(i for i in mine if i["id"] == rid)["on_medication_list"] is True   # the provider's own page says so
    assert MANAGER not in str(mine) and "Pvs-Manager" not in str(mine)   # never which order, or who made it
    [told] = _notices(db, VET, "provider.recommendation.ordered")
    assert told["event_id"] == rid and "medication list" in told["title"] and "No dose" in told["summary"]
    assert "Pvs-Manager" not in str(told)   # the provider hears what happened, not who did it
    assert _notices(db, OWNER, "provider.recommendation.ordered") == []

    again = _order(client, rid)
    assert again.status_code == 409 and "already" in again.json()["detail"]
    assert db.medications.count_documents({}) == 1 and len(_notices(db, VET, "provider.recommendation.ordered")) == 1
    listed = _mine(client, "management", MANAGER, rid)
    assert listed["order"]["id"] == order["id"] and listed["can_order"] is False


def test_a_lost_record_on_the_recommendation_still_makes_one_order(client, isolated_app_database):
    """Care's source key: if the recommendation's record of the order were lost, a retry returns the same order."""
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    first = _order(client, rid).json()["order"]["id"]
    db.provider_recommendations.update_one({"id": rid}, {"$unset": {"order": ""}})
    second = _order(client, rid)
    assert second.status_code == 200 and second.json()["order"]["id"] == first
    assert db.medications.count_documents({}) == 1


@pytest.mark.parametrize("state", ["open", "declined", "withdrawn"])
def test_only_an_accepted_one_becomes_an_order(client, isolated_app_database, state):
    db = isolated_app_database
    _world(db)
    rid = _made(client)
    assert _decide(client, rid, "owner", "accept", OWNER).status_code == 200
    if state == "declined":
        _decide(client, rid, "management", "decline", MANAGER)
    elif state == "withdrawn":
        assert client.post(f"/api/service-provider/recommendations/{rid}/withdraw", headers=h(VET)).status_code == 200
    refused = _order(client, rid)
    assert refused.status_code == 409 and refused.json()["detail"].startswith("Only an accepted")
    assert _mine(client, "management", MANAGER, rid)["can_order"] is False
    assert db.medications.count_documents({}) == 0


def test_only_a_medication_becomes_a_medication_order(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client, "feed")
    assert _mine(client, "management", MANAGER, rid)["can_order"] is False
    refused = _order(client, rid)
    assert refused.status_code == 409 and "medication" in refused.json()["detail"]
    assert db.medications.count_documents({}) == 0


@pytest.mark.parametrize("uid", [OWNER, VET, STRANGER, TRAINER, FREE, ELSEWHERE])
def test_nobody_but_this_barns_management_makes_the_order(client, isolated_app_database, uid):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    assert _order(client, rid, uid).status_code == 404
    assert _order(client, "prec_missing").status_code == 404
    assert db.medications.count_documents({}) == 0 and db.provider_recommendations.find_one({"id": rid}).get("order") is None


def test_a_barn_owner_is_management_too(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    assert _order(client, rid, BARN_OWNER).status_code == 200
    assert db.medications.count_documents({}) == 1


def test_after_a_sale_the_new_owners_have_not_accepted_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": _stamp()}})
    assert _mine(client, "management", MANAGER, rid)["can_order"] is False
    refused = _order(client, rid)
    assert refused.status_code == 409 and "owners have changed" in refused.json()["detail"]
    assert "recommend it again" in refused.json()["detail"]
    assert db.medications.count_documents({}) == 0
    # and the provider can: an accepted one leaves nothing open and no 20f wait
    assert _recommend(client).status_code == 201


def test_after_a_move_the_new_barn_has_not_accepted_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_at": _stamp()}})
    refused = _order(client, rid, ELSEWHERE)
    assert refused.status_code == 409 and "barn the horse was at before" in refused.json()["detail"]
    assert _order(client, rid, MANAGER).status_code == 404   # the old barn no longer reads the horse
    assert db.medications.count_documents({}) == 0


def test_the_manager_names_a_route_only_where_the_provider_gave_none(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    made = _order(client, rid, body={"route": "  oral  "})
    assert made.status_code == 200, made.text
    assert db.medications.find_one({"id": made.json()["order"]["id"]})["route"] == "oral"


def test_the_providers_route_is_used_as_they_gave_it(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    body = {"horse_id": "pvs-h1", "kind": "medication", "text": None, "medication": {**MED, "route": "IV"}}
    rid = client.post("/api/service-provider/recommendations", headers=h(VET), json=body).json()["id"]
    _decide(client, rid, "owner", "accept", OWNER)
    _decide(client, rid, "management", "accept", MANAGER)
    refused = _order(client, rid, body={"route": "oral"})
    assert refused.status_code == 422 and db.medications.count_documents({}) == 0
    made = _order(client, rid)
    assert made.status_code == 200
    stored = db.medications.find_one({}, {"_id": 0})
    assert stored["route"] == "IV" and stored.get("notes") is None


def test_when_care_cannot_take_it_nothing_is_recorded_and_it_can_be_tried_again(client, isolated_app_database,
                                                                                  monkeypatch):
    from core import medication_orders
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)

    async def unavailable(_db):
        raise HTTPException(503, "Medication orders from a recommendation are unavailable right now")
    monkeypatch.setattr(medication_orders, "ensure_source_index", unavailable)
    refused = _order(client, rid)
    assert refused.status_code == 503
    assert db.medications.count_documents({}) == 0 and db.provider_recommendations.find_one({"id": rid}).get("order") is None
    assert _notices(db, VET, "provider.recommendation.ordered") == []
    monkeypatch.undo()
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    assert _order(client, rid).status_code == 200 and db.medications.count_documents({}) == 1


def test_a_dosage_care_does_not_take_leaves_it_waiting(client, isolated_app_database):
    """Care keeps its own dosage rule (a number and a unit); the recommendation stays as it was."""
    db = isolated_app_database
    _world(db)
    body = {"horse_id": "pvs-h1", "kind": "medication", "medication": {**MED, "dosage": "as directed"}}
    rid = client.post("/api/service-provider/recommendations", headers=h(VET), json=body).json()["id"]
    _decide(client, rid, "owner", "accept", OWNER)
    _decide(client, rid, "management", "accept", MANAGER)
    refused = _order(client, rid)
    assert refused.status_code == 422 and "dosage" in refused.json()["detail"]
    assert db.medications.count_documents({}) == 0
    assert _mine(client, "management", MANAGER, rid)["can_order"] is True


def test_away_and_back_this_barns_acceptance_has_lapsed_and_nothing_is_offered(client, isolated_app_database):
    """A to B and back to A: A's acceptance was made before the latest move, so it isn't offered (and the route agrees)."""
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_at": _stamp()}})
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pvs-barn", "moved_at": _stamp()}})
    listed = _mine(client, "management", MANAGER, rid)
    assert listed["can_order"] is False
    refused = _order(client, rid)
    assert refused.status_code == 409 and "barn the horse was at before" in refused.json()["detail"]
    assert db.medications.count_documents({}) == 0


def test_a_press_handed_another_presss_order_is_told_it_was_already_added(client, isolated_app_database):
    """Another press made the order (route "oral") and hasn't recorded it yet. Care's source key hands this press that
    order, so this press hears it was already added, never that its own route was saved. It records the order for the
    one who made it, so nothing is offered again, and it neither audits nor notifies."""
    from core.medication_orders import create_medication_order
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    barn_owner = db.users.find_one({"id": BARN_OWNER}, {"_id": 0})
    theirs = _core(db, lambda mdb: create_medication_order(
        mdb, barn_owner, horse={"id": "pvs-h1"}, fields={**MED, "route": "oral"},
        source={"kind": "provider_recommendation", "id": rid, "provider_user_id": VET}))
    mine = _order(client, rid, body={"route": "IV"})
    assert mine.status_code == 409 and "already" in mine.json()["detail"]
    stored = db.medications.find_one({}, {"_id": 0})
    assert db.medications.count_documents({}) == 1 and stored["id"] == theirs["id"] and stored["route"] == "oral"
    assert db.provider_recommendations.find_one({"id": rid})["order"]["by_user_id"] == BARN_OWNER
    assert _mine(client, "management", MANAGER, rid)["can_order"] is False   # recorded: the button can't loop
    assert db.audit_log.count_documents({"action": "provider.recommendation.ordered"}) == 0
    assert _notices(db, VET, "provider.recommendation.ordered") == []


def test_the_press_that_made_the_order_hears_it_was_added_whoever_records_first(client, isolated_app_database,
                                                                                 monkeypatch):
    """This press made the order, and another press handed the same order recorded it first (Care's audit write is an
    await between the insert and the return). This press still hears it was added; the other was told it already was."""
    from core import medication_orders
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    real = medication_orders.create_medication_order

    async def other_press_records_first(mdb, actor, **kwargs):
        made = await real(mdb, actor, **kwargs)
        await mdb.provider_recommendations.update_one(
            {"id": rid}, {"$set": {"order": {"id": made["id"], "at": _stamp(), "by_user_id": made["created_by_user_id"]}}})
        return made
    monkeypatch.setattr(medication_orders, "create_medication_order", other_press_records_first)
    made = _order(client, rid, body={"route": "IV"})
    assert made.status_code == 200, made.text
    assert db.medications.find_one({}, {"_id": 0})["route"] == "IV"
    assert db.provider_recommendations.find_one({"id": rid})["order"]["by_user_id"] == MANAGER
    assert db.audit_log.count_documents({"action": "provider.recommendation.ordered"}) == 1
    assert len(_notices(db, VET, "provider.recommendation.ordered")) == 1


def test_nothing_is_ordered_on_a_merged_profile(client, isolated_app_database):
    """FF-06-R005: a decided recommendation stays on the merged duplicate (only open ones move), and nothing new is
    recorded on a merged profile, so it is neither offered nor made there."""
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"lifecycle_state": "merged"}})
    assert _mine(client, "management", MANAGER, rid)["can_order"] is False
    refused = _order(client, rid)
    assert refused.status_code == 409 and "merged" in refused.json()["detail"]
    assert db.medications.count_documents({}) == 0


def _sources(value, found):
    """Every recommendation source anywhere in a response."""
    if isinstance(value, dict):
        if isinstance(value.get("source"), dict) and value["source"].get("kind") == "provider_recommendation":
            found.append(value["source"])
        for inner in value.values():
            _sources(inner, found)
    elif isinstance(value, list):
        for inner in value:
            _sources(inner, found)
    return found


def _core(db, call):
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await call(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


def test_no_reader_of_the_ordered_row_gets_the_providers_account_id(client, isolated_app_database):
    """Lead's ruling (11 Nov 2026), option A: Care stores the source as {kind, id} only. Every reader the review named
    reaches the ordered row, and none of them carries the provider's account id in its source."""
    from core import ai_horse_week
    from core.horse_ledger_grants import compose_granted_view
    db = isolated_app_database
    _world(db)
    rid = _accepted(client)
    order_id = _order(client, rid).json()["order"]["id"]
    stored = db.medications.find_one({"id": order_id}, {"_id": 0})
    assert stored["source"] == {"kind": "provider_recommendation", "id": rid}
    assert VET not in str(stored)   # nothing stored, so no reader, now or later, can hand it out

    problems = []

    def clean(name, body):   # collect, so one run names every reader that leaks
        if order_id not in str(body):
            problems.append(f"{name} never reached the ordered row")
        if not all(set(s) == {"kind", "id"} for s in _sources(body, [])):
            problems.append(f"{name} returns more than the source's kind and id")
        # The provider's account id anywhere else in what this reader returns. The ledger's service_providers section
        # (the horse's assigned providers, on main before 4c and not this feature's) is left to its own rules.
        outside = {k: v for k, v in body.items() if k != "service_providers"} if isinstance(body, dict) else body
        if VET in str(outside):
            problems.append(f"{name} returns the provider's account id")

    for uid in (MANAGER, OWNER):
        got = client.get("/api/medications", headers=h(uid), params={"horse_id": "pvs-h1"})
        assert got.status_code == 200, (uid, got.text)
        clean(f"GET /api/medications as {uid}", got.json())
        if not _sources(got.json(), []):   # the source itself is returned here, as {kind, id}
            problems.append(f"GET /api/medications as {uid} returned no source")
    for uid in (MANAGER, OWNER):   # _build_health: staff read whole rows; the owner-safe branch keeps four fields
        ledger = client.get("/api/horse-ledger/pvs-h1", headers=h(uid))
        assert ledger.status_code == 200, (uid, ledger.text)
        clean(f"horse ledger as {uid}", ledger.json())
    summary = client.get("/api/horse-ledger/pvs-h1/owner-summary", headers=h(OWNER))
    assert summary.status_code == 200, summary.text
    clean("owner summary", summary.json())
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})
    clean("granted view", _core(db, lambda mdb: compose_granted_view(
        mdb, horse, {"id": "grant-x", "horse_id": "pvs-h1", "category": "provider", "redactions": []})))
    owner = db.users.find_one({"id": OWNER}, {"_id": 0})
    clean("AI horse week", _core(db, lambda mdb: ai_horse_week.sources(mdb, owner, "pvs-h1")))
    assert problems == []


def test_the_two_other_readers_never_take_the_source():
    """routes/sync_conflicts.py reads an ordered row for its horse only and returns none of it; the lessee list
    (routes/horse_ledger.py) returns an allowlist of fields without the source."""
    from pathlib import Path
    routes = Path(__file__).resolve().parents[1] / "routes"
    held = (routes / "sync_conflicts.py").read_text()
    pinned = '"barn_id": conflict["barn_id"]}),\n                                            {"_id": 0, "horse_id": 1})'
    assert pinned in held
    ledger = (routes / "horse_ledger.py").read_text()
    lessee = ledger.split("_LESSEE_MEDICATION_FIELDS = (", 1)[1].split(")", 1)[0]
    assert '"name"' in lessee and "source" not in lessee
