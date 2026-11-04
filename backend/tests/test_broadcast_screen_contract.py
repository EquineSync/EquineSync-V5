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


def test_who_belongs_to_the_barn_is_the_one_rule_for_the_list_and_the_send(on_mongo):  # noqa: F811
    """Closed, role-suspended and moved people are neither offered nor reached, and a guest client is."""
    async def scenario(db, as_):
        await db.users.update_one({"id": "owner-1"}, {"$set": {"account_status": "closed"}})
        await db.users.update_one({"id": "owner-2"}, {"$set": {"role_status": "suspended"}})
        # Moved to barn-b: the corrected row keeps account_id, and its own barn_id wins (F-30-10).
        await db.users.insert_one({"id": "moved", "role": "horse_owner", "barn_id": "barn-b", "full_name": "Moved"})
        await db.account_memberships.insert_one({"id": "m-moved", "user_id": "moved", "account_type": "facility", "barn_id": "barn-b",
                                                 "account_id": "barn-a", "role": "horse_owner", "role_status": "active",
                                                 "membership_status": "active"})
        # Lives at barn-b, a client here by membership.
        await db.users.insert_one({"id": "guest", "role": "trainer", "barn_id": "barn-b", "full_name": "Guest"})
        await db.account_memberships.insert_one({"id": "m-guest", "user_id": "guest", "account_type": "facility", "barn_id": "barn-a",
                                                 "account_id": "barn-a", "role": "horse_owner", "role_status": "active",
                                                 "membership_status": "active"})
        # Still homed here, but their only row moved: a stale account_id doesn't keep them.
        await db.users.insert_one({"id": "homer", "role": "horse_owner", "barn_id": "barn-a", "full_name": "Homer"})
        await db.account_memberships.insert_one({"id": "m-homer", "user_id": "homer", "account_type": "facility", "barn_id": "barn-b",
                                                 "account_id": "barn-a", "role": "horse_owner", "role_status": "active",
                                                 "membership_status": "active"})
        api = as_("mgr")
        offered = {row["user_id"] for row in (await api.get("/api/broadcasts/people")).json()["clients"]}
        assert offered == {"aunt-1", "guest", "kid-1", "mom-1", "teen-1"}
        everyone = (await api.post("/api/broadcasts/audience-review", json={"criteria": {"kind": "facility_clients"}})).json()
        assert {row["user_id"] for row in everyone["recipients"]} == {"aunt-1", "guest", "mom-1", "teen-1"}
        out = {"kind": "named", "user_ids": ["owner-1", "owner-2", "moved"]}
        named = (await api.post("/api/broadcasts/audience-review", json={"criteria": out})).json()
        assert sorted(named["not_eligible_user_ids"]) == ["moved", "owner-1", "owner-2"]
        assert named["count"] == 0
    on_mongo(scenario)


def test_anyone_on_the_staff_list_can_be_made_a_handler(on_mongo):  # noqa: F811
    async def scenario(db, as_):
        # Their home role elsewhere is a client's. They work here by membership.
        await db.users.insert_one({"id": "guest-t", "role": "horse_owner", "barn_id": "barn-b", "full_name": "Guest"})
        await db.account_memberships.insert_one({"id": "m-guest-t", "user_id": "guest-t", "account_type": "facility", "barn_id": "barn-a",
                                                 "account_id": "barn-a", "role": "trainer", "role_status": "active",
                                                 "membership_status": "active"})
        api = as_("mgr")
        staff = {row["user_id"] for row in (await api.get("/api/broadcasts/people")).json()["staff"]}
        assert staff == {"mgr", "trainer-1", "groom-1", "guest-t"}
        review = (await api.post("/api/broadcasts/audience-review", json={"criteria": {"kind": "facility_clients"}})).json()
        sent = (await api.post("/api/broadcasts", json={"subject": "S", "body": "B", "criteria": review["criteria"],
                                                        "review_token": review["review_token"], "request_id": "req-000009"})).json()
        for uid in staff - {"mgr"}:
            added = await api.post(f"/api/broadcasts/{sent['id']}/handlers", json={"user_id": uid, "action": "add", "reason": "Covering"})
            assert added.status_code == 200, added.text
        refused = await api.post(f"/api/broadcasts/{sent['id']}/handlers", json={"user_id": "owner-1", "action": "add", "reason": "Covering"})
        assert refused.status_code == 422
        # Their row ended, though their home barn is still this one: they can't act, so they aren't offered.
        await db.account_memberships.update_many({"user_id": "groom-1"}, {"$set": {"membership_status": "ended"}})
        assert "groom-1" not in {row["user_id"] for row in (await api.get("/api/broadcasts/people")).json()["staff"]}
        ended = await api.post(f"/api/broadcasts/{sent['id']}/handlers", json={"user_id": "groom-1", "action": "add", "reason": "Covering"})
        assert ended.status_code == 422
    on_mongo(scenario)


def test_a_barn_too_large_to_review_can_still_name_people(on_mongo, monkeypatch):  # noqa: F811
    async def scenario(db, as_):
        monkeypatch.setattr("core.broadcast_audiences.MAX_CANDIDATES", 2)
        api = as_("mgr")
        everyone = await api.post("/api/broadcasts/audience-review", json={"criteria": {"kind": "facility_clients"}})
        assert everyone.status_code == 422
        people = await api.get("/api/broadcasts/people")
        assert people.status_code == 200
        assert len(people.json()["clients"]) > 2
        named = {"kind": "named", "user_ids": [row["user_id"] for row in people.json()["clients"][:1]]}
        assert (await api.post("/api/broadcasts/audience-review", json={"criteria": named})).status_code == 200
    on_mongo(scenario)


def test_the_rule_stays_a_row_rule_so_no_real_client_is_dropped(on_mongo):  # noqa: F811
    async def scenario(db, as_):
        # A trainer here who owns a horse here: the home role would hide the row they hold as an owner.
        await db.users.insert_one({"id": "trainer-owner", "role": "trainer", "barn_id": "barn-a", "full_name": "Trainer Owner"})
        await db.account_memberships.insert_one({"id": "m-to", "user_id": "trainer-owner", "account_type": "facility", "barn_id": "barn-a",
                                                 "account_id": "barn-a", "role": "horse_owner", "role_status": "active",
                                                 "membership_status": "active"})
        await db.users.update_one({"id": "owner-1"}, {"$unset": {"role": ""}})   # older rows may have no role at all
        # A home client with no row is not added: they are reached through a mirror row, as before.
        await db.users.insert_one({"id": "no-row", "role": "horse_owner", "barn_id": "barn-a", "full_name": "No Row"})
        clients = {row["user_id"] for row in (await as_("mgr").get("/api/broadcasts/people")).json()["clients"]}
        assert {"trainer-owner", "owner-1"} <= clients
        assert "no-row" not in clients
    on_mongo(scenario)


def test_a_handler_or_sender_who_moved_barns_loses_the_barn_s_private_replies(on_mongo):  # noqa: F811
    async def scenario(db, as_):
        manager = as_("mgr")
        review = (await manager.post("/api/broadcasts/audience-review", json={"criteria": {"kind": "facility_clients"}})).json()
        sent = (await manager.post("/api/broadcasts", json={"subject": "S", "body": "B", "criteria": review["criteria"],
                                                            "review_token": review["review_token"], "request_id": "req-000010"})).json()
        added = await manager.post(f"/api/broadcasts/{sent['id']}/handlers", json={"user_id": "trainer-1", "action": "add", "reason": "Covering"})
        assert added.status_code == 200
        owner = as_("owner-1")
        thread = (await owner.post(f"/api/broadcasts/received/{sent['id']}/replies", json={"body": "Private", "request_id": "rep-000010"})).json()
        trainer = as_("trainer-1")
        assert (await trainer.get(f"/api/broadcast-threads/{thread['id']}")).status_code == 200

        # Corrected rows keep their account_id, and the home barn stays until someone moves it.
        await db.account_memberships.update_many({"user_id": {"$in": ["trainer-1", "mgr"]}}, {"$set": {"barn_id": "barn-b"}})
        assert (await trainer.get(f"/api/broadcast-threads/{thread['id']}")).status_code == 404
        assert (await trainer.get("/api/broadcast-threads", params={"broadcast_id": sent["id"]})).json()["threads"] == []
        assert (await trainer.post(f"/api/broadcast-threads/{thread['id']}/messages", json={"body": "Hi", "request_id": "rep-000011"})).status_code == 404
        assert (await as_("mgr").get("/api/broadcasts/people")).status_code == 403
    on_mongo(scenario)
