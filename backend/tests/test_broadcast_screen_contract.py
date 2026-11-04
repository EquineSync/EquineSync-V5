"""The broadcast screens are tested against what the routes really return (lead, 4 Nov 2026).

Slice 1 of the screens read bare arrays while the routes wrapped them, and its tests passed because hand-written mocks
made the same mistake. So this test drives the real routes on real Mongo and compares each response's shape with
frontend/src/pages/__fixtures__/broadcast_routes.json, the file the Jest tests take their responses from. If a route
changes shape this fails, and the screens' tests move with it. To regenerate after a deliberate change:
  UPDATE_BROADCAST_FIXTURE=1 python -m pytest backend/tests/test_broadcast_screen_contract.py
"""
import json
import os
from pathlib import Path

from test_broadcast_audiences import on_mongo  # noqa: F401

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "__fixtures__" / "broadcast_routes.json"


def shape(value):
    """The keys and kinds of a response, not its values."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


def test_the_screens_fixture_is_what_the_routes_return(on_mongo):  # noqa: F811
    captured = {}

    async def scenario(db, as_):
        api = as_("mgr")

        async def keep(name, response, expected=200):
            assert response.status_code == expected, f"{name}: {response.text}"
            captured[name] = response.json()
            return captured[name]
        await keep("people", await api.get("/api/broadcasts/people"))
        everyone = {"kind": "facility_clients"}
        review = await keep("review", await api.post("/api/broadcasts/audience-review", json={"criteria": everyone}))
        named = {"kind": "named", "user_ids": ["owner-1", "owner-2"]}
        review_named = (await api.post("/api/broadcasts/audience-review", json={"criteria": named})).json()
        await keep("review_someone_out_of_reach", await api.post("/api/broadcasts/audience-review", json={
            "criteria": {"kind": "named", "user_ids": ["owner-1", "not-a-client"]}}))
        saved = await keep("saved", await api.post("/api/broadcast-audiences", json={
            "name": "Two owners", "criteria": named, "review_token": review_named["review_token"]}))
        await keep("saved_list", await api.get("/api/broadcast-audiences"))
        await db.broadcast_audiences.update_one({"id": saved["id"]}, {"$set": {"reviewed_member_ids": ["owner-1"]}})
        saved_review = await keep("saved_review", await api.get(f"/api/broadcast-audiences/{saved['id']}/review"))
        await keep("saved_confirm", await api.post(f"/api/broadcast-audiences/{saved['id']}/confirm-review",
                                                   json={"review_token": saved_review["review_token"]}))
        await keep("saved_archive", await api.post(f"/api/broadcast-audiences/{saved['id']}/archive"))
        sent = await keep("sent_one", await api.post("/api/broadcasts", json={
            "subject": "Arena closed Saturday", "body": "Footing work.", "criteria": everyone,
            "review_token": review["review_token"], "request_id": "req-000001"}))
        stale = await api.post("/api/broadcasts", json={"subject": "Again", "body": "Again", "criteria": everyone,
                                                        "review_token": "0" * 64, "request_id": "req-000002"})
        await keep("send_stale", stale, 409)
        await keep("handler_added", await api.post(f"/api/broadcasts/{sent['id']}/handlers", json={
            "user_id": "trainer-1", "action": "add", "reason": "Covers the arena."}))
        owner = as_("owner-1")
        reply = (await owner.post(f"/api/broadcasts/received/{sent['id']}/replies", json={"body": "Thanks", "request_id": "rep-000001"})).json()
        api = as_("mgr")
        await keep("sent_list", await api.get("/api/broadcasts/sent"))
        await keep("threads", await api.get("/api/broadcast-threads", params={"broadcast_id": sent["id"]}))
        await keep("thread", await api.get(f"/api/broadcast-threads/{reply['id']}"))
        as_("owner-1")
        await keep("received_list", await api.get("/api/broadcasts/received"))
        await keep("received_one", await api.get(f"/api/broadcasts/received/{sent['id']}"))
    on_mongo(scenario)
    if os.environ.get("UPDATE_BROADCAST_FIXTURE"):
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_the_people_list_offers_only_who_a_send_would_accept(on_mongo):  # noqa: F811
    async def scenario(db, as_):
        manager = await as_("mgr").get("/api/broadcasts/people")
        assert manager.status_code == 200
        assert manager.headers["cache-control"] == "no-store, private"
        body = manager.json()
        assert body["scope"] == "facility"
        assert {row["user_id"] for row in body["staff"]} == {"mgr", "trainer-1", "groom-1"}
        assert "vet-1" not in {row["user_id"] for row in body["clients"]}
        assert set(body["clients"][0]) == {"user_id", "name"}

        trainer = (await as_("trainer-1").get("/api/broadcasts/people")).json()
        assert trainer["scope"] == "program"
        assert {row["user_id"] for row in trainer["clients"]} == {"owner-1", "teen-1"}   # their horse and their live lesson

        # Everyone offered is accepted, and no one else: a named review leaves nobody out.
        named = {"kind": "named", "user_ids": [row["user_id"] for row in trainer["clients"]]}
        reviewed = (await as_("trainer-1").post("/api/broadcasts/audience-review", json={"criteria": named})).json()
        assert reviewed["not_eligible_user_ids"] == []

        assert (await as_("groom-1").get("/api/broadcasts/people")).status_code == 403
        assert (await as_("owner-1").get("/api/broadcasts/people")).status_code == 403
    on_mongo(scenario)


def test_the_people_list_is_not_there_with_the_switch_off(on_mongo, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
        assert (await as_("mgr").get("/api/broadcasts/people")).status_code == 404
    on_mongo(scenario)
