"""Founder C47, design row 13 (lead rulings 3 Nov 2026): who reads an owner update when a horse's owner is a minor.

With COMMS_FEATURES=minor_sender_policy on:
- a guardian whose link to the minor owner stands, with the COMMUNICATION scope, reads the horse's published
  owner-facing care updates and the training updates published to the minor, with the child named;
- a minor owner does not read an update whose author may not message minors (stamped at publish, an unstamped
  older one decided now), and each read that hides any leaves one ids-free audit row.
With it off, every read is as before. FF-11-R005: an owner or guardian reads an update's owner fields only, in
the list and alone, never a reviewer's note or another staff field. Real Mongo, private database, the owner-update
router in process.
"""
import asyncio
import os
import uuid

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

BARN = "barn-r13"
PEOPLE = {
    "mgr": {"role": "barn_manager"},          # management without a training program: may not message minors
    "tr": {"role": "trainer"},                # any trainer may; the horses' own trainer (FF-11-R005, FF11-2)
    "kid": {"role": "horse_owner", "full_name": "Tia Rider", "birthdate": "2011-05-01", "minor_status": "minor_13_to_17"},
    "adult": {"role": "horse_owner", "birthdate": "1980-01-01", "minor_status": "adult"},
    "mom": {"role": "parent", "birthdate": "1980-01-01", "minor_status": "adult"},
    "aunt": {"role": "parent", "birthdate": "1980-01-01", "minor_status": "adult"},
    "sib": {"role": "horse_owner", "full_name": "Sam Rider", "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"},
    "rkid": {"role": "rider", "full_name": "Rae Rider", "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"},
}

async def _as_reviewed(api, update_id, verb):
    """FF-11-R005: publish or approve exactly as the publication preview showed it."""
    import uuid as _uuid
    shown = await api.get(f"/api/owner-updates/{update_id}/publication-preview")
    assert shown.status_code == 200, shown.text
    shown = shown.json()
    return await api.post(f"/api/owner-updates/{update_id}/{verb}", json={
        "request_id": _uuid.uuid4().hex, "reviewed_version": shown["reviewed_version"], "body": shown["body"],
        "audience_user_ids": shown["audience_user_ids"]})



@pytest.fixture(autouse=True, scope="module")
def _mongo_for_this_module(_require_mongo):
    """Every scenario here runs on a real MongoDB: the shared gate skips locally without one and fails in CI."""


def _scenario(callback, *, c47=True, link=None, seed=None):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_r13_{uuid.uuid4().hex[:8]}"]
        for uid, extra in PEOPLE.items():
            await db.users.insert_one({"id": uid, "barn_id": BARN, "email": f"{uid}@example.test", "account_status": "active",
                                       "role_status": "active", "full_name": uid.title(), **extra})
        await db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Halo", "trainer_id": "tr", "owner_id": "kid"},
                                     {"id": "h2", "barn_id": BARN, "name": "Mercury", "trainer_id": "tr", "owner_id": "adult"}])
        await db.student_profiles.insert_one({"id": "sp-kid", "barn_id": BARN, "user_id": "kid", "birthdate": "2011-05-01",
                                              "minor_status": "minor_13_to_17"})
        await db.guardian_links.insert_one({"id": "gl-mom", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"], **(link or {})})
        if seed:
            await seed(db)
        acting = {"user": None}

        async def list_collection(coll, query=None, sort_field=None, limit=500):
            return await db[coll].find(query or {}, {"_id": 0}).sort(sort_field or "created_at", -1).to_list(limit)
        from routes.owner_updates import build_router
        app = FastAPI()
        app.include_router(build_router(db=db, get_current_user=lambda: acting["user"], list_collection=list_collection,
                                        clean=lambda d: {k: v for k, v in d.items() if k != "_id"},
                                        new_id=lambda: uuid.uuid4().hex), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                def as_(uid):
                    acting["user"] = {"id": uid, "barn_id": BARN, **PEOPLE[uid]}
                    return api
                await callback(db, as_)
        finally:
            await client.drop_database(db.name)
            client.close()
    old = os.environ.get("COMMS_FEATURES")
    os.environ["COMMS_FEATURES"] = "minor_sender_policy" if c47 else ""
    try:
        asyncio.run(run())
    finally:
        if old is None:
            os.environ.pop("COMMS_FEATURES", None)
        else:
            os.environ["COMMS_FEATURES"] = old


async def _owner_since(db, horse_id, at="2026-09-01T00:00:00+00:00"):
    """FF-11-R005 (the lead, 6 Dec 2026): the horse's present owner began owning it with a recorded change of hands at
    ``at`` (core/ownership_period), the evidence that they read an update published since then, before audiences
    were recorded. The rows these tests insert directly are such older updates."""
    tid = f"tr-{horse_id}"
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, "owner_id": 1})
    await db.horse_transfer_requests.insert_one({"id": tid, "horse_id": horse_id, "status": "accepted", "accepted_at": at,
                                                 "from_owner_people": ["earlier-owner"], "from_owner_user_id": "earlier-owner",
                                                 "to_owner_user_id": (horse or {}).get("owner_id")})   # its new owner
    await db.horses.update_one({"id": horse_id}, {"$set": {"ownership_transfer_last_id": tid, "ownership_transfer_last_at": at}})


async def _publish(as_, author, horse="h1", body="A good session."):
    made = await as_(author).post("/api/owner-updates", json={"horse_id": horse, "body": body})
    assert made.status_code in (200, 201), made.text
    out = await _as_reviewed(as_(author), made.json()['id'], "publish")
    assert out.status_code == 200, out.text
    return out.json()


def test_with_c47_off_every_read_is_as_before():
    async def check(db, as_):
        by_mgr = await _publish(as_, "mgr")
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_mgr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 200
        assert (await as_("mom").get("/api/owner-updates")).status_code == 403
        assert (await as_("mom").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 403
        assert await db.audit_log.count_documents({"action": "minor_communication.owner_update_hidden"}) == 0
    _scenario(check, c47=False)


def test_the_stamp_is_the_authors_real_answer_even_with_c47_off():
    async def check(db, as_):
        assert (await _publish(as_, "mgr"))["author_may_reach_minors"] is False
        assert (await _publish(as_, "tr"))["author_may_reach_minors"] is True
    _scenario(check, c47=False)


def test_a_guardian_reads_their_childs_horse_with_the_child_named():
    async def check(db, as_):
        by_mgr, by_tr = await _publish(as_, "mgr"), await _publish(as_, "tr")
        other = await _publish(as_, "mgr", horse="h2")
        listed = (await as_("mom").get("/api/owner-updates")).json()
        assert sorted(u["id"] for u in listed) == sorted([by_mgr["id"], by_tr["id"]])     # not h2
        assert all(u["for_child"] == "Tia" and u["body"] == "For Tia: A good session." for u in listed)
        one = await as_("mom").get(f"/api/owner-updates/{by_mgr['id']}")
        assert one.status_code == 200 and one.json()["body"].startswith("For Tia: ")
        assert (await as_("mom").get(f"/api/owner-updates/{other['id']}")).status_code == 403
        assert (await as_("mom").get("/api/owner-updates", params={"horse_id": "h2"})).json() == []
        assert (await as_("aunt").get("/api/owner-updates")).status_code == 403               # no link: as before
        draft = await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": "Not yet."})
        assert (await as_("mom").get(f"/api/owner-updates/{draft.json()['id']}")).status_code == 404
    _scenario(check)


@pytest.mark.parametrize("link", [{"authority_scopes": ["WAIVER"]}, {"status": "suspended"}, {"status": "revoked"},
                                  {"restricted_scopes": ["COMMUNICATION"]}])
def test_a_guardian_without_a_standing_communication_link_reads_nothing(link):
    async def check(db, as_):
        update = await _publish(as_, "tr")
        assert (await as_("mom").get("/api/owner-updates")).status_code == 403
        assert (await as_("mom").get(f"/api/owner-updates/{update['id']}")).status_code == 403
    _scenario(check, link=link)


def test_a_minor_owner_does_not_read_an_author_who_may_not_message_minors():
    async def check(db, as_):
        by_mgr, by_tr = await _publish(as_, "mgr"), await _publish(as_, "tr")
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == [by_tr["id"]]
        assert (await as_("kid").get(f"/api/owner-updates/{by_mgr['id']}")).status_code == 404
        assert (await as_("kid").get(f"/api/owner-updates/{by_tr['id']}")).status_code == 200
        rows = await db.audit_log.find({"action": "minor_communication.owner_update_hidden"}, {"_id": 0}).to_list(10)
        assert [r["metadata"] for r in rows] == [{"kind": "care", "hidden": 1, "shown": 1},
                                                 {"kind": "care", "hidden": 1, "shown": 0}]
        assert not any(p in str(rows) for p in ("kid", "mgr", by_mgr["id"]))                # ids-free
        adult_view = await _publish(as_, "mgr", horse="h2")
        assert [u["id"] for u in (await as_("adult").get("/api/owner-updates")).json()] == [adult_view["id"]]
    _scenario(check)


def test_an_unstamped_older_update_is_decided_from_the_authors_standing_now():
    async def check(db, as_):
        base = {"barn_id": BARN, "horse_id": "h1", "body": "Old.", "kind": "routine", "visibility": "owner_facing",
                "status": "published", "published_at": "2026-10-01T00:00:00+00:00", "created_at": "2026-10-01T00:00:00+00:00"}
        await _owner_since(db, "h1")
        await db.owner_updates.insert_many([{**base, "id": "old-mgr", "author_user_id": "mgr"},
                                            {**base, "id": "old-tr", "author_user_id": "tr"},
                                            {**base, "id": "old-gone", "author_user_id": "nobody"}])
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == ["old-tr"]
        await db.training_programs.insert_one({"id": "p1", "barn_id": BARN, "trainer_user_id": "mgr", "status": "active"})
        assert sorted(u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()) == ["old-mgr", "old-tr"]
    _scenario(check)


def test_training_updates_follow_the_same_rules():
    async def check(db, as_):
        from core import training_program_updates as tpu
        base = {"barn_id": BARN, "horse_id": "h1", "superseded_by": None, "audience_user_ids": ["kid"], "revision": 1,
                "date": "2026-10-02", "text": "Worked well.", "delivery": {"state": "published", "visible_in_app": True}}
        await db[tpu.UPDATES].insert_many([
            {**base, "id": "t-tr", "work_id": "w1", "published_by_user_id": "tr", "author_may_reach_minors": True},
            {**base, "id": "t-mgr", "work_id": "w2", "published_by_user_id": "mgr", "author_may_reach_minors": False},
            {**base, "id": "t-old", "work_id": "w3", "published_by_user_id": "mgr"}])
        user = lambda uid: {"id": uid, "barn_id": BARN, **PEOPLE[uid]}           # noqa: E731
        kid = await tpu.owner_updates(db, user("kid"), "h1")
        assert [i["id"] for i in kid["items"]] == ["t-tr"]
        mom = await tpu.owner_updates(db, user("mom"), "h1")
        assert sorted(i["id"] for i in mom["items"]) == ["t-mgr", "t-old", "t-tr"]
        assert all(i["for_child"] == "Tia" and i["text"] == "For Tia: Worked well." for i in mom["items"])
        from fastapi import HTTPException
        for uid, horse in (("aunt", "h1"), ("mom", "h2")):
            with pytest.raises(HTTPException) as refused:
                await tpu.owner_updates(db, user(uid), horse)
            assert refused.value.status_code == 404
    _scenario(check)


def test_training_updates_with_c47_off_are_as_before():
    async def check(db, as_):
        from fastapi import HTTPException
        from core import training_program_updates as tpu
        await db[tpu.UPDATES].insert_one({"id": "t-mgr", "barn_id": BARN, "horse_id": "h1", "superseded_by": None,
                                          "audience_user_ids": ["kid"], "revision": 1, "date": "2026-10-02", "text": "x",
                                          "work_id": "w2", "published_by_user_id": "mgr", "author_may_reach_minors": False})
        kid = await tpu.owner_updates(db, {"id": "kid", "barn_id": BARN, **PEOPLE["kid"]}, "h1")
        assert [i["id"] for i in kid["items"]] == ["t-mgr"]
        with pytest.raises(HTTPException) as refused:
            await tpu.owner_updates(db, {"id": "mom", "barn_id": BARN, **PEOPLE["mom"]}, "h1")
        assert refused.value.status_code == 404
    _scenario(check, c47=False)


# ---------------------------------------------------------------- review (3 Nov): shapes, paths, roles, wards

async def _ward(db, uid, sid, guardian="mom"):
    await db.student_profiles.insert_one({"id": sid, "barn_id": BARN, "user_id": uid, "birthdate": "2012-05-01",
                                          "minor_status": "minor_13_to_17"})
    await db.guardian_links.insert_one({"id": f"gl-{sid}-{guardian}", "barn_id": BARN, "student_profile_id": sid,
                                        "guardian_user_id": guardian, "status": "active", "version": 1,
                                        "authority_scopes": ["COMMUNICATION"]})


@pytest.mark.parametrize("c47", [False, True])
def test_owners_never_see_the_stamp_and_another_horses_update_is_404(c47):
    async def check(db, as_):
        mine, kids = await _publish(as_, "tr", horse="h2"), await _publish(as_, "tr")
        assert (await db.owner_updates.find_one({"id": mine["id"]}))["author_may_reach_minors"] is True   # stored
        for got in [*(await as_("adult").get("/api/owner-updates")).json(),
                    (await as_("adult").get(f"/api/owner-updates/{mine['id']}")).json()]:
            assert "author_may_reach_minors" not in got and "for_child" not in got
        assert (await as_("adult").get(f"/api/owner-updates/{kids['id']}")).status_code == 404
        assert "author_may_reach_minors" in (await as_("tr").get(f"/api/owner-updates/{mine['id']}")).json()  # staff
        if c47:
            assert all("author_may_reach_minors" not in u for u in (await as_("mom").get("/api/owner-updates")).json())
    _scenario(check, c47=c47)


def test_the_review_approval_path_stamps_the_author_not_the_approver():
    async def check(db, as_):
        async def via_review(author, approver):
            made = (await as_(author).post("/api/owner-updates", json={"horse_id": "h1", "body": "Reviewed."})).json()
            assert (await as_(author).post(f"/api/owner-updates/{made['id']}/submit")).status_code == 200
            out = await _as_reviewed(as_(approver), made['id'], "approve")
            assert out.status_code == 200, out.text
            return await db.owner_updates.find_one({"id": made["id"]})
        assert (await via_review("mgr", "tr"))["author_may_reach_minors"] is False
        assert (await via_review("tr", "mgr"))["author_may_reach_minors"] is True
    _scenario(check)


def test_staff_who_are_guardians_keep_the_staff_view():
    async def seed(db):
        await db.guardian_links.insert_one({"id": "gl-tr", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "tr", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})

    async def check(db, as_):
        draft = (await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": "Draft."})).json()
        listed = (await as_("tr").get("/api/owner-updates")).json()
        assert [u["id"] for u in listed] == [draft["id"]] and "for_child" not in listed[0]
    _scenario(check, seed=seed)


def test_an_owner_who_is_also_a_guardian_reads_both_and_only_the_childs_are_labelled():
    async def seed(db):
        await db.guardian_links.insert_one({"id": "gl-adult", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "adult", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})

    async def check(db, as_):
        own, kids = await _publish(as_, "tr", horse="h2"), await _publish(as_, "tr")
        got = {u["id"]: u for u in (await as_("adult").get("/api/owner-updates")).json()}
        assert set(got) == {own["id"], kids["id"]}
        assert "for_child" not in got[own["id"]] and got[kids["id"]]["for_child"] == "Tia"
    _scenario(check, seed=seed)


def test_a_guardian_reads_an_older_update_only_with_proof_their_child_was_sent_it():
    async def check(db, as_):   # FF-11-R005, FF11-1 (the lead, 6 Dec 2026; the B12 ruling, 8 Dec): published before audiences were recorded
        from core import owner_update_email as oue
        for uid, at in (("older-a", "2026-10-01T10:00:00+00:00"), ("older-b", "2026-11-01T10:00:00+00:00")):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": BARN, "body": "An older update.", "kind": "routine",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "tr",
                "published_by": "tr", "published_at": at, "created_at": at, "updated_at": at, "archived_at": None})
        await _owner_since(db, "h1", "2026-10-15T10:00:00+00:00")   # Tia's ownership, dated between the two
        at = "2026-10-01T10:00:00+00:00"
        await db.task_events.insert_one({   # older-a's delivery record, as emit_care_update wrote it, naming the child
            "id": oue.event_id("older-a"), "tenant_id": oue.TENANT, "barn_id": BARN, "event_type": oue.EVENT_TYPE,
            "category": oue.CATEGORY, "occurred_at": at, "recipient_user_ids": ["kid"],
            "payload_snapshot": {"owner_update_id": "older-a", "priority": "routine"}, "dispatched_at": at})
        assert [u["id"] for u in (await as_("mom").get("/api/owner-updates")).json()] == ["older-b"]
        assert (await as_("mom").get("/api/owner-updates/older-a")).status_code == 404   # named, but dated after it
        assert (await as_("mom").get("/api/owner-updates/older-b")).status_code == 200
    _scenario(check)


def test_a_guardian_reads_no_update_published_before_their_child_owned_the_horse():
    async def check(db, as_):   # FF-11-R005, FF11-1: the audience is fixed at publish, for a ward as for anyone
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "adult"}})
        earlier = await _publish(as_, "mgr", body="Before Tia owned him.")
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "kid"}})
        later = await _publish(as_, "mgr", body="After.")
        assert [u["id"] for u in (await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})).json()] == [later["id"]]
        assert (await as_("mom").get(f"/api/owner-updates/{earlier['id']}")).status_code == 404
    _scenario(check)


def test_a_guardian_reads_the_horse_their_child_leases_and_two_wards_are_both_named():
    async def seed(db):
        await db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Comet", "trainer_id": "tr", "owner_id": "adult",
                                    "lessee_user_ids": ["kid"]})
        await db.horse_access_grants.insert_one({"id": "lease-h3", "horse_id": "h3", "barn_id": BARN, "grant_type": "lessee",
                                                 "grantee_user_id": "kid", "status": "active", "ends_at": None})
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["sib"]}})
        await _ward(db, "sib", "sp-sib")

    async def check(db, as_):
        leased, shared = await _publish(as_, "tr", horse="h3"), await _publish(as_, "tr")
        got = {u["id"]: u for u in (await as_("mom").get("/api/owner-updates")).json()}
        assert got[leased["id"]]["for_child"] == "Tia"
        assert got[shared["id"]]["for_child"] == "Tia and Sam" and got[shared["id"]]["body"].startswith("For Tia and Sam: ")
    _scenario(check, seed=seed)


def test_a_guardian_never_reads_care_updates_their_child_could_not():
    async def seed(db):
        await db.horses.insert_one({"id": "h4", "barn_id": BARN, "name": "Dot", "trainer_id": "tr", "owner_id": "rkid"})
        await _ward(db, "rkid", "sp-rkid")

    async def check(db, as_):
        update = await _publish(as_, "tr", horse="h4")
        assert (await as_("rkid").get("/api/owner-updates")).status_code == 403     # a rider has no owner view
        assert (await as_("mom").get(f"/api/owner-updates/{update['id']}")).status_code == 403
        assert [u["horse_id"] for u in (await as_("mom").get("/api/owner-updates")).json()] == []
    _scenario(check, seed=seed)


def test_a_failed_author_check_hides_the_update(monkeypatch):
    from core import owner_update_readers as readers

    async def broken(*_a, **_k):
        raise RuntimeError("read failed")

    async def check(db, as_):
        await db.owner_updates.insert_one({"id": "old", "barn_id": BARN, "horse_id": "h1", "body": "Old.", "kind": "routine",
                                           "visibility": "owner_facing", "status": "published", "author_user_id": "tr",
                                           "published_at": "2026-10-01T00:00:00+00:00", "created_at": "2026-10-01T00:00:00+00:00",
                                           "audience_user_ids": ["kid"]})
        # Published to Tia by an author who may message minors, so only the author check can hide it.
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == ["old"]
        assert (await as_("kid").get("/api/owner-updates/old")).status_code == 200
        monkeypatch.setattr(readers, "_eligible", broken)
        assert (await as_("kid").get("/api/owner-updates")).json() == []
        assert (await as_("kid").get("/api/owner-updates/old")).status_code == 404
    _scenario(check)


def test_training_counts_every_ward_who_owns_the_horse_whatever_their_role_and_never_a_lease():
    """Re-check: training updates go to owners (owner_ids_of, no role rule, no leases), so a rider-role ward who
    owns the horse counts, two wards are both read, and a ward who only leases it gives the guardian nothing."""
    async def seed(db):
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["rkid"]}})
        await db.horses.insert_one({"id": "h5", "barn_id": BARN, "name": "Echo", "trainer_id": "tr", "owner_id": "adult", "lessee_user_ids": ["sib"]})
        await db.horse_access_grants.insert_one({"id": "lease-h5", "horse_id": "h5", "barn_id": BARN, "grant_type": "lessee",
                                                 "grantee_user_id": "sib", "status": "active", "ends_at": None})
        await _ward(db, "rkid", "sp-rkid")
        await _ward(db, "sib", "sp-sib")

    async def check(db, as_):
        from fastapi import HTTPException
        from core import training_program_updates as tpu
        base = {"barn_id": BARN, "horse_id": "h1", "superseded_by": None, "revision": 1, "date": "2026-10-02", "text": "Hi.",
                "author_may_reach_minors": True, "published_by_user_id": "tr"}
        await db[tpu.UPDATES].insert_many([{**base, "id": "to-kid", "work_id": "w1", "audience_user_ids": ["kid"]},
                                           {**base, "id": "to-rkid", "work_id": "w2", "audience_user_ids": ["rkid"]},
                                           {**base, "id": "to-both", "work_id": "w4", "audience_user_ids": ["kid", "rkid"]},
                                           {**base, "id": "h5-sib", "work_id": "w3", "horse_id": "h5", "audience_user_ids": ["sib"]}])
        mom = {"id": "mom", "barn_id": BARN, **PEOPLE["mom"]}
        got = await tpu.owner_updates(db, mom, "h1")
        assert [(i["id"], i["for_child"]) for i in sorted(got["items"], key=lambda i: i["id"])] == [
            ("to-both", "Tia and Rae"), ("to-kid", "Tia"), ("to-rkid", "Rae"),
        ]
        with pytest.raises(HTTPException) as refused:
            await tpu.owner_updates(db, mom, "h5")            # sib only leases h5: training is owners only
        assert refused.value.status_code == 404
    _scenario(check, seed=seed)


# ---------------------------------------------------------------- lead item 3 (3 Nov): the AI weekly summary

@pytest.mark.parametrize("c47", [True, False])
def test_a_minors_ai_weekly_summary_uses_only_the_updates_the_app_shows_them(c47):
    async def check(db, as_):
        from datetime import datetime, timedelta, timezone
        from core import ai_horse_week
        await db.barns.insert_one({"id": BARN, "status": "active", "timezone": "UTC"})
        recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        base = {"barn_id": BARN, "horse_id": "h1", "body": "A session.", "kind": "routine", "visibility": "owner_facing",
                "status": "published", "published_at": recent}
        await _owner_since(db, "h1")
        await db.owner_updates.insert_many([{**base, "id": "u-mgr", "author_user_id": "mgr", "author_may_reach_minors": False},
                                            {**base, "id": "u-tr", "author_user_id": "tr", "author_may_reach_minors": True},
                                            {**base, "id": "u-old", "author_user_id": "mgr"}])
        got = await ai_horse_week.sources(db, {"id": "kid", "barn_id": BARN, **PEOPLE["kid"]}, "h1")
        ids = sorted(s["id"] for s in got["sources"] if s["kind"] == "owner_update")
        assert ids == (["update:u-tr"] if c47 else ["update:u-mgr", "update:u-old", "update:u-tr"])
        hidden = await db.audit_log.find({"action": "minor_communication.owner_update_hidden"}, {"_id": 0}).to_list(5)
        assert [r["metadata"] for r in hidden] == ([{"kind": "ai_week", "hidden": 2, "shown": 1}] if c47 else [])
    _scenario(check, c47=c47)


def test_an_adults_ai_weekly_summary_is_unchanged_with_c47_on():
    async def check(db, as_):
        from datetime import datetime, timedelta, timezone
        from core import ai_horse_week
        await db.barns.insert_one({"id": BARN, "status": "active", "timezone": "UTC"})
        recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        await _owner_since(db, "h2")
        await db.owner_updates.insert_one({"id": "u-mgr", "barn_id": BARN, "horse_id": "h2", "body": "x", "kind": "routine",
                                           "visibility": "owner_facing", "status": "published", "published_at": recent,
                                           "author_user_id": "mgr", "author_may_reach_minors": False})
        got = await ai_horse_week.sources(db, {"id": "adult", "barn_id": BARN, **PEOPLE["adult"]}, "h2")
        assert [s["id"] for s in got["sources"] if s["kind"] == "owner_update"] == ["update:u-mgr"]
    _scenario(check)


def test_hidden_updates_never_crowd_a_minors_visible_ones_out_of_the_summary():
    """Review: the rule runs before the summary's cap, so many hidden updates do not push a visible one out, and
    they are not counted as omitted."""
    async def check(db, as_):
        from datetime import datetime, timedelta, timezone
        from core import ai_horse_week
        await db.barns.insert_one({"id": BARN, "status": "active", "timezone": "UTC"})
        now = datetime.now(timezone.utc)
        base = {"barn_id": BARN, "horse_id": "h1", "body": "x", "kind": "routine", "visibility": "owner_facing", "status": "published"}
        await _owner_since(db, "h1")
        await db.owner_updates.insert_many(
            [{**base, "id": f"u-mgr{i}", "author_user_id": "mgr", "author_may_reach_minors": False,
              "published_at": (now - timedelta(minutes=i + 1)).isoformat()} for i in range(ai_horse_week.CAP + 2)]
            + [{**base, "id": "u-tr", "author_user_id": "tr", "author_may_reach_minors": True,
                "published_at": (now - timedelta(hours=3)).isoformat()}])
        got = await ai_horse_week.sources(db, {"id": "kid", "barn_id": BARN, **PEOPLE["kid"]}, "h1")
        assert [s["id"] for s in got["sources"] if s["kind"] == "owner_update"] == ["update:u-tr"] and got["omitted"] == 0
    _scenario(check)


def test_a_ward_linked_only_through_a_rider_row_is_found():
    """Lead item 2 (3 Nov): the profile names no account; only a rider row ties the minor to it, as the recipient
    rules read it. The guardian reads that minor's horse, the child named; an unrelated rider row adds no one."""
    async def seed(db):
        await db.users.insert_one({"id": "rr", "barn_id": BARN, "email": "rr@example.test", "account_status": "active",
                                   "role_status": "active", "role": "horse_owner", "full_name": "Ria Rider",
                                   "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        await db.horses.insert_one({"id": "h6", "barn_id": BARN, "name": "Fable", "trainer_id": "tr", "owner_id": "rr"})
        await db.student_profiles.insert_one({"id": "sp-rr", "barn_id": BARN, "birthdate": "2012-05-01",
                                              "minor_status": "minor_13_to_17"})
        await db.riders.insert_many([{"id": "r-rr", "barn_id": BARN, "user_id": "rr", "student_profile_id": "sp-rr"},
                                     {"id": "r-ghost", "barn_id": BARN, "student_profile_id": "sp-rr"}])
        await db.guardian_links.insert_one({"id": "gl-rr", "barn_id": BARN, "student_profile_id": "sp-rr",
                                            "guardian_user_id": "mom", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})

    async def check(db, as_):
        from core import owner_update_readers as readers
        update = await _publish(as_, "tr", horse="h6")
        got = (await as_("mom").get(f"/api/owner-updates/{update['id']}")).json()
        assert got["for_child"] == "Ria" and got["body"].startswith("For Ria: ")
        assert set(await readers.guardian_minors(db, {"id": "mom", "barn_id": BARN})) == {"kid", "rr"}
    _scenario(check, seed=seed)


@pytest.mark.parametrize("who", ["adult_by_status", "adult_by_birthdate", "own_profile", "own_linked_profile"])
def test_a_rider_row_alone_never_makes_a_ward_of_someone_with_their_own_profile_or_an_adult(who):
    """Lead on #1053 (3 Nov): a mis-keyed imported or legacy rider row carrying a ward's profile id fails toward
    privacy. The account it names is not taken as the guardian's ward if it has a student profile of its own or is
    recorded as an adult."""
    async def seed(db):
        account = {"id": "other", "barn_id": BARN, "email": "other@example.test", "account_status": "active",
                   "role_status": "active", "role": "horse_owner", "full_name": "Oli Other"}
        if who == "adult_by_status":
            account["minor_status"] = "adult"
        elif who == "adult_by_birthdate":
            account["birthdate"] = "1990-01-01"
        else:
            account.update({"birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        if who == "own_linked_profile":
            account["student_profile_id"] = "sp-other"
        await db.users.insert_one(account)
        if who == "own_profile":
            await db.student_profiles.insert_one({"id": "sp-other", "barn_id": BARN, "user_id": "other",
                                                  "birthdate": "2012-05-01", "minor_status": "minor_13_to_17"})
        elif who == "own_linked_profile":
            await db.student_profiles.insert_one({"id": "sp-other", "barn_id": BARN, "birthdate": "2012-05-01",
                                                  "minor_status": "minor_13_to_17"})
            # The ward's profile is stricter (under 13), so the recipient rules alone would take it over the
            # account's own and name mom: only the rule tested here keeps her out.
            await db.student_profiles.update_one({"id": "sp-kid"}, {"$set": {"birthdate": "2018-05-01",
                                                                            "minor_status": "under_13"}})
        await db.horses.insert_one({"id": "h7", "barn_id": BARN, "name": "Gale", "trainer_id": "tr", "owner_id": "other"})
        await db.riders.insert_one({"id": "r-mis", "barn_id": BARN, "user_id": "other", "student_profile_id": "sp-kid"})

    async def check(db, as_):
        from core import owner_update_readers as readers
        assert set(await readers.guardian_minors(db, {"id": "mom", "barn_id": BARN})) == {"kid"}
        update = await _publish(as_, "tr", horse="h7")
        assert (await as_("mom").get(f"/api/owner-updates/{update['id']}")).status_code == 403
    _scenario(check, seed=seed)


# ---------------------------------------------------------------- FF-11-R005: what an owner reads of an update

OWNER_COPY = {"id", "horse_id", "kind", "body", "visibility", "status", "published_at", "created_at"}
NOTE = "Staff only: hold the farrier invoice until Friday."
TEXT = "Shoes reset; sound on the lunge."


async def _reviewed(as_, horse):
    """A sensitive update a reviewer sent back with a note (by request, so a receipt is kept), then approved."""
    made = (await as_("tr").post("/api/owner-updates", json={"horse_id": horse, "body": TEXT, "sensitive": True})).json()
    sent = (await as_("tr").post(f"/api/owner-updates/{made['id']}/submit")).json()
    back = await as_("mgr").post(f"/api/owner-updates/{made['id']}/request-changes",
                                 json={"request_id": "rq-ff11", "source_version": sent["updated_at"], "review_note": NOTE})
    assert back.status_code == 200 and back.json()["status"] == "draft", back.text
    assert (await as_("tr").post(f"/api/owner-updates/{made['id']}/submit")).status_code == 200
    approved = await _as_reviewed(as_("mgr"), made['id'], "approve")
    assert approved.status_code == 200, approved.text
    stored = approved.json()
    assert stored["review_note"] == NOTE and stored["reviewed_by"] == "mgr" and stored["author_user_id"] == "tr"
    assert stored["sensitive"] is True and stored["recovery_receipts"] and "author_may_reach_minors" in stored
    assert stored["publication"]["action"] == "approve"   # FF-11-R005 part B: the receipt, staff's only
    return stored


@pytest.mark.parametrize("c47", [False, True])
def test_an_owner_reads_the_reviewed_update_and_none_of_its_staff_fields(c47):
    """FF-11-R005: an update published after a reviewer sent it back with a note reaches the owner as the reviewed
    text only: not the note, who reviewed, wrote or published it, the sensitive flag, the receipt or the stamp.
    Staff still read it whole."""
    async def check(db, as_):
        stored = await _reviewed(as_, "h2")
        listed = (await as_("adult").get("/api/owner-updates")).json()
        one = await as_("adult").get(f"/api/owner-updates/{stored['id']}")
        assert [u["id"] for u in listed] == [stored["id"]] and one.status_code == 200
        for got in (listed[0], one.json()):
            assert set(got) == OWNER_COPY and got["body"] == TEXT and got["status"] == "published"
        assert (await as_("mgr").get(f"/api/owner-updates/{stored['id']}")).json()["review_note"] == NOTE
        staff = (await as_("tr").get("/api/owner-updates", params={"horse_id": "h2"})).json()
        assert [(u["review_note"], u["reviewed_by"]) for u in staff] == [(NOTE, "mgr")]
    _scenario(check, c47=c47)


def test_a_guardian_and_a_minor_owner_read_the_same_copy():
    """The same reviewed update on a minor's horse: the minor owner reads the owner's copy, and the guardian reads
    it with the child named, in the list and alone."""
    async def check(db, as_):
        stored = await _reviewed(as_, "h1")
        mine = await as_("kid").get(f"/api/owner-updates/{stored['id']}")
        assert mine.status_code == 200 and set(mine.json()) == OWNER_COPY
        assert [set(u) for u in (await as_("kid").get("/api/owner-updates")).json()] == [OWNER_COPY]
        listed = (await as_("mom").get("/api/owner-updates")).json()
        one = (await as_("mom").get(f"/api/owner-updates/{stored['id']}")).json()
        assert [u["id"] for u in listed] == [stored["id"]]
        for got in (listed[0], one):
            assert set(got) == OWNER_COPY | {"for_child"} and got["body"] == f"For Tia: {TEXT}"
    _scenario(check)


def test_updates_from_a_care_plan_change_or_the_migration_reach_the_owner_as_the_same_copy():
    """The other two writers: "tell the owner" on a care-plan change (routes/horse_ledger.py) records where the
    update came from, and the launch migration keeps the legacy record's fields."""
    async def check(db, as_):
        from datetime import datetime, timezone
        from core import launch_migrations as lm
        legacy = lm.owner_update_from_legacy(
            {"id": "omu-1", "barn_id": BARN, "created_by": "mgr", "created_at": "2026-10-01T10:00:00+00:00",
             "data": {"caption": "Bath day", "media_url": "https://cdn.example/halo.jpg", "visibility": "owner_only"}},
            "h2", datetime(2026, 11, 1, tzinfo=timezone.utc))
        at = "2026-11-02T09:00:00+00:00"
        care = {"id": "ou_care", "horse_id": "h2", "barn_id": BARN, "kind": "routine", "visibility": "owner_facing",
                "body": "Care plan updated (feeding) from 2026-11-02: vet advised", "sensitive": False,
                "author_user_id": "tr", "status": "published", "published_at": at, "published_by": "tr",
                "reviewed_by": None, "review_note": None, "archived_at": None, "archived_by": None,
                "source": {"kind": "care_plan_change", "id": "cpc-1"}, "created_at": at, "updated_at": at,
                "author_may_reach_minors": True, "audience_user_ids": ["adult"]}   # FF-11-R005: recorded as it is told
        await _owner_since(db, "h2")   # the migrated row has no audience: it reads by the owner's recorded ownership
        await db.owner_updates.insert_many([legacy, care])
        listed = (await as_("adult").get("/api/owner-updates")).json()
        assert sorted(u["id"] for u in listed) == sorted([legacy["id"], "ou_care"])
        assert [set(u) for u in listed] == [OWNER_COPY, OWNER_COPY]
    _scenario(check)


# ---------------- From CodeRabbit's first review of FF-11-R005 A (d4ea9ecf, 7 Dec 2026) ----------------

def test_a_guardian_who_later_co_owns_their_childs_horse_still_reads_what_was_published_to_the_child():
    """Owning the horse too adds the guardian's own reading to the child's; it never takes the child's away. What was
    published to the child alone stays the child's copy, named; what was published to them both reads as their own."""
    async def seed(db):
        await db.guardian_links.insert_one({"id": "gl-adult", "barn_id": BARN, "student_profile_id": "sp-kid",
                                            "guardian_user_id": "adult", "status": "active", "version": 1,
                                            "authority_scopes": ["COMMUNICATION"]})

    async def check(db, as_):
        kids = await _publish(as_, "tr")   # published to Tia alone
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": ["adult"]}})
        both = await _publish(as_, "tr", body="After the guardian joined.")
        got = {u["id"]: u for u in (await as_("adult").get("/api/owner-updates", params={"horse_id": "h1"})).json()}
        assert set(got) == {kids["id"], both["id"]}
        assert got[kids["id"]]["for_child"] == "Tia" and "for_child" not in got[both["id"]]
        alone = await as_("adult").get(f"/api/owner-updates/{kids['id']}")
        assert alone.status_code == 200 and alone.json()["for_child"] == "Tia"
        own = await as_("adult").get(f"/api/owner-updates/{both['id']}")
        assert own.status_code == 200 and "for_child" not in own.json()
    _scenario(check, seed=seed)


def test_a_guardian_reads_for_a_child_stored_alone_on_a_list_owner_field():
    """One id stored alone on a list owner field is that owner: the child named that way is a ward their guardian reads
    for, as the update's audience counts them (core/owner_update_publication.audience_at_publish)."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "adult", "secondary_owner_ids": "kid"}})
        update = await _publish(as_, "tr")
        assert "kid" in (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"]
        listed = await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})
        assert listed.status_code == 200, listed.text
        assert [(u["id"], u.get("for_child")) for u in listed.json()] == [(update["id"], "Tia")]
        single = await as_("mom").get(f"/api/owner-updates/{update['id']}")
        assert single.status_code == 200 and single.json()["for_child"] == "Tia"
    _scenario(check)


def test_an_unreadable_value_on_a_list_owner_field_does_not_fail_a_guardians_read():
    """A list owner field holding something that is not an id names nobody: the guardian still reads for the child named
    elsewhere on the horse, and the read never fails."""
    async def check(db, as_):
        update = await _publish(as_, "tr")
        await db.horses.update_one({"id": "h1"}, {"$set": {"secondary_owner_ids": {"not": "an id"}}})
        listed = await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})
        assert listed.status_code == 200, listed.text
        assert [(u["id"], u.get("for_child")) for u in listed.json()] == [(update["id"], "Tia")]
    _scenario(check)


@pytest.mark.parametrize("field, value", [("primary_owner_id", {"not": "an id"}), ("owner_id", ["kid"])],
                         ids=["not_an_id", "a_list"])
def test_every_owner_field_is_read_the_same_way_for_a_guardian(field, value):
    """A single owner field is read as the list fields are, and as the ownership period reads it: a value that is not an
    id names nobody and never fails the read, and a list names its ids."""
    async def check(db, as_):
        update = await _publish(as_, "tr")
        await db.horses.update_one({"id": "h1"}, {"$set": {field: value}})
        listed = await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})
        assert listed.status_code == 200, listed.text
        assert [(u["id"], u.get("for_child")) for u in listed.json()] == [(update["id"], "Tia")]
    _scenario(check)


# ---------------- From CodeRabbit's second review of FF-11-R005 A (ca6b5f72, 8 Dec 2026) ----------------

def test_a_guardian_reads_an_older_update_only_for_a_ward_who_passes_both_checks():
    """A guardian's copy names each ward who may read the update on their own: it was published to that ward, and the
    previous owner's fence lets that ward read it. One ward passing one check and another ward the other is not enough.
    Tia owned Halo before the last change of hands (1 Sep), and was added back after it with no date, so the fence lets
    her read what was billed before it; her lease from 20 Jul is what dates her, so nothing dated shows she was sent the
    bill of 15 Jul (its delivery record names her, which alone proves nothing). Sam leased Halo from 1 Jul and bought it
    at that change, which left him the sole owner, so the fence hides what was billed before it from him."""
    sold, before, since = "2026-09-01T00:00:00+00:00", "2026-08-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"
    earlier = "2026-07-15T00:00:00+00:00"

    async def seed(db):
        await _ward(db, "sib", "sp-sib")
        await db.horse_transfer_requests.insert_one({"id": "tr-h1", "horse_id": "h1", "status": "accepted",
                                                     "accepted_at": sold, "from_owner_people": ["kid"],
                                                     "to_owner_user_id": "sib"})   # Sam bought Halo
        await db.horse_access_grants.insert_one({   # Tia's lease, from 20 Jul
            "id": "lease-kid", "horse_id": "h1", "barn_id": BARN, "grant_type": "lessee", "grantee_user_id": "kid",
            "status": "active", "activated_at": "2026-07-20T00:00:00+00:00", "ends_at": None,
            "history": [{"at": "2026-07-20T00:00:00+00:00", "event": "granted"}]})
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "sib", "secondary_owner_ids": ["kid"],   # Tia added back
                                                           "ownership_transfer_last_id": "tr-h1",
                                                           "ownership_transfer_last_at": sold}})
        await db.horse_access_grants.insert_one({   # Sam's lease, active when the older update was published
            "id": "lease-sib", "horse_id": "h1", "barn_id": BARN, "grant_type": "lessee", "grantee_user_id": "sib",
            "status": "expired", "activated_at": "2026-07-01T00:00:00+00:00", "ends_at": sold,
            "history": [{"at": "2026-07-01T00:00:00+00:00", "event": "granted"}, {"at": sold, "event": "expired"}]})

    async def check(db, as_):
        from core import owner_update_email as oue
        for uid, at in (("older", earlier), ("older-told", before), ("later", since)):
            await db.owner_updates.insert_one({
                "id": uid, "horse_id": "h1", "barn_id": BARN, "body": "An older bill.", "kind": "billing",
                "visibility": "owner_facing", "status": "published", "sensitive": False, "author_user_id": "tr",
                "published_by": "tr", "published_at": at, "created_at": at, "updated_at": at, "archived_at": None})
        await db.task_events.insert_one({   # older's delivery record, naming Tia: on its own it proves nothing
            "id": oue.event_id("older"), "tenant_id": oue.TENANT, "barn_id": BARN, "event_type": oue.EVENT_TYPE,
            "category": oue.CATEGORY, "occurred_at": earlier, "recipient_user_ids": ["kid"],
            "payload_snapshot": {"owner_update_id": "older", "priority": "routine"}, "dispatched_at": earlier})
        listed = await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})
        assert listed.status_code == 200, listed.text
        assert sorted((u["id"], u.get("for_child")) for u in listed.json()) == [("later", "Tia and Sam"),
                                                                                  ("older-told", "Tia")]
        assert (await as_("mom").get("/api/owner-updates/older")).status_code == 404
        single = await as_("mom").get("/api/owner-updates/older-told")
        assert single.status_code == 200 and single.json()["for_child"] == "Tia"
    _scenario(check, seed=seed)


# ---------------- From CodeRabbit's incremental review of A (ca6b5f72, 8 Dec 2026) ----------------

def test_an_update_published_while_a_single_owner_field_holds_a_list_names_each_id_in_it():
    """Every owner field is read one way when an update is published, as the ownership period reads it: a list names
    its ids, and a value that is not an id names nobody. Neither is recorded as text."""
    async def check(db, as_):
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": ["kid"], "primary_owner_id": {"not": "an id"}}})
        update = await _publish(as_, "tr")
        assert (await db.owner_updates.find_one({"id": update["id"]}))["audience_user_ids"] == ["kid"]
        listed = await as_("mom").get("/api/owner-updates", params={"horse_id": "h1"})
        assert listed.status_code == 200, listed.text
        assert [(u["id"], u.get("for_child")) for u in listed.json()] == [(update["id"], "Tia")]
    _scenario(check)


@pytest.mark.parametrize("hidden, shown, listed, audit", [
    (501, 1, 1, {"kind": "care", "hidden": 501, "shown": 1}),   # every hidden one newer: two pages to find the one shown
    (1, 501, 500, {"kind": "care", "hidden": 1, "shown": 501}),  # the list fills on the second page
], ids=["hidden_first", "full"])
def test_a_minor_owners_list_leaves_one_audit_row_however_many_pages_it_reads(hidden, shown, listed, audit):
    """The list is read a page at a time. The updates hidden from a minor owner are counted across every page, and the
    read leaves one ids-free audit row, as it did when the list was one read, also when the list fills up. Shown counts
    the updates the check let through, as before: the whole of the last page read."""
    hidden_at, shown_at = "2026-11-02T00:00:00+00:00", "2026-11-01T00:00:00+00:00"

    async def seed(db):
        await db.owner_updates.insert_many([{
            "id": f"hidden-{n:04d}", "horse_id": "h1", "barn_id": BARN, "body": "Hidden.", "kind": "routine",
            "visibility": "owner_facing", "status": "published", "author_user_id": "mgr", "published_by": "mgr",
            "author_may_reach_minors": False, "audience_user_ids": ["kid"], "published_at": hidden_at,
            "created_at": hidden_at} for n in range(hidden)])
        await db.owner_updates.insert_many([{
            "id": f"shown-{n:04d}", "horse_id": "h1", "barn_id": BARN, "body": "Shown.", "kind": "routine",
            "visibility": "owner_facing", "status": "published", "author_user_id": "tr", "published_by": "tr",
            "author_may_reach_minors": True, "audience_user_ids": ["kid"], "published_at": shown_at,
            "created_at": shown_at} for n in range(shown)])

    async def check(db, as_):
        got = await as_("kid").get("/api/owner-updates")
        assert got.status_code == 200, got.text
        assert len(got.json()) == listed and {u["body"] for u in got.json()} == {"Shown."}
        rows = await db.audit_log.find({"action": "minor_communication.owner_update_hidden"}, {"_id": 0}).to_list(10)
        assert [r["metadata"] for r in rows] == [audit]
    _scenario(check, seed=seed)


# ---------------- The lead's B12 ruling on 71095e46 (#1864, 8 Dec 2026): a removed trainer who is also a guardian ----------------
# "A removed trainer independently qualifying as a guardian gets only the existing owner-facing for_child projection on
# list/detail when current ward, horse and publication-audience evidence qualify. Withhold staff fields, drafts,
# receipts and commands. Cover missing/revoked ward, out-of-audience ward, ordinary removed trainer and eligible staff."

DRAFT = "Draft, not for owners: farrier invoice pending."
PENDING = "Sent for review, not for owners."
INTERNAL = "Internal only: staff rota."


async def _tr_stands_for_kid(db):
    """The horse's trainer is also, independently, a guardian of its minor owner, with the COMMUNICATION scope."""
    await db.guardian_links.insert_one({"id": "gl-tr", "barn_id": BARN, "student_profile_id": "sp-kid",
                                        "guardian_user_id": "tr", "status": "active", "version": 1,
                                        "authority_scopes": ["COMMUNICATION"]})


async def _h1_as_staff_left_it(db, as_):
    """h1's updates as staff left them before its owner removed the trainer: the reviewed update (published after a
    reviewer's note, with its receipts), a draft by request (its create receipt kept), an update sent for review and a
    published internal note; and the trainer's published update on h2, a horse they still train."""
    rows = {"published": await _reviewed(as_, "h1")}
    made = await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": DRAFT, "request_id": "rq-draft"})
    assert made.status_code in (200, 201), made.text
    rows["draft"] = made.json()
    sent = (await as_("tr").post("/api/owner-updates", json={"horse_id": "h1", "body": PENDING})).json()
    assert (await as_("tr").post(f"/api/owner-updates/{sent['id']}/submit")).status_code == 200
    rows["pending"] = sent
    rows["internal"] = {"id": "u-internal", "horse_id": "h1", "barn_id": BARN, "body": INTERNAL, "kind": "routine",
                        "visibility": "internal", "status": "published", "author_user_id": "mgr", "published_by": "mgr",
                        "published_at": "2026-12-01T09:00:00+00:00", "created_at": "2026-12-01T09:00:00+00:00",
                        "updated_at": "2026-12-01T09:00:00+00:00", "audience_user_ids": ["kid"]}
    await db.owner_updates.insert_one(dict(rows["internal"]))
    rows["h2"] = await _publish(as_, "tr", horse="h2", body="Mercury jumped clean.")
    return rows


async def _removed_from_h1(db, uid="tr"):
    """h1's owner removes the person from the horse (FD-27)."""
    await db.horses.update_one({"id": "h1"}, {"$addToSet": {"removed_custodian_user_ids": uid}})


async def _no_staff_command_on_h1(db, as_, uid, rows):
    """Every staff command on h1's updates gives the person the horse's own 404, and none of them changes anything:
    the preview, publish, edit, submit, send back, approve and archive, and the receipt of the draft's create."""
    before = {r["id"]: await db.owner_updates.find_one({"id": r["id"]}, {"_id": 0}) for r in rows.values()}
    api = as_(uid)
    draft, pending, published = rows["draft"]["id"], rows["pending"]["id"], rows["published"]["id"]
    reviewed = {"request_id": "rq-x", "reviewed_version": "v", "body": DRAFT, "audience_user_ids": ["kid"]}
    answers = {
        "preview": await api.get(f"/api/owner-updates/{draft}/publication-preview"),
        "publish": await api.post(f"/api/owner-updates/{draft}/publish", json=reviewed),
        "edit": await api.patch(f"/api/owner-updates/{draft}", json={"body": "Changed by someone removed."}),
        "submit": await api.post(f"/api/owner-updates/{draft}/submit"),
        "send_back": await api.post(f"/api/owner-updates/{pending}/request-changes", json={"review_note": "x"}),
        "approve": await api.post(f"/api/owner-updates/{pending}/approve", json={**reviewed, "body": PENDING}),
        "archive": await api.post(f"/api/owner-updates/{published}/archive"),
        "receipt": await api.get("/api/owner-updates/command-receipts/create/rq-draft"),
    }
    for name, answer in answers.items():
        assert answer.status_code == 404, (name, answer.text)
        assert answer.json()["detail"] == "Horse not found", (name, answer.text)
        assert DRAFT not in answer.text and PENDING not in answer.text and draft not in answer.text, (name, answer.text)
    for rid, was in before.items():
        assert await db.owner_updates.find_one({"id": rid}, {"_id": 0}) == was, rid


def test_a_removed_trainer_who_is_a_guardian_reads_only_the_for_child_copy():
    """The trainer of h1 is also a guardian of its minor owner. After the owner removes them from h1, their ward, the
    horse and the update's recorded readers all still qualify them as a guardian, so the list and the single read give
    them the published owner-facing update as a guardian reads it, with the child named, and nothing else of h1: not
    its staff fields (the reviewer's note, who reviewed or wrote it, the receipt, the stamp), the draft, the update sent
    for review or the internal note, and no command on any of them. The horse they still train keeps the staff view.
    The controls: the other guardian reads the same copy, and eligible staff read h1 whole and act on it."""
    async def seed(db):
        await _tr_stands_for_kid(db)

    async def check(db, as_):
        rows = await _h1_as_staff_left_it(db, as_)
        await _removed_from_h1(db)
        child_copy = OWNER_COPY | {"for_child"}
        published = rows["published"]["id"]

        listed = {u["id"]: u for u in (await as_("tr").get("/api/owner-updates")).json()}
        assert set(listed) == {published, rows["h2"]["id"]}
        assert set(listed[published]) == child_copy and listed[published]["body"] == f"For Tia: {TEXT}"
        assert listed[published]["for_child"] == "Tia"
        h2 = listed[rows["h2"]["id"]]   # the horse they still train: the staff view, receipt and all
        assert h2["author_user_id"] == "tr" and h2["publication"]["action"] == "publish" and "for_child" not in h2
        only_h1 = (await as_("tr").get("/api/owner-updates", params={"horse_id": "h1"})).json()
        assert [set(u) for u in only_h1] == [child_copy] and only_h1[0]["id"] == published
        assert (await as_("tr").get("/api/owner-updates", params={"horse_id": "h1", "status": "draft"})).json() == []
        assert (await as_("tr").get("/api/owner-updates", params={"horse_id": "h1", "status": "pending_review"})).json() == []
        by_status = (await as_("tr").get("/api/owner-updates", params={"status": "published"})).json()
        assert sorted(u["id"] for u in by_status) == sorted([published, rows["h2"]["id"]])
        assert all(set(u) == child_copy for u in by_status if u["horse_id"] == "h1")

        one = await as_("tr").get(f"/api/owner-updates/{published}")
        assert one.status_code == 200, one.text
        assert set(one.json()) == child_copy and one.json()["body"] == f"For Tia: {TEXT}"
        assert NOTE not in one.text and "publication" not in one.json()
        for hidden in ("draft", "pending", "internal"):
            got = await as_("tr").get(f"/api/owner-updates/{rows[hidden]['id']}")
            assert got.status_code == 404, (hidden, got.text)
            assert DRAFT not in got.text and PENDING not in got.text and INTERNAL not in got.text, got.text
        await _no_staff_command_on_h1(db, as_, "tr", rows)

        # The controls: the other guardian reads the same copy; eligible staff read h1 whole and act on it.
        assert [(u["id"], u["body"]) for u in (await as_("mom").get("/api/owner-updates")).json()] == [
            (published, f"For Tia: {TEXT}")]
        staff = {u["id"]: u for u in (await as_("mgr").get("/api/owner-updates", params={"horse_id": "h1"})).json()}
        assert set(staff) == {published, rows["draft"]["id"], rows["pending"]["id"], "u-internal"}
        whole = (await as_("mgr").get(f"/api/owner-updates/{published}")).json()
        assert whole["review_note"] == NOTE and whole["publication"]["action"] == "approve"
        edited = await as_("mgr").patch(f"/api/owner-updates/{rows['draft']['id']}", json={"body": "Edited by staff."})
        assert edited.status_code == 200 and edited.json()["body"] == "Edited by staff.", edited.text
    _scenario(check, seed=seed)


@pytest.mark.parametrize("why", ["revoked_link", "missing_ward", "out_of_audience", "not_a_guardian"])
def test_a_removed_trainer_without_a_qualifying_ward_reads_nothing_of_the_horse(why):
    """The same removed trainer when their guardianship does not qualify them for h1's update: their link to the child
    was revoked, the child's profile is gone (no current ward), the update was published to readers that did not
    include the child, or they were never a guardian (an ordinary removed trainer). The list leaves h1 out, the single
    read is a 404 for every h1 update, and no staff command on h1 is theirs. The horse they still train keeps the
    staff view."""
    async def seed(db):
        if why != "not_a_guardian":
            await _tr_stands_for_kid(db)

    async def check(db, as_):
        rows = await _h1_as_staff_left_it(db, as_)
        published = rows["published"]["id"]
        if why == "revoked_link":
            await db.guardian_links.update_one({"id": "gl-tr"}, {"$set": {"status": "revoked"}})
        elif why == "missing_ward":
            await db.student_profiles.delete_one({"id": "sp-kid"})
        elif why == "out_of_audience":
            await db.owner_updates.update_one({"id": published}, {"$set": {"audience_user_ids": ["adult"],
                                                                           "publication.audience_user_ids": ["adult"]}})
        await _removed_from_h1(db)
        listed = (await as_("tr").get("/api/owner-updates")).json()
        assert [u["id"] for u in listed] == [rows["h2"]["id"]] and "publication" in listed[0]
        assert (await as_("tr").get("/api/owner-updates", params={"horse_id": "h1"})).json() == []
        for name, row in rows.items():
            if name == "h2":
                continue
            got = await as_("tr").get(f"/api/owner-updates/{row['id']}")
            assert got.status_code == 404, (name, got.text)
            assert TEXT not in got.text and DRAFT not in got.text and INTERNAL not in got.text, got.text
        await _no_staff_command_on_h1(db, as_, "tr", rows)
        # The other guardian reads h1's update only where the child still qualifies. With the child's profile gone
        # they stand for no one, and read no list at all (test_a_guardian_without_a_standing_communication_link_...).
        mom = await as_("mom").get("/api/owner-updates")
        if why == "missing_ward":
            assert mom.status_code == 403, mom.text
        else:
            assert [u["id"] for u in mom.json()] == ([] if why == "out_of_audience" else [published])
    _scenario(check, seed=seed)


# ---------------- The repair packet on #1888 (comment 7519428258, 8 Dec 2026) ----------------

def test_a_ward_who_owns_the_horse_through_an_owner_record_is_read_for_by_their_guardian():
    """Owner-record recipients (#1888, r4841719349), a qualifying ward: h1's owner is an owner record of its barn,
    linked to the minor owner's account. The update is published to the ward, never to the record's id. The ward reads
    it as their own copy, and their guardian reads the guardian's copy with the child named, the owner's fields only. An
    owner record of another barn linked to the same ward (named on h2) makes no one a reader there."""
    async def seed(db):
        await db.owners.insert_many([{"id": "rec_kid", "barn_id": BARN, "linked_user_id": "kid"},
                                     {"id": "rec_far", "barn_id": "barn-far", "linked_user_id": "kid"}])
        await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec_kid"}})
        await db.horses.update_one({"id": "h2"}, {"$set": {"owner_id": "rec_far"}})

    async def check(db, as_):
        here = await _publish(as_, "tr")
        far = await _publish(as_, "tr", horse="h2", body="Mercury jumped clean.")
        assert here["audience_user_ids"] == ["kid"] and far["audience_user_ids"] == [], (here, far)
        kid = (await as_("kid").get("/api/owner-updates")).json()
        assert [(u["id"], u["body"]) for u in kid] == [(here["id"], "A good session.")]
        assert set(kid[0]) == OWNER_COPY
        mom = (await as_("mom").get("/api/owner-updates")).json()
        assert [(u["id"], u["body"], u["for_child"]) for u in mom] == [(here["id"], "For Tia: A good session.", "Tia")]
        assert set(mom[0]) == OWNER_COPY | {"for_child"}
        one = await as_("mom").get(f"/api/owner-updates/{here['id']}")
        assert one.status_code == 200 and set(one.json()) == OWNER_COPY | {"for_child"}, one.text
        assert (await as_("mom").get(f"/api/owner-updates/{far['id']}")).status_code in (403, 404)
        assert (await as_("kid").get(f"/api/owner-updates/{far['id']}")).status_code == 404
    _scenario(check, seed=seed)


@pytest.mark.parametrize("guardian", [True, False])
def test_a_removed_trainer_restores_no_private_staff_draft_of_the_horse(guardian):
    """The recovery-draft path (#1888, carried obligation): a staff member's private draft of an owner update (create,
    edit, review) is restored through core/recovery_communications.authorize. A trainer the owner removed from h1 is
    refused each of h1's (the horse's own 404), as the list and the single read refuse them, whether or not they are
    also a guardian of its minor owner; as a guardian they still read only the child's copy. The controls: eligible
    staff restore h1's, and the trainer restores one for h2, a horse they still train."""
    async def seed(db):
        if guardian:
            await _tr_stands_for_kid(db)

    async def check(db, as_):
        from fastapi import HTTPException
        from core import recovery_communications
        rows = await _h1_as_staff_left_it(db, as_)
        await _removed_from_h1(db)
        trainer, manager = ({"id": uid, "barn_id": BARN, **PEOPLE[uid]} for uid in ("tr", "mgr"))
        draft = await db.owner_updates.find_one({"id": rows["draft"]["id"]}, {"_id": 0})
        pending = await db.owner_updates.find_one({"id": rows["pending"]["id"]}, {"_id": 0})
        contexts = {
            "create": {"adapter": "owner_update_create", "subject_id": "h1"},
            "edit": {"adapter": "owner_update_edit", "subject_id": "h1", "record_id": draft["id"],
                     "source_version": draft["updated_at"]},
            "review": {"adapter": "owner_update_review", "subject_id": "h1", "record_id": pending["id"],
                       "source_version": pending["updated_at"]},
        }
        for name, context in contexts.items():
            with pytest.raises(HTTPException) as refused:
                await recovery_communications.authorize(db, trainer, context)
            assert refused.value.status_code == 404, (name, refused.value.detail)
            await recovery_communications.authorize(db, manager, context)   # the control: eligible staff
        await recovery_communications.authorize(db, trainer, {"adapter": "owner_update_create", "subject_id": "h2"})
        listed = (await as_("tr").get("/api/owner-updates", params={"horse_id": "h1"})).json()
        assert [set(u) for u in listed] == ([OWNER_COPY | {"for_child"}] if guardian else [])
    _scenario(check, seed=seed)


# ---------------- The consolidated B12 corrections on a4f1cd79 (#1888, comment 7522535876), item 4 ----------------

def _past_the_limits(beyond):
    """The ward (kid) owns the update's horse only past one of the old limits, the matching row written after every
    other: ``reverse_links``: kid is linked to 250 owner records of the barn, and h1's owner is the last of them;
    ``horses``: kid owns 550 other horses of the barn, and then h3."""
    async def seed(db):
        if beyond == "reverse_links":
            await db.owners.insert_many([{"id": f"rec_{i:03d}", "barn_id": BARN, "linked_user_id": "kid"}
                                         for i in range(250)])
            await db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec_249"}})
        else:
            await db.horses.insert_many([{"id": f"hf_{i:03d}", "barn_id": BARN, "name": f"Filler {i}", "owner_id": "kid"}
                                         for i in range(550)])
            await db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Vega", "trainer_id": "tr", "owner_id": "kid"})
    return seed


@pytest.mark.parametrize("beyond", ["reverse_links", "horses"])
def test_a_guardian_reads_for_a_ward_past_the_old_query_limits(beyond):
    """Item 4, a qualifying ward: kid owns the horse only past one of the old limits, and mom stands for kid. An update
    published to kid by management that may not message minors is hidden from kid; mom reads the guardian's copy in the
    list and alone (exact subject), and is told of it in kid's place. The controls: kid's own read follows the minor
    sender rule (hidden), and aunt, who stands for no one, reads nothing and is told nothing."""
    async def check(db, as_):
        from core import owner_update_email as oue
        horse = "h1" if beyond == "reverse_links" else "h3"
        published = await _publish(as_, "mgr", horse=horse)
        assert published["audience_user_ids"] == ["kid"], published
        mom = await as_("mom").get("/api/owner-updates")
        assert mom.status_code == 200, mom.text
        assert [(u["id"], u["for_child"]) for u in mom.json()] == [(published["id"], "Tia")], mom.text
        one = await as_("mom").get(f"/api/owner-updates/{published['id']}")
        assert one.status_code == 200 and set(one.json()) == OWNER_COPY | {"for_child"}, one.text
        doc = await db.owner_updates.find_one({"id": published["id"]}, {"_id": 0})
        assert await oue.care_update_audience(db, doc) == ["mom"]
        assert [u["id"] for u in (await as_("kid").get("/api/owner-updates")).json()] == []
        assert (await as_("aunt").get(f"/api/owner-updates/{published['id']}")).status_code in (403, 404)
    _scenario(check, seed=_past_the_limits(beyond))


def test_a_guardian_reads_nothing_more_once_the_wards_owner_record_link_past_the_limit_is_revoked():
    """Item 4, the revoked-link control for a ward: kid's link to the owner record past the old limit is undone after
    publication. kid no longer owns h1 through it, so mom reads nothing for kid there and is told nothing."""
    async def check(db, as_):
        from core import owner_update_email as oue
        published = await _publish(as_, "mgr")
        await db.owners.update_one({"id": "rec_249"}, {"$unset": {"linked_user_id": ""}})
        assert (await as_("mom").get("/api/owner-updates")).status_code == 403   # stands for no owner of a horse now
        assert (await as_("mom").get(f"/api/owner-updates/{published['id']}")).status_code in (403, 404)
        doc = await db.owner_updates.find_one({"id": published["id"]}, {"_id": 0})
        assert await oue.care_update_audience(db, doc) == []
    _scenario(check, seed=_past_the_limits("reverse_links"))


def test_a_guardian_linked_past_the_old_link_limit_reads_for_their_ward():
    """Item 4, the review of the successor: mom stands for 250 other students before kid, each link written first, so
    her link to kid is past the 200 links one read used to stop at. She reads the guardian's copy of kid's update in the
    list and alone, and is told of it in kid's place. The control: aunt, who stands for no one, reads nothing."""
    async def seed(db):
        link = await db.guardian_links.find_one({"id": "gl-mom"}, {"_id": 0})
        await db.guardian_links.delete_one({"id": "gl-mom"})
        await db.guardian_links.insert_many([{**link, "id": f"gl-other-{i:03d}", "student_profile_id": f"sp-other-{i:03d}"}
                                             for i in range(250)])
        await db.guardian_links.insert_one(link)

    async def check(db, as_):
        from core import owner_update_email as oue
        published = await _publish(as_, "mgr")
        assert published["audience_user_ids"] == ["kid"], published
        mom = await as_("mom").get("/api/owner-updates")
        assert mom.status_code == 200, mom.text
        assert [(u["id"], u["for_child"]) for u in mom.json()] == [(published["id"], "Tia")], mom.text
        one = await as_("mom").get(f"/api/owner-updates/{published['id']}")
        assert one.status_code == 200 and set(one.json()) == OWNER_COPY | {"for_child"}, one.text
        doc = await db.owner_updates.find_one({"id": published["id"]}, {"_id": 0})
        assert await oue.care_update_audience(db, doc) == ["mom"]
        assert (await as_("aunt").get(f"/api/owner-updates/{published['id']}")).status_code in (403, 404)
    _scenario(check, seed=seed)
