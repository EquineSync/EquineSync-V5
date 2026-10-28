"""Owner purchase proposals into care (FF-11-R003; Facilities B7 phase 4),
behind CARE_PURCHASE_PROPOSALS_ENABLED. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import care_purchase_proposals as cpp
from routes.care_purchase_proposals import build_router

from .test_community_help import GROOM, MANAGER, OWNER, TRAINER, _capture_audit, _seeded_db, _user

BARN = "barn-1"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cpp.ENV, "1")


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _propose(db, owner=OWNER, **over):
    body = {"facilities_request_id": "fac-req-000001", "horse_id": "horse-2", "kind": "supplement",
            "item_name": "Biotin hoof supplement", "recommendation_id": "rec-1"}
    body.update(over)
    return asyncio.run(cpp.propose(db, barn_id=BARN, owner=owner, body=cpp.ProposalIn(**body)))


def test_off_records_nothing_and_says_so(monkeypatch):
    monkeypatch.delenv(cpp.ENV, raising=False)
    db = _seeded_db()
    assert _propose(db) == {"proposal": None, "replayed": False, "care": "off"}
    assert db[cpp.COLLECTION].rows == []


def test_a_purchase_becomes_a_pending_proposal_never_an_instruction(on):
    db = _seeded_db()
    before = {name: len(db[name].rows) for name in ("horses", "task_templates", "tasks", "medications")}
    result = _propose(db)
    assert result["replayed"] is False
    view = result["proposal"]
    assert view["state"] == cpp.PENDING and view["item_name"] == "Biotin hoof supplement"
    assert set(view) == {"id", "horse_id", "kind", "item_name", "state", "decided_at"}  # name only, no dose
    assert {name: len(db[name].rows) for name in before} == before  # nothing applied
    assert db.written == {cpp.COLLECTION}  # Care writes only its own proposal record


def test_the_same_request_is_idempotent_and_a_reused_id_is_refused(on):
    db = _seeded_db()
    first = _propose(db)
    again = _propose(db)
    assert again["replayed"] is True and again["proposal"]["id"] == first["proposal"]["id"]
    assert len(db[cpp.COLLECTION].rows) == 1
    with pytest.raises(HTTPException) as err:
        _propose(db, item_name="Something else")
    assert err.value.status_code == 409 and err.value.detail["code"] == "care_proposal_request_reused"
    assert asyncio.run(cpp.status_for(db, barn_id=BARN, owner_user_id="owner-1",
                                      facilities_request_id="fac-req-000001"))["state"] == cpp.PENDING
    assert asyncio.run(cpp.status_for(db, barn_id=BARN, owner_user_id="someone-else",
                                      facilities_request_id="fac-req-000001")) is None


def test_only_the_horses_owner_can_propose(on):
    db = _seeded_db()
    with pytest.raises(HTTPException) as err:
        _propose(db, owner=_user("owner-2", "horse_owner"))
    assert err.value.status_code == 403
    with pytest.raises(HTTPException) as err:
        _propose(db, horse_id="horse-missing", facilities_request_id="fac-req-000002")
    assert err.value.status_code == 404
    assert db[cpp.COLLECTION].rows == []


def test_care_leads_review_and_decide_with_a_reason(on, monkeypatch):
    captured = _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("feed_templates", [{"id": "feed-tpl-1", "barn_id": BARN}, {"id": "feed-tpl-b2", "barn_id": "barn-2"}])
    # The horse is on meal feed-tpl-1 (its active feed task template).
    db.seed("task_templates", [{"id": "tpl-feed-h2", "barn_id": BARN, "feed_template_id": "feed-tpl-1",
                                "feed_horse_id": "horse-2", "active": True}])
    pid = _propose(db)["proposal"]["id"]
    assert _client(db, GROOM).get("/api/care/purchase-proposals").status_code == 403
    assert _client(db, OWNER).get("/api/care/purchase-proposals").status_code == 403
    listed = _client(db, TRAINER).get("/api/care/purchase-proposals").json()["items"]
    assert [p["id"] for p in listed] == [pid]
    assert _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision",
                                     json={"decision": "accept", "reason": "  "}).status_code == 422
    # A link must name an instruction of this barn.
    foreign = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision", json={
        "decision": "accept", "reason": "Added", "linked_instruction_kind": "feed_template",
        "linked_instruction_id": "feed-tpl-b2"})
    assert foreign.status_code == 422 and foreign.json()["detail"]["code"] == "care_proposal_link_not_found"
    r = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision", json={
        "decision": "accept", "reason": "Added to the morning feed",
        "linked_instruction_kind": "feed_template", "linked_instruction_id": "feed-tpl-1"})
    assert r.status_code == 200, r.text
    row = r.json()["proposal"]
    assert row["state"] == cpp.ACCEPTED and row["linked_instruction"] == {"kind": "feed_template", "id": "feed-tpl-1"}
    assert captured[-1]["action"] == "care.purchase_proposal.accepted"
    # Decided once: a replay by the same person is a replay, anything else is refused.
    again = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision", json={
        "decision": "accept", "reason": "Added to the morning feed",
        "linked_instruction_kind": "feed_template", "linked_instruction_id": "feed-tpl-1"})
    assert again.json()["replayed"] is True
    # The same decision with a different link is not a replay.
    changed = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision", json={
        "decision": "accept", "reason": "Added to the morning feed"})
    assert changed.status_code == 409
    other = _client(db, TRAINER).post(f"/api/care/purchase-proposals/{pid}/decision",
                                      json={"decision": "decline", "reason": "No"})
    assert other.status_code == 409
    assert _client(db, MANAGER).get("/api/care/purchase-proposals").json()["items"] == []


def test_a_medication_never_becomes_an_instruction_here(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _propose(db, kind="medication", item_name="Bute paste",
                   facilities_request_id="fac-req-med-001")["proposal"]["id"]
    linked = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision", json={
        "decision": "accept", "reason": "Vet order to follow",
        "linked_instruction_kind": "task_template", "linked_instruction_id": "tpl-x"})
    assert linked.status_code == 422 and linked.json()["detail"]["code"] == "care_proposal_medication_not_linked"
    ack = _client(db, MANAGER).post(f"/api/care/purchase-proposals/{pid}/decision",
                                    json={"decision": "accept", "reason": "Vet order to follow"})
    assert ack.status_code == 200 and ack.json()["proposal"]["linked_instruction"] is None
    assert db.medications.rows == []


def test_other_barns_cannot_see_or_decide(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _propose(db)["proposal"]["id"]
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _client(db, other).get("/api/care/purchase-proposals").json()["items"] == []
    assert _client(db, other).post(f"/api/care/purchase-proposals/{pid}/decision",
                                   json={"decision": "decline", "reason": "x"}).status_code == 404


def test_two_decisions_racing_cannot_both_land(on, monkeypatch):
    """A decision read the proposal as pending, but another one landed first."""
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _propose(db)["proposal"]["id"]
    asyncio.run(cpp.decide(db, barn_id=BARN, proposal_id=pid, user=MANAGER, management=True,
                           body=cpp.DecisionIn(decision="accept", reason="Added")))
    coll = type(db[cpp.COLLECTION])
    real_find = coll.find_one

    async def stale(self, query, *args, **kwargs):
        row = await real_find(self, query, *args, **kwargs)
        return {**row, "state": cpp.PENDING} if row and self.name == cpp.COLLECTION else row

    monkeypatch.setattr(coll, "find_one", stale)
    with pytest.raises(HTTPException) as err:
        asyncio.run(cpp.decide(db, barn_id=BARN, proposal_id=pid, user=TRAINER, management=False,
                               body=cpp.DecisionIn(decision="decline", reason="Not suitable")))
    assert err.value.status_code == 409
    assert db[cpp.COLLECTION].rows[0]["state"] == cpp.ACCEPTED



def test_owner_records_co_owners_and_guardians_propose_riders_and_lessees_do_not(on, monkeypatch):
    db = _seeded_db()
    db.seed("horses", [
        {"id": "horse-co", "barn_id": BARN, "secondary_owner_ids": ["owner-1"]},
        {"id": "horse-guard", "barn_id": BARN, "guardian_user_ids": ["parent-1"]},
        {"id": "horse-rider", "barn_id": BARN, "rider_user_id": "rider-1", "lessee_user_ids": ["rider-1"]},
        {"id": "horse-record", "barn_id": BARN, "owner_id": "owner-rec-1"},
    ])

    async def linked(db_, user, barn_id):
        return ["owner-rec-1"] if user.get("id") == "owner-9" else []

    monkeypatch.setattr("routes.backlog._owner_link_ids_for_user", linked)
    assert _propose(db, horse_id="horse-co", facilities_request_id="fac-co-0001")["proposal"]["state"] == cpp.PENDING
    assert _propose(db, owner=_user("parent-1", "parent"), horse_id="horse-guard",
                    facilities_request_id="fac-guard-001")["proposal"]
    assert _propose(db, owner=_user("owner-9", "horse_owner"), horse_id="horse-record",
                    facilities_request_id="fac-rec-0001")["proposal"]
    with pytest.raises(HTTPException) as err:
        _propose(db, owner=_user("rider-1", "rider"), horse_id="horse-rider", facilities_request_id="fac-ride-001")
    assert err.value.status_code == 403


def test_a_minor_owner_is_refused(on, monkeypatch):
    db = _seeded_db()

    async def minors(db_, *, barn_id, user_ids):
        return [{"user_id": "owner-1"}]

    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", minors)
    with pytest.raises(HTTPException) as err:
        _propose(db)
    assert err.value.status_code == 403 and db[cpp.COLLECTION].rows == []


def test_a_reused_request_id_from_another_owner_is_refused(on):
    db = _seeded_db()
    db.seed("horses", [{"id": "horse-other", "barn_id": BARN, "owner_user_id": "owner-2"}])
    _propose(db)
    with pytest.raises(HTTPException) as err:
        _propose(db, owner=_user("owner-2", "horse_owner"))
    assert err.value.status_code == 409


def test_medication_is_management_only_and_hidden_from_trainers(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    pid = _propose(db, kind="medication", item_name="Bute paste", facilities_request_id="fac-med-0002")["proposal"]["id"]
    assert _client(db, TRAINER).get("/api/care/purchase-proposals").json()["items"] == []
    assert _client(db, TRAINER).post(f"/api/care/purchase-proposals/{pid}/decision",
                                     json={"decision": "decline", "reason": "x"}).status_code == 403
    assert [p["id"] for p in _client(db, MANAGER).get("/api/care/purchase-proposals").json()["items"]] == [pid]


def test_link_rules_decline_and_half_links(on, monkeypatch):
    _capture_audit(monkeypatch)
    db = _seeded_db()
    db.seed("task_templates", [{"id": "tpl-h2", "barn_id": BARN, "linked_horse_ids": ["horse-2"], "active": True},
                               {"id": "tpl-h1", "barn_id": BARN, "linked_horse_ids": ["horse-1"], "active": True},
                               {"id": "tpl-off", "barn_id": BARN, "linked_horse_ids": ["horse-2"], "active": False},
                               {"id": "tpl-meal-off", "barn_id": BARN, "feed_template_id": "meal-am",
                                "feed_horse_id": "horse-2", "active": False}])
    pid = _propose(db)["proposal"]["id"]
    client = _client(db, MANAGER)
    url = f"/api/care/purchase-proposals/{pid}/decision"
    assert client.post(url, json={"decision": "decline", "reason": "x", "linked_instruction_kind": "task_template",
                                  "linked_instruction_id": "tpl-h2"}).status_code == 422
    assert client.post(url, json={"decision": "accept", "reason": "x",
                                  "linked_instruction_kind": "task_template"}).status_code == 422
    assert client.post(url, json={"decision": "accept", "reason": "x", "linked_instruction_kind": "task_template",
                                  "linked_instruction_id": "tpl-h1"}).status_code == 422  # another horse's task
    assert client.post(url, json={"decision": "accept", "reason": "x", "linked_instruction_kind": "task_template",
                                  "linked_instruction_id": "tpl-off"}).status_code == 422  # switched off
    assert client.post(url, json={"decision": "accept", "reason": "x", "linked_instruction_kind": "feed_template",
                                  "linked_instruction_id": "meal-am"}).status_code == 422  # horse not on that meal
    ok = client.post(url, json={"decision": "accept", "reason": "x", "linked_instruction_kind": "task_template",
                                "linked_instruction_id": "tpl-h2"})
    assert ok.status_code == 200 and ok.json()["proposal"]["linked_instruction"]["id"] == "tpl-h2"
