"""FF-09-R007 / QR-063: routine instruction changes reviewed together, behind CARE_INSTRUCTION_REVIEWS_ENABLED.

Care and Safety review (24 Dec 2026, Q7): a new route through the existing review check; an urgent item is refused
(it is reviewed on its own); each item gets its own answer and one audit row. The first tests replace ``review`` and
the urgent read to pin the grouping itself, with no database; the last ones run the whole path on real MongoDB with
the review suite's own fixtures (skipped where none is reachable).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import care_instruction_reviews as cir
from routes.care_instruction_reviews import build_router

from .test_care_instruction_reviews import (  # noqa: F401  (db, on: fixtures)
    PROFILE, complete, db, h, on, run, task, urgent)

ROUTE = "/api/care/instruction-reviews/review-selected"
GROOM = {"id": "groom-1", "role": "groom", "barn_id": "barn-1", "full_name": "Pat Groom"}
OWNER = {"id": "owner-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Ola Owner"}


class Stubbed:
    """``review`` and the urgent read replaced: what the grouping asks of them, and what they answer."""

    def __init__(self, monkeypatch, *, urgent_on=(), refuse=None, replayed=(), crash_on=None):
        self.reviewed, self.urgent_reads = [], []
        refuse = refuse or {}

        async def horse(db, user, barn_id, horse_id):
            return {"id": horse_id, "barn_id": barn_id}

        async def unread_urgent(db, horse, version, *, worker_id=None, **_):
            self.urgent_reads.append((horse["id"], version, worker_id))
            return {worker_id: "2026-12-24T08:00:00+00:00"} if horse["id"] in urgent_on else {}

        async def review(db, user, barn_id, horse_id, version, now=None):
            if horse_id == crash_on:
                raise RuntimeError("the database went away")
            if horse_id in refuse:
                raise refuse[horse_id]
            self.reviewed.append((barn_id, horse_id, version, now))
            return {"replayed": horse_id in replayed, "review": {"horse_id": horse_id, "version": version,
                                                                  "status": "reviewed"}}

        monkeypatch.setattr(cir, "_horse", horse)
        monkeypatch.setattr(cir, "_unread_urgent", unread_urgent)
        monkeypatch.setattr(cir, "review", review)


def _client(monkeypatch, user=GROOM):
    audits = []

    async def record(**kwargs):
        audits.append(kwargs)

    monkeypatch.setattr("core.audit.record", record)

    async def current():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=object(), get_current_user=current), prefix="/api")
    return TestClient(app, raise_server_exceptions=False), audits


def _items(*pairs):
    return {"items": [{"horse_id": horse, "version": version} for horse, version in pairs]}


def test_each_routine_change_is_reviewed_as_if_sent_alone_and_answered_in_the_order_sent(monkeypatch):
    stub = Stubbed(monkeypatch)
    client, audits = _client(monkeypatch)
    r = client.post(ROUTE, json=_items(("star", 2), ("comet", 1)))
    assert r.status_code == 200, r.text
    assert [(a["horse_id"], a["version"], a["status"]) for a in r.json()["items"]] == [
        ("star", 2, "reviewed"), ("comet", 1, "reviewed")]
    assert [(b, horse, v) for b, horse, v, _ in stub.reviewed] == [("barn-1", "star", 2), ("barn-1", "comet", 1)]
    assert len({now for *_, now in stub.reviewed}) == 1   # one moment for the whole group
    # The urgent read is the hold's own, at the version picked, for this worker.
    assert stub.urgent_reads == [("star", 2, "groom-1"), ("comet", 1, "groom-1")]
    # One audit row per horse reviewed, the same row a single review writes, marked as picked together.
    assert [(a["action"], a["resource_id"], a["metadata"]) for a in audits] == [
        ("care.instruction_review.reviewed", "star", {"version": 2, "selected": True}),
        ("care.instruction_review.reviewed", "comet", {"version": 1, "selected": True})]


def test_an_urgent_change_is_refused_to_be_reviewed_alone_and_the_others_still_are(monkeypatch):
    stub = Stubbed(monkeypatch, urgent_on={"comet"})
    client, audits = _client(monkeypatch)
    r = client.post(ROUTE, json=_items(("star", 2), ("comet", 1), ("duke", 4)))
    assert r.status_code == 200, r.text
    answers = {a["horse_id"]: a for a in r.json()["items"]}
    assert answers["comet"]["status"] == "refused" and answers["comet"]["status_code"] == 409
    assert answers["comet"]["detail"] == {"code": cir.URGENT_ALONE,
                                          "message": "This change is urgent. Review it on its own."}
    assert "review" not in answers["comet"]
    assert [horse for _, horse, _, _ in stub.reviewed] == ["star", "duke"]   # never reviewed in the group
    assert [a["resource_id"] for a in audits] == ["star", "duke"]


def test_a_refusal_from_the_review_check_is_that_items_answer_alone(monkeypatch):
    moved = HTTPException(409, {"code": "instruction_version_superseded",
                                "message": "These instructions have changed again. Review the current version.",
                                "current_version": 3})
    stub = Stubbed(monkeypatch, refuse={"star": moved, "gone": HTTPException(404, "Horse not found")})
    client, audits = _client(monkeypatch)
    r = client.post(ROUTE, json=_items(("star", 2), ("gone", 1), ("comet", 1)))
    assert r.status_code == 200, r.text
    answers = {a["horse_id"]: a for a in r.json()["items"]}
    assert sorted(answers) == ["comet", "gone", "star"]   # each item has its own answer, a refusal stops none
    assert (answers["star"]["status"], answers["star"]["status_code"]) == ("refused", 409)
    assert answers["star"]["detail"]["current_version"] == 3
    assert (answers["gone"]["status"], answers["gone"]["detail"]) == ("refused", "Horse not found")
    assert answers["comet"]["status"] == "reviewed"
    assert [a["resource_id"] for a in audits] == ["comet"]


def test_a_replay_is_answered_as_one_and_writes_no_second_audit_row(monkeypatch):
    Stubbed(monkeypatch, replayed={"star"})
    client, audits = _client(monkeypatch)
    r = client.post(ROUTE, json=_items(("star", 2), ("comet", 1)))
    assert [a["status"] for a in r.json()["items"]] == ["replayed", "reviewed"]
    assert [a["resource_id"] for a in audits] == ["comet"]


def test_a_malformed_version_is_left_to_the_review_check_and_never_read_as_urgent(monkeypatch):
    bad = HTTPException(422, {"code": "instruction_version_invalid", "message": "Say which version you reviewed."})

    async def review(db, user, barn_id, horse_id, version, now=None):
        raise bad

    stub = Stubbed(monkeypatch)
    monkeypatch.setattr(cir, "review", review)
    client, _ = _client(monkeypatch)
    for version in ("2", True, 0, None):
        r = client.post(ROUTE, json={"items": [{"horse_id": "star", "version": version}]})
        assert r.json()["items"][0]["detail"]["code"] == "instruction_version_invalid", version
    assert stub.urgent_reads == []


@pytest.mark.parametrize("body", [
    {}, {"items": None}, {"items": []}, {"items": "star"}, {"items": [{"version": 1}]},
    {"items": [{"horse_id": "", "version": 1}]}, {"items": ["star"]},
    {"items": [{"horse_id": "star", "version": 1}, {"horse_id": "star", "version": 1}]},
    {"items": [{"horse_id": f"h{n}", "version": 1} for n in range(cir.SELECTED_MAX + 1)]},
], ids=["no-items", "null", "empty", "a-string", "no-horse", "blank-horse", "not-an-object", "twice", "too-many"])
def test_a_malformed_request_is_refused_whole_before_anything_is_reviewed(monkeypatch, body):
    stub = Stubbed(monkeypatch)
    client, audits = _client(monkeypatch)
    r = client.post(ROUTE, json=body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "instruction_reviews_invalid", r.text
    assert stub.reviewed == [] and stub.urgent_reads == [] and audits == []


def test_a_group_holds_at_most_fifty_changes():
    assert cir.SELECTED_MAX == 50


def test_someone_not_on_the_barn_staff_is_refused(monkeypatch):
    stub = Stubbed(monkeypatch)
    client, audits = _client(monkeypatch, user=OWNER)
    assert client.post(ROUTE, json=_items(("star", 2))).status_code == 403
    assert stub.reviewed == [] and audits == []


def test_a_review_already_made_keeps_its_audit_row_when_a_later_item_fails(monkeypatch):
    Stubbed(monkeypatch, crash_on="comet")
    client, audits = _client(monkeypatch)
    assert client.post(ROUTE, json=_items(("star", 2), ("comet", 1), ("duke", 4))).status_code == 500
    assert [a["resource_id"] for a in audits] == ["star"]


# ---------------- the whole path, on real MongoDB ----------------

DUKE_PROFILE = "/api/horse-ledger/h_duke/care-profile"


def _duke(db):
    db.horse_care_profiles.insert_one({"id": "hcp_duke", "horse_id": "h_duke", "barn_id": "barn_cir",
                                       "feeding": {"grain_feed_type": "Senior", "amount": "1 qt"}})


def _group(db, user, items):
    async def steps(as_, mdb):
        r = await as_(user, "post", ROUTE, json={"items": items})
        mine = (await as_(user, "get", "/api/care/instruction-reviews/mine")).json()["items"]
        return r, mine
    return run(db, steps)


def test_routine_changes_on_two_horses_are_reviewed_together_and_each_is_audited(client, on, db):
    _duke(db)
    task(db, "t_comet", user="groom_a")
    task(db, "t_duke", user="groom_a", horse="h_duke")
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}}).status_code == 200
    assert client.patch(DUKE_PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "2 qt"}}).status_code == 200
    r, mine = _group(db, "groom_a", [{"horse_id": "h_comet", "version": 1}, {"horse_id": "h_duke", "version": 1}])
    assert r.status_code == 200, r.text
    assert [(a["horse_id"], a["status"]) for a in r.json()["items"]] == [("h_comet", "reviewed"), ("h_duke", "reviewed")]
    assert mine == []
    rows = list(db.audit_log.find({"action": "care.instruction_review.reviewed"}, {"_id": 0}))
    assert sorted(row["resource_id"] for row in rows) == ["h_comet", "h_duke"]
    for horse in ("h_comet", "h_duke"):
        assert db.care_instruction_reviews.find_one({"worker_id": "groom_a", "horse_id": horse})["status"] == "reviewed"


def test_an_urgent_change_is_refused_in_a_group_and_still_holds_done_until_reviewed_alone(client, on, db):
    _duke(db)
    task(db, "t_comet", user="groom_a")
    task(db, "t_duke", user="groom_a", horse="h_duke")
    urgent(client)
    assert client.patch(DUKE_PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "2 qt"}}).status_code == 200
    r, mine = _group(db, "groom_a", [{"horse_id": "h_comet", "version": 1}, {"horse_id": "h_duke", "version": 1}])
    answers = {a["horse_id"]: a for a in r.json()["items"]}
    assert answers["h_comet"]["status"] == "refused" and answers["h_comet"]["detail"]["code"] == cir.URGENT_ALONE
    assert answers["h_duke"]["status"] == "reviewed"
    assert [(m["horse_id"], m["urgent"]) for m in mine] == [("h_comet", True)]
    assert complete(client, "groom_a", "t_comet", "cir-group-0001").status_code == 409
    assert db.audit_log.count_documents({"action": "care.instruction_review.reviewed"}) == 1

    async def alone(as_, mdb):
        return await as_("groom_a", "post", "/api/care/instruction-reviews/horses/h_comet/review", json={"version": 1})
    assert run(db, alone).status_code == 200
    task(db, "t_comet2", user="groom_a")
    assert complete(client, "groom_a", "t_comet2", "cir-group-0002").status_code == 200


def test_a_routine_change_still_carrying_an_unread_urgent_one_is_refused_too(client, on, db):
    task(db, "t_comet", user="groom_a")
    urgent(client)
    assert client.patch(PROFILE, headers=h("mgr_cir"), json={"turnout": {"buddies": "Juno"}}).status_code == 200
    r, mine = _group(db, "groom_a", [{"horse_id": "h_comet", "version": 2}])
    item = r.json()["items"][0]
    assert (item["status"], (item.get("detail") or {}).get("code")) == ("refused", cir.URGENT_ALONE)
    assert [(m["version"], m["urgent"]) for m in mine] == [(2, True)]
    assert db.care_instruction_reviews.find_one({"worker_id": "groom_a", "version": 2})["status"] == "open"


def test_a_stale_pick_in_a_group_is_refused_as_superseded_and_names_the_current_version(client, on, db):
    task(db, "t_comet", user="groom_a")
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "3 qt"}})
    client.patch(PROFILE, headers=h("mgr_cir"), json={"feeding": {"amount": "4 qt"}})
    r, mine = _group(db, "groom_a", [{"horse_id": "h_comet", "version": 1}])
    detail = r.json()["items"][0]["detail"]
    assert (detail["code"], detail["current_version"]) == ("instruction_version_superseded", 2)
    assert [m["version"] for m in mine] == [2]
    assert db.audit_log.count_documents({"action": "care.instruction_review.reviewed"}) == 0


def test_the_route_is_in_the_review_router_so_it_is_mounted_only_with_the_switch_on():
    paths = {route.path for route in build_router(db=object(), get_current_user=lambda: None).routes}
    assert "/care/instruction-reviews/review-selected" in paths
    server = (Path(__file__).resolve().parents[1] / "server.py").read_text()
    gate = server.index("if _care_instruction_reviews.enabled():")
    assert server.index("build_care_instruction_reviews_router(", gate) > gate
