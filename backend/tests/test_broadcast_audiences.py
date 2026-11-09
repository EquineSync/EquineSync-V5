"""FF-28-R004 / FF-28-R005: broadcast audiences are reviewed, recomputed and never sent.

Real MongoDB, behind COMMS_FEATURES=broadcasts. Managers address every current
client of their barn, trainers only their own program's clients, grooms none.
Named people outside that set are reported, never added. The FD-2026-09-09-16
minor rules apply, a guardian stop-contact request holds that minor out, and a
saved audience shows what changed before it can be accepted again.
"""
import asyncio
import uuid

import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs

BARN = "barn-a"
PEOPLE = {
    "mgr": "barn_manager", "trainer-1": "trainer", "groom-1": "groom",
    "owner-1": "horse_owner", "owner-2": "horse_owner", "owner-3": "horse_owner",
    "teen-1": "rider", "kid-1": "rider", "aunt-1": "parent", "mom-1": "parent", "vet-1": "veterinarian",
}


def user(uid, role=None, barn=BARN, **extra):
    return {"id": uid, "role": role or PEOPLE[uid], "barn_id": barn, "full_name": uid.title(), **extra}


def membership(uid, role=None, barn=BARN, **extra):
    return {"id": f"m-{uid}-{barn}", "user_id": uid, "account_type": "facility", "barn_id": barn, "account_id": barn,
            "role": role or PEOPLE[uid], "role_status": "active", "membership_status": "active", **extra}


def world():
    users = [user(uid) for uid in PEOPLE] + [user("owner-3", account_status="suspended"),
                                             user("far-owner", "horse_owner", barn="barn-b")]
    users = list({u["id"]: u for u in users}.values())
    return {
        # Founder C47: the manager runs a training program here, so the minor rules apply as before; a manager
        # without one reaches a minor's guardians instead (test_c47_minor_sender_policy).
        "training_program_runners": [{"_id": f"tpr:{BARN}:mgr", "barn_id": BARN, "user_id": "mgr", "on": True, "version": 1}],
        "users": users,
        "account_memberships": [membership(uid) for uid in PEOPLE] + [membership("far-owner", "horse_owner", "barn-b")],
        "horses": [{"id": "h-1", "barn_id": BARN, "name": "Halo", "owner_id": "owner-1", "trainer_id": "trainer-1"},
                   {"id": "h-2", "barn_id": BARN, "name": "Mercury", "owner_id": "owner-2"}],
        "riders": [{"id": "r-teen", "barn_id": BARN, "user_id": "teen-1"}, {"id": "r-kid", "barn_id": BARN, "user_id": "kid-1"}],
        "lessons": [{"id": "l-1", "barn_id": BARN, "rider_id": "r-teen", "trainer_id": "trainer-1"},
                    {"id": "l-2", "barn_id": BARN, "rider_id": "r-kid", "trainer_id": "trainer-1", "cancelled": True}],
        "student_profiles": [{"id": "sp-teen", "barn_id": BARN, "user_id": "teen-1", "minor_status": "minor_13_to_17"},
                             {"id": "sp-kid", "barn_id": BARN, "user_id": "kid-1", "minor_status": "under_13"}],
        "guardian_links": [
            {"id": "gl-1", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1",
             "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1},
            {"id": "gl-2", "barn_id": BARN, "student_profile_id": "sp-kid", "guardian_user_id": "mom-1",
             "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1}],
    }


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts,minor_sender_policy")

    async def no_audit(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", no_audit)

    def run(scenario, extra=None):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_broadcast_audiences_test_" + uuid.uuid4().hex]
            try:
                seed = world()
                for name, rows in (extra or {}).items():
                    seed.setdefault(name, []).extend(rows)
                for name, rows in seed.items():
                    await db[name].insert_many([dict(r) for r in rows])
                acting = {"user": None}
                from routes.broadcast_audiences import build_router
                from routes.broadcasts import build_router as build_broadcasts
                app = FastAPI()
                app.include_router(build_router(db, lambda: acting["user"]), prefix="/api")
                app.include_router(build_broadcasts(db, lambda: acting["user"]), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    def as_(uid):
                        acting["user"] = next(u for u in seed["users"] if u["id"] == uid)
                        return api
                    await scenario(db, as_)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def ids(review):
    return [r["user_id"] for r in review["recipients"]]


async def review(api, criteria):
    return await api.post("/api/broadcasts/audience-review", json={"criteria": criteria})


def test_a_manager_reviews_every_current_client_with_the_minor_rules_applied_and_nothing_sent(on_mongo):
    async def scenario(db, as_):
        r = await review(as_("mgr"), {"kind": "facility_clients"})
        assert r.status_code == 200, r.text
        body = r.json()
        # kid-1 (under 13) is replaced by mom-1; teen-1 keeps their place with aunt-1 copied;
        # the suspended owner, the other barn's owner, the vet and staff are not clients.
        assert ids(body) == ["aunt-1", "mom-1", "owner-1", "owner-2", "teen-1"]
        # Both guardians are clients already, so no copy had to be added.
        assert body["count"] == 5 and body["minor_rule"] == {"held": 1, "guardian_copies": 0, "through_guardians": 0}
        assert body["channels"] == ["in_app"] and body["held_channels"] == ["email", "sms"]
        assert body["delivery"] == "not_sent" and body["recipients_visible_to_each_other"] is False
        assert len(body["review_token"]) == 64
        assert r.headers["cache-control"] == "no-store, private"
        assert await db.notifications.count_documents({}) == 0 and await db.messages.count_documents({}) == 0
    on_mongo(scenario)


def test_a_trainer_reaches_only_their_own_program_clients(on_mongo):
    async def scenario(db, as_):
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        # owner-1's horse is trained by trainer-1; teen-1 rides with them (aunt-1 copied);
        # owner-2 is not theirs, and the cancelled lesson does not make kid-1 a client.
        assert ids(body) == ["aunt-1", "owner-1", "teen-1"]
        assert body["minor_rule"] == {"held": 0, "guardian_copies": 1, "through_guardians": 0}  # aunt-1 added as teen-1's guardian
        r = await review(as_("trainer-1"), {"kind": "facility_clients"})
        assert r.status_code == 403
    on_mongo(scenario)


@pytest.mark.parametrize("who", ["groom-1", "owner-1", "vet-1"])
def test_roles_without_a_client_audience_are_refused(on_mongo, who):
    async def scenario(db, as_):
        r = await review(as_(who), {"kind": "program_clients"})
        assert r.status_code == 403
    on_mongo(scenario)


def test_a_sender_whose_membership_has_ended_is_refused(on_mongo):
    async def scenario(db, as_):
        await db.account_memberships.update_one({"user_id": "mgr"}, {"$set": {"membership_status": "ended"}})
        assert (await review(as_("mgr"), {"kind": "facility_clients"})).status_code == 403
    on_mongo(scenario)


def test_named_people_outside_the_eligible_set_are_reported_never_added(on_mongo):
    async def scenario(db, as_):
        body = (await review(as_("trainer-1"), {"kind": "named",
                                                "user_ids": ["owner-1", "owner-2", "far-owner", "vet-1"]})).json()
        assert ids(body) == ["owner-1"]
        assert body["not_eligible_user_ids"] == ["far-owner", "owner-2", "vet-1"]
    on_mongo(scenario)


def test_a_guardian_stop_contact_request_holds_that_minor_out_without_refusing_everyone(on_mongo):
    restriction = {"id": "rx-1", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1", "scope": "adult",
                   "adult_user_id": "trainer-1", "barn_id": BARN, "status": "active"}

    async def scenario(db, as_):
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert ids(body) == ["owner-1"] and body["held_by_guardian_restriction"] == 1
        # The restriction names the trainer only; the manager still reaches teen-1.
        assert "teen-1" in ids((await review(as_("mgr"), {"kind": "facility_clients"})).json())
    on_mongo(scenario, extra={"minor_contact_restrictions": [restriction]})


@pytest.mark.parametrize("criteria", [{"kind": "everyone"}, {"kind": "named", "user_ids": []},
                                      {"kind": "facility_clients", "user_ids": ["owner-1"]}, {"kind": "named"}])
def test_malformed_criteria_are_refused(on_mongo, criteria):
    async def scenario(db, as_):
        assert (await review(as_("mgr"), criteria)).status_code == 422
    on_mongo(scenario)


def test_the_switch_off_hides_every_route(on_mongo, monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES")

    async def scenario(db, as_):
        api = as_("mgr")
        assert (await review(api, {"kind": "facility_clients"})).status_code == 404
        assert (await api.get("/api/broadcast-audiences")).status_code == 404
    on_mongo(scenario)


def test_a_saved_audience_is_recomputed_and_a_changed_set_must_be_reviewed_again(on_mongo):
    async def scenario(db, as_):
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        stale = await api.post("/api/broadcast-audiences", json={"name": "All clients", "criteria": first["criteria"],
                                                                 "review_token": "0" * 64})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "audience_changed"
        saved = (await api.post("/api/broadcast-audiences", json={"name": "All clients", "criteria": first["criteria"],
                                                                  "review_token": first["review_token"]})).json()
        assert saved["reviewed_count"] == 5 and "reviewed_member_ids" not in saved
        unchanged = (await api.get(f"/api/broadcast-audiences/{saved['id']}/review")).json()
        assert unchanged["review_required"] is False
        # A new client joins and another leaves.
        await db.users.insert_one(user("owner-4", "horse_owner"))
        await db.account_memberships.insert_one(membership("owner-4", "horse_owner"))
        await db.account_memberships.update_one({"user_id": "owner-2"}, {"$set": {"membership_status": "ended"}})
        changed = (await api.get(f"/api/broadcast-audiences/{saved['id']}/review")).json()
        assert changed["review_required"] is True
        assert changed["added_user_ids"] == ["owner-4"] and changed["removed_user_ids"] == ["owner-2"]
        old = await api.post(f"/api/broadcast-audiences/{saved['id']}/confirm-review",
                             json={"review_token": unchanged["review_token"]})
        assert old.status_code == 409
        ok = await api.post(f"/api/broadcast-audiences/{saved['id']}/confirm-review",
                            json={"review_token": changed["review_token"]})
        assert ok.status_code == 200 and ok.json()["reviewed_count"] == 5
        again = (await api.get(f"/api/broadcast-audiences/{saved['id']}/review")).json()
        assert again["review_required"] is False
    on_mongo(scenario)


def test_a_saved_audience_is_private_to_its_sender(on_mongo):
    async def scenario(db, as_):
        api = as_("trainer-1")
        first = (await review(api, {"kind": "program_clients"})).json()
        saved = (await api.post("/api/broadcast-audiences", json={"name": "Mine", "criteria": first["criteria"],
                                                                  "review_token": first["review_token"]})).json()
        other = as_("mgr")
        assert (await other.get(f"/api/broadcast-audiences/{saved['id']}/review")).status_code == 404
        assert (await other.post(f"/api/broadcast-audiences/{saved['id']}/archive")).status_code == 404
        assert (await other.get("/api/broadcast-audiences")).json() == {"audiences": []}
        mine = as_("trainer-1")
        assert [a["id"] for a in (await mine.get("/api/broadcast-audiences")).json()["audiences"]] == [saved["id"]]
        assert (await mine.post(f"/api/broadcast-audiences/{saved['id']}/archive")).status_code == 200
        assert (await mine.get("/api/broadcast-audiences")).json() == {"audiences": []}
    on_mongo(scenario)


def test_the_assembled_app_serves_the_routes_behind_the_facility_dependencies(app):
    import server

    paths = {r.path: r for r in app.routes if getattr(r, "path", "").startswith("/api/broadcast")}
    assert {"/api/broadcasts/audience-review", "/api/broadcast-audiences",
            "/api/broadcast-audiences/{audience_id}/review"} <= set(paths)
    assert all(dep in paths["/api/broadcasts/audience-review"].dependencies for dep in server.PRODUCT_FACILITY_DEPS)


def test_a_trainers_link_to_someone_who_is_not_a_client_of_this_barn_grants_no_reach(on_mongo):
    extra = {"horses": [{"id": "h-3", "barn_id": BARN, "name": "Stray", "owner_id": "far-owner", "trainer_id": "trainer-1"}],
             "riders": [{"id": "r-vet", "barn_id": BARN, "user_id": "vet-1"}],
             "lessons": [{"id": "l-3", "barn_id": BARN, "rider_id": "r-vet", "trainer_id": "trainer-1"}]}

    async def scenario(db, as_):
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "far-owner" not in ids(body) and "vet-1" not in ids(body)
        assert ids(body) == ["aunt-1", "owner-1", "teen-1"]
    on_mongo(scenario, extra=extra)


def test_a_saved_audience_changed_by_another_request_mid_confirm_is_refused(on_mongo, monkeypatch, mongo_client):
    async def scenario(db, as_):
        from core import broadcast_audiences as core
        api = as_("mgr")
        first = (await review(api, {"kind": "facility_clients"})).json()
        saved = (await api.post("/api/broadcast-audiences", json={"name": "All", "criteria": first["criteria"],
                                                                  "review_token": first["review_token"]})).json()
        current = (await api.get(f"/api/broadcast-audiences/{saved['id']}/review")).json()
        real = core.compute

        async def racing(*args, **kwargs):
            result = await real(*args, **kwargs)
            mongo_client[db.name][core.COLLECTION].update_one(
                {"id": saved["id"]}, {"$set": {"updated_at": "2099-01-01T00:00:00+00:00"}})
            return result
        monkeypatch.setattr(core, "compute", racing)
        r = await api.post(f"/api/broadcast-audiences/{saved['id']}/confirm-review",
                           json={"review_token": current["review_token"]})
        assert r.status_code == 409
    on_mongo(scenario)


def test_deleted_lessons_and_archived_horses_grant_a_trainer_no_reach(on_mongo):
    async def scenario(db, as_):
        await db.lessons.update_one({"id": "l-1"}, {"$set": {"deleted_at": "2026-10-20T00:00:00Z"}})
        await db.horses.update_one({"id": "h-1"}, {"$set": {"archived_at": "2026-10-20T00:00:00Z"}})
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert ids(body) == []
    on_mongo(scenario)


def test_a_listed_owner_stays_in_the_audience_even_on_the_removed_list(on_mongo):
    async def scenario(db, as_):
        await db.lessons.update_one({"id": "l-1"}, {"$set": {"deleted_at": "2026-10-20T00:00:00Z"}})
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": ["owner-1"]}})
        assert ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json()) == ["owner-1"]
    on_mongo(scenario)


def test_a_teen_with_no_current_guardian_is_held_not_reached_alone(on_mongo):
    async def scenario(db, as_):
        await db.guardian_links.update_one({"id": "gl-1"}, {"$set": {"status": "revoked"}})
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        assert "teen-1" not in ids(body) and ids(body) == ["owner-1"]
        assert body["minor_rule"]["held"] == 1
    on_mongo(scenario)


def test_a_guardian_withheld_by_a_protected_report_is_dropped_even_when_named(on_mongo, monkeypatch):
    """HLF-115 (lead review): a named audience of the teen and aunt-1, who is
    withheld for the teen by an open protected report, reached aunt-1."""
    second = {"id": "gl-3", "barn_id": BARN, "student_profile_id": "sp-teen", "guardian_user_id": "mom-1",
              "status": "active", "authority_scopes": ["COMMUNICATION"], "version": 1}

    async def withheld(db, student_profile_id):
        return {"aunt-1"} if student_profile_id == "sp-teen" else set()
    monkeypatch.setattr("core.safeguarding.guardian_notice_exceptions", withheld)

    async def scenario(db, as_):
        body = (await review(as_("mgr"), {"kind": "named", "user_ids": ["teen-1", "aunt-1", "owner-1"]})).json()
        assert ids(body) == ["mom-1", "owner-1", "teen-1"], body
        assert "aunt-1" not in ids((await review(as_("mgr"), {"kind": "facility_clients"})).json())
    on_mongo(scenario, extra={"guardian_links": [second]})


def test_a_barn_wide_stop_contact_request_holds_the_minor_but_their_guardian_is_still_a_client(on_mongo):
    restriction = {"id": "rx-2", "student_profile_id": "sp-teen", "guardian_user_id": "aunt-1", "scope": "organization",
                   "barn_id": BARN, "status": "active"}

    async def scenario(db, as_):
        body = (await review(as_("mgr"), {"kind": "facility_clients"})).json()
        assert "teen-1" not in ids(body) and "aunt-1" in ids(body)
        assert body["held_by_guardian_restriction"] == 1
    on_mongo(scenario, extra={"minor_contact_restrictions": [restriction]})


def test_management_cannot_use_a_narrower_program_label_for_the_whole_barn(on_mongo):
    async def scenario(db, as_):
        assert (await review(as_("mgr"), {"kind": "program_clients"})).status_code == 422
    on_mongo(scenario)


def test_an_audience_past_its_bounds_is_refused_not_reviewed_partially(on_mongo, monkeypatch):
    from core import broadcast_audiences as core

    async def scenario(db, as_):
        monkeypatch.setattr(core, "MAX_CANDIDATES", 2)
        r = await review(as_("mgr"), {"kind": "facility_clients"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "audience_too_large"
        monkeypatch.setattr(core, "MAX_CANDIDATES", 1000)
        monkeypatch.setattr(core, "SOURCE_CAP", 3)
        r = await review(as_("mgr"), {"kind": "facility_clients"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "audience_too_large"
    on_mongo(scenario)


def test_saved_audiences_are_capped_per_sender_and_a_token_for_other_criteria_is_refused(on_mongo, monkeypatch):
    from core import broadcast_audiences as core

    async def scenario(db, as_):
        api = as_("mgr")
        everyone = (await review(api, {"kind": "facility_clients"})).json()
        one = (await review(api, {"kind": "named", "user_ids": ["owner-1"]})).json()
        saved = (await api.post("/api/broadcast-audiences", json={"name": "One", "criteria": one["criteria"],
                                                                  "review_token": one["review_token"]})).json()
        wrong = await api.post(f"/api/broadcast-audiences/{saved['id']}/confirm-review",
                               json={"review_token": everyone["review_token"]})
        assert wrong.status_code == 409
        monkeypatch.setattr(core, "MAX_SAVED", 1)
        again = await api.post("/api/broadcast-audiences", json={"name": "All", "criteria": everyone["criteria"],
                                                                 "review_token": everyone["review_token"]})
        assert again.status_code == 422
    on_mongo(scenario)


def test_a_small_named_audience_still_works_in_a_barn_past_the_whole_barn_bound(on_mongo, monkeypatch):
    from core import broadcast_audiences as core

    async def scenario(db, as_):
        monkeypatch.setattr(core, "MAX_CANDIDATES", 1)
        assert (await review(as_("mgr"), {"kind": "facility_clients"})).status_code == 422
        # The bound is for whole-barn and whole-program audiences; naming two people is fine.
        body = (await review(as_("mgr"), {"kind": "named", "user_ids": ["owner-1", "owner-2"]})).json()
        assert ids(body) == ["owner-1", "owner-2"]
        # A trainer's small program is not refused because the barn is large.
        monkeypatch.setattr(core, "MAX_CANDIDATES", 1000)
        monkeypatch.setattr(core, "SOURCE_CAP", 3)
        assert ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json()) == ["aunt-1", "owner-1", "teen-1"]
    on_mongo(scenario)


def test_a_lesson_or_horse_stored_with_explicit_null_deletion_fields_is_still_live(on_mongo):
    async def scenario(db, as_):
        await db.lessons.update_one({"id": "l-1"}, {"$set": {"deleted_at": None, "archived_at": None}})
        await db.horses.update_one({"id": "h-1"}, {"$set": {"deleted_at": None}})
        assert ids((await review(as_("trainer-1"), {"kind": "program_clients"})).json()) == ["aunt-1", "owner-1", "teen-1"]
    on_mongo(scenario)


@pytest.fixture(autouse=True)
def _c47_in_effect(monkeypatch):
    """Founder C47 is behind COMMS_FEATURES, off by default; these tests describe it in effect."""
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")



# ---- The same tests as on main, with C47 off (COMMS_FEATURES unset, the production default).

def test_a_manager_reviews_every_current_client_with_the_minor_rules_applied_and_nothing_sent_with_c47_off(monkeypatch, on_mongo):
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts")   # main's expectation: broadcasts on, C47 off
    async def scenario(db, as_):
        r = await review(as_("mgr"), {"kind": "facility_clients"})
        assert r.status_code == 200, r.text
        body = r.json()
        # kid-1 (under 13) is replaced by mom-1; teen-1 keeps their place with aunt-1 copied;
        # the suspended owner, the other barn's owner, the vet and staff are not clients.
        assert ids(body) == ["aunt-1", "mom-1", "owner-1", "owner-2", "teen-1"]
        # Both guardians are clients already, so no copy had to be added.
        assert body["count"] == 5 and body["minor_rule"] == {"held": 1, "guardian_copies": 0}
        assert body["channels"] == ["in_app"] and body["held_channels"] == ["email", "sms"]
        assert body["delivery"] == "not_sent" and body["recipients_visible_to_each_other"] is False
        assert len(body["review_token"]) == 64
        assert r.headers["cache-control"] == "no-store, private"
        assert await db.notifications.count_documents({}) == 0 and await db.messages.count_documents({}) == 0
    on_mongo(scenario)


def test_a_trainer_reaches_only_their_own_program_clients_with_c47_off(monkeypatch, on_mongo):
    monkeypatch.setenv("COMMS_FEATURES", "broadcasts")   # main's expectation: broadcasts on, C47 off
    async def scenario(db, as_):
        body = (await review(as_("trainer-1"), {"kind": "program_clients"})).json()
        # owner-1's horse is trained by trainer-1; teen-1 rides with them (aunt-1 copied);
        # owner-2 is not theirs, and the cancelled lesson does not make kid-1 a client.
        assert ids(body) == ["aunt-1", "owner-1", "teen-1"]
        assert body["minor_rule"] == {"held": 0, "guardian_copies": 1}  # aunt-1 added as teen-1's guardian
        r = await review(as_("trainer-1"), {"kind": "facility_clients"})
        assert r.status_code == 403
    on_mongo(scenario)
