"""R001 custom programs through the mounted API and transactional database."""

import pytest

import test_rider_profile as profile_fixtures
from test_rider_profile import BARN, get, h, ok
from core.auth import create_token

db = profile_fixtures.db


def definition(name="Arena practice"):
    return {
        "name": name,
        "discipline": "Flatwork",
        "levels": [
            {
                "id": "first",
                "name": "Introduction",
                "steps": [
                    {"id": "care", "name": "Care routine", "category": "care"},
                    {"id": "groom", "name": "Grooming routine", "category": "grooming"},
                    {"id": "tack", "name": "Tack routine", "category": "tack_management"},
                ],
            },
            {
                "id": "second",
                "name": "Next exercises",
                "steps": [{"id": "ride", "name": "Practice turns", "category": "riding"}],
            },
        ],
    }


@pytest.fixture
def programs(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "practice,rider_programs")
    return db


def post(client, path, key, version=0, user="trainer_rp", **body):
    return client.post(
        "/api/" + path, headers=h(user), json={"request_id": key, "expected_version": version, **body}
    )


def enroll(client, rider, program, revision=1, **extra):
    return post(
        client,
        f"riders/{rider}/program/enroll",
        f"assign-{rider}-{revision}",
        program_id=program,
        revision=revision,
        level_id="first",
        **extra,
    )


def test_custom_revisions_marks_advancement_and_retry(client, programs):
    bad = definition()
    bad["levels"][0]["steps"].pop()
    assert post(client, "rider-programs", "create-bad", definition=bad).status_code == 422
    create = lambda: post(client, "rider-programs", "create-program", definition=definition())
    saved = ok(create())
    assert ok(create()) == saved
    pid = saved["program_id"]
    enrollment = ok(enroll(client, "r_adult", pid))["enrollment_id"]
    base = "riders/r_adult/program"
    for n, step in enumerate(("care", "groom", "tack"), 1):

        def mark():
            return post(client, base + "/mark", "mark-" + step, n, enrollment_id=enrollment, step_id=step)

        reply = ok(mark())
        assert ok(mark()) == reply
    progress = ok(get(client, "r_adult", "rider_rp"))["rider_program"]["current"]
    assert progress["level_id"] == "first" and len(progress["marks"]) == 3
    assert all(m["by"] == "trainer_rp" and m["at"] for m in progress["marks"])
    assert (
        post(
            client, base + "/advance", "move-level", 1, enrollment_id=enrollment, level_id="second"
        ).status_code
        == 409
    )
    ok(post(client, base + "/advance", "move-level", 4, enrollment_id=enrollment, level_id="second"))
    ok(
        post(
            client,
            f"rider-programs/{pid}/revisions",
            "edit-program",
            1,
            definition=definition("Revised wording"),
        )
    )
    old = ok(get(client, "r_adult", "rider_rp"))["rider_program"]["current"]
    assert old["definition"]["name"] == "Arena practice" and old["level_id"] == "second"
    assert old["events"][-1]["kind"] == "advanced" and old["events"][-1]["at"]
    ok(enroll(client, "r_adult", pid, 2, version=5, enrollment_id=enrollment))
    assert (
        post(
            client, base + "/mark", "stale-same-version", 1, enrollment_id=enrollment, step_id="care"
        ).status_code
        == 409
    )
    new = ok(get(client, "r_adult", "rider_rp"))["rider_program"]["current"]
    assert new["revision"] == 2 and new["marks"] == [] and new["level_id"] == "first"
    previous = ok(client.get(f"/api/{base}/history/{enrollment}", headers=h("rider_rp")))
    assert previous["marks"] == old["marks"] and previous["ended_at"]


def test_program_family_and_staff_authority_changes(client, programs):
    pid = ok(post(client, "rider-programs", "create-program", definition=definition()))["program_id"]
    eid = ok(enroll(client, "r_minor", pid))["enrollment_id"]
    path = "riders/r_minor/program"
    for uid in ("minor_rp", "manager_rp", "owner_rp", "admin_rp"):
        assert "rider_program" not in ok(get(client, "r_minor", uid))
        assert client.get("/api/" + path, headers=h(uid)).status_code == 404
    assert "rider_program" not in ok(get(client, "r_paid", "payer_rp"))
    assert ok(get(client, "r_minor", "guardian_rp"))["rider_program"]["can_manage"] is False
    assert (
        post(
            client, path + "/mark", "family-mark", 1, "guardian_rp", enrollment_id=eid, step_id="care"
        ).status_code
        == 404
    )
    programs.users.update_one({"id": "guardian_rp"}, {"$set": {"role": "barn_manager"}})
    staff_guardian = {"Authorization": "Bearer " + create_token("guardian_rp", "barn_manager", BARN)}
    profile = "/api/riders/r_minor/profile"
    assert ok(client.get(profile, headers=staff_guardian))["rider_program"]["current"]["id"] == eid
    programs.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    assert "rider_program" not in ok(client.get(profile, headers=staff_guardian))
    programs.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "successor"}})
    assert enroll(client, "r_minor", pid).status_code == 404  # stored success cannot replay
    assert "rider_program" not in ok(get(client, "r_minor"))
    assert client.get("/api/" + path, headers=h("other_bm")).status_code == 404


def test_programs_dormant_preserve_profile(client, db):
    assert "rider_program" not in ok(get(client, "r_adult"))
    assert ok(client.get("/api/practice/available", headers=h())) == {"available": True}
    assert client.get("/api/rider-programs", headers=h()).status_code == 404
    assert post(client, "rider-programs", "create-program", definition=definition()).status_code == 404


def test_substitute_successor_and_cross_barn_program_isolation(client, programs):
    def trainer(uid, barn):
        programs.users.insert_one(
            {
                "id": uid,
                "role": "trainer",
                "barn_id": barn,
                "full_name": uid,
                "email": uid + "@example.test",
                "account_status": "active",
                "role_status": "active",
            }
        )
        return {"Authorization": "Bearer " + create_token(uid, "trainer", barn)}

    sub = trainer("sub", BARN)
    away = trainer("away", "barn_rp_other")
    pid = ok(post(client, "rider-programs", "original", definition=definition()))["program_id"]
    eid = ok(enroll(client, "r_minor", pid))["enrollment_id"]
    path = "/api/riders/r_minor/program"
    programs.lessons.update_one({"id": "l_minor"}, {"$set": {"substitute_trainer_id": "sub"}})
    for headers in (sub, away):
        assert ok(client.get("/api/rider-programs", headers=headers))["programs"] == []
        assert client.get(path, headers=headers).status_code == 404
        assert (
            client.post(
                path + "/mark",
                headers=headers,
                json={
                    "request_id": "mark-test",
                    "expected_version": 1,
                    "enrollment_id": eid,
                    "step_id": "care",
                },
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/rider-programs/{pid}/revisions",
                headers=headers,
                json={"request_id": "edit-test", "expected_version": 1, "definition": definition()},
            ).status_code
            == 404
        )

    programs.riders.update_one({"id": "r_minor"}, {"$set": {"trainer_id": "sub"}})
    assert ok(client.get(path, headers=sub)) == {"current": None, "can_manage": True}
    assert ok(client.get(path, headers=h("guardian_rp"))) == {"current": None, "can_manage": False}
    assert (
        client.post(
            path + "/enroll",
            headers=sub,
            json={
                "request_id": "new-assignment",
                "expected_version": 0,
                "program_id": pid,
                "revision": 1,
                "level_id": "first",
            },
        ).status_code
        == 404
    )
    assert enroll(client, "r_minor", pid).status_code == 404
    assert client.get(path + "/history/" + eid, headers=sub).status_code == 404


def test_committed_lost_reply_and_changed_membership_replay(client, programs, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import AutoReconnect

    pid = ok(post(client, "rider-programs", "original", definition=definition()))["program_id"]
    original = AsyncIOMotorClientSession.with_transaction

    async def lose_reply(session, *args, **kwargs):
        await original(session, *args, **kwargs)
        raise AutoReconnect("Synthetic response loss after commit")

    with monkeypatch.context() as patch:
        patch.setattr(AsyncIOMotorClientSession, "with_transaction", lose_reply)
        assert enroll(client, "r_minor", pid).status_code == 503
    actual = ok(enroll(client, "r_minor", pid))
    assert programs.rider_program_enrollments.count_documents({}) == 1
    assert actual["enrollment_id"] == ok(get(client, "r_minor"))["rider_program"]["current"]["id"]
    assert (
        post(
            client,
            "riders/r_minor/program/enroll",
            "assign-r_minor-1",
            0,
            program_id=pid,
            revision=1,
            level_id="second",
        ).status_code
        == 409
    )
    programs.account_memberships.insert_one(
        {
            "id": "ended",
            "user_id": "trainer_rp",
            "barn_id": BARN,
            "account_type": "facility",
            "role": "trainer",
            "membership_status": "revoked",
        }
    )
    assert enroll(client, "r_minor", pid).status_code == 404
    assert "rider_program" not in ok(get(client, "r_minor", "guardian_rp"))


@pytest.mark.parametrize(
    "change",
    [
        {"authority_scopes": []},
        {"expires_at": "2001-01-01T00:00:00Z"},
        {"consent_status": "revoked"},
        {"student_profile_id": "other_child"},
    ],
)
def test_guardian_standing_required_even_for_empty_projection(client, programs, change):
    assert ok(get(client, "r_minor", "guardian_rp"))["rider_program"] == {
        "current": None,
        "can_manage": False,
    }
    programs.guardian_links.update_one({"id": "gl"}, {"$set": change})
    assert client.get("/api/riders/r_minor/program", headers=h("guardian_rp")).status_code == 404
    assert "rider_program" not in get(client, "r_minor", "guardian_rp").json()


def test_only_released_starters_copy_independently(client, programs, monkeypatch):
    import json
    from core import rider_program_starters as starters

    catalog = lambda: ok(client.get("/api/rider-programs", headers=h()))
    assert catalog()["starters"] == []
    copy = lambda: post(
        client, "rider-programs/copy-starter", "copy-example", starter_id="synthetic", starter_version=1
    )
    assert copy().status_code == 404
    snapshot = json.dumps(definition("Synthetic demonstration"))
    monkeypatch.setattr(starters, "RELEASED", {("synthetic", 1): snapshot})
    result = ok(copy())
    assert (
        ok(copy()) == result and catalog()["programs"][0]["definition"]["name"] == "Synthetic demonstration"
    )
    pid = result["program_id"]
    ok(post(client, f"rider-programs/{pid}/revisions", "customize", 1, definition=definition("My revision")))
    assert starters.RELEASED[("synthetic", 1)] == snapshot
    monkeypatch.setattr(
        starters, "RELEASED", {("synthetic", 2): json.dumps(definition("Another demonstration"))}
    )
    assert catalog()["programs"][0]["definition"]["name"] == "My revision"
    for row in programs.rider_program_revisions.find({"program_id": pid}):
        assert row["starter_source"] == {"id": "synthetic", "version": 1}


def test_rider_reassignment_during_mark_retries_against_live_contract(client, programs, monkeypatch):
    from core import rider_programs

    pid = ok(post(client, "rider-programs", "original", definition=definition()))["program_id"]
    eid = ok(enroll(client, "r_minor", pid))["enrollment_id"]
    original_fence = rider_programs.fence
    changed = []

    async def reassign_before_fence(store, collection, row):
        if collection == "riders" and not changed:
            changed.append(True)
            programs.riders.update_one({"_id": row["_id"]}, {"$unset": {"trainer_id": ""}})
        await original_fence(store, collection, row)

    monkeypatch.setattr(rider_programs, "fence", reassign_before_fence)
    assert (
        post(
            client, "riders/r_minor/program/mark", "mark-once", 1, enrollment_id=eid, step_id="care"
        ).status_code
        == 404
    )
    assert changed
    assert programs.rider_program_enrollments.find_one({"_id": eid})["marks"] == []
    assert programs.rider_program_receipts.count_documents({"action": "mark"}) == 0


def test_an_adult_riders_guardian_reads_the_program_until_the_rider_takes_over_the_billing(client, programs):
    programs.guardian_links.insert_one({"id": "gl_ada", "barn_id": BARN, "guardian_user_id": "guardian_rp", "student_profile_id": "s_rider",
                                        "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    pid = ok(post(client, "rider-programs", "create-program", definition=definition()))["program_id"]
    eid = ok(enroll(client, "r_adult", pid))["enrollment_id"]
    read = lambda: client.get("/api/riders/r_adult/program", headers=h("guardian_rp"))
    assert ok(read())["current"]["id"] == eid and ok(read())["can_manage"] is False
    pays = lambda payer: programs.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_adult", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})
    pays("rider_rp")  # her own login accepts paying for herself
    assert read().status_code == 404
    assert ok(client.get("/api/riders/r_adult/program", headers=h("rider_rp")))["current"]["id"] == eid
    pays("guardian_rp")  # a guardian who still pays part keeps their place
    assert ok(read())["current"]["id"] == eid
