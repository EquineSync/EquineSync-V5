"""C65's carried urgency (the lead's rule of 3 Nov, and his ruling of 13 Nov 2026 on its gap).

A worker whose urgent need was superseded unread keeps an urgent need on the newer version: the newest version still
contains the urgent change they have not read. Before this file, the carry read only needs superseded by the version
being opened, so a worker off the horse's work for the whole of an intermediate version lost it: v1 urgent, unread;
v2 routine while they were off (their v1 need superseded by 2, no v2 need); back on the work; v3 routine opened their
need routine, and "done" was accepted with v1 unread. The carry now follows every urgent need of that worker in the
stay, open, superseded or closed as unassigned (the lead, 15 Nov 2026: an urgent change follows the worker for the
whole stay), that they never reviewed at its version or later (care_instruction_reviews._unread_urgent, the predicate
the merge's urgent_change_held shares through _unread_urgent_workers), and nothing else.

Real app and a local replica set; the review routes through their router over the same database. Dates are relative
to now."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_instruction_reviews as cir
from core.auth import create_token
from routes.care_instruction_reviews import build_router

BARN = "barn_carry"
USERS = {"mgr_k": "barn_manager", "groom_k": "groom", "groom_l": "groom"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "X-Active-Barn": BARN,
            "Content-Type": "application/json"}


def at(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Carry Barn", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                           "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS.items()])
    db.horses.insert_one({"id": "h_k", "barn_id": BARN, "name": "Kestrel", "status": "active"})
    db.horse_care_profiles.insert_one({"id": "hcp_k", "horse_id": "h_k", "barn_id": BARN,
                                       "feeding": {"grain_feed_type": "Senior", "amount": "2 qt"}})
    return db


def task(db, tid, user):
    due = at(days=1)
    db.tasks.insert_one({"id": tid, "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": f"Task {tid}",
                         "linked_horse_ids": ["h_k"], "assignee_user_id": user, "assignee_role": None,
                         "scheduled_at": due, "window_start": due, "window_end": due, "status": "scheduled",
                         "priority": "standard", "created_at": at(), "updated_at": at()})


def change(client, amount, *, urgent):
    r = client.post("/api/horse-ledger/h_k/care-plan-changes", headers=h("mgr_k"),
                    json={"reason": f"Vet: {amount}", "urgent": urgent, "sections": {"feeding": {"amount": amount}}})
    assert r.status_code == 200, r.text
    return r.json()["instruction_review"]["version"]


def as_(db, uid, method, path, **kw):
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {"id": uid, "role": USERS[uid], "barn_id": BARN, "full_name": uid.title()}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                r = await getattr(c, method)(path, **kw)
                return r.status_code, r.json()
        finally:
            mongo.close()
    return asyncio.run(go())


def complete(client, uid, tid, key):
    return client.post(f"/api/tasks/{tid}/complete", headers=h(uid), json={"client_completion_id": key, "outcome": "done"})


def need(db, uid, version):
    return db[cir.REVIEWS].find_one({"horse_id": "h_k", "worker_id": uid, "version": version}, {"_id": 0})


def _items(db, uid):
    status, body = as_(db, uid, "get", "/api/care/instruction-reviews/mine")
    assert status == 200, body
    return {i["horse_id"]: i for i in body["items"]}


def _listed(db, uid, horse_id):
    items = _items(db, uid)
    assert horse_id in items, items
    return items[horse_id]


def _review_from(db, uid, item):
    """Review as the screen does: from the list's item, its horse and version."""
    return as_(db, uid, "post", f"/api/care/instruction-reviews/horses/{item['horse_id']}/review",
               json={"version": item["version"]})


def test_off_the_work_for_a_whole_routine_version_still_carries_the_unread_urgent_change(client, on, db):
    task(db, "t_k", "groom_k")
    assert change(client, "none", urgent=True) == 1                 # urgent: the groom must review it
    assert need(db, "groom_k", 1)["urgent"] is True
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})   # off the work, nothing read meanwhile
    assert change(client, "1 qt", urgent=False) == 2                 # routine, while they are off
    assert need(db, "groom_k", 1)["status"] == "superseded" and need(db, "groom_k", 2) is None
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})   # back on the work
    assert change(client, "1.5 qt", urgent=False) == 3               # routine again
    v3 = need(db, "groom_k", 3)
    assert v3["status"] == "open" and v3["urgent"] is True and v3["urgent_carried"] is True, v3
    held = complete(client, "groom_k", "t_k", "carry-done-0001")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 3})
    assert status == 200, body
    assert complete(client, "groom_k", "t_k", "carry-done-0002").status_code == 200


def _off_for_v2(client, db):
    """v1 urgent and unread; v2 routine while the groom is off the work; back on. Returns v1's urgent_since."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    since = need(db, "groom_k", 1)["urgent_since"]
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})
    change(client, "1 qt", urgent=False)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})
    return since


def test_the_carried_hold_keeps_when_the_unread_urgency_began(client, on, db):
    since = _off_for_v2(client, db)
    change(client, "1.5 qt", urgent=False)
    assert need(db, "groom_k", 3)["urgent_since"] == since


def test_a_later_review_ends_the_carry(client, on, db):
    _off_for_v2(client, db)
    status, body = as_(db, "groom_k", "get", "/api/care/instruction-reviews/mine")   # opens their v2 need, carried
    assert status == 200 and need(db, "groom_k", 2)["urgent"] is True
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 2})
    assert status == 200, body                                     # reading v2 shows v1 too
    change(client, "1.5 qt", urgent=False)
    assert need(db, "groom_k", 3)["urgent"] is False               # nothing unread is carried


def test_an_urgent_need_closed_as_unassigned_still_carries(client, on, db):
    """The lead, 15 Nov 2026: an urgent change follows the worker for the whole stay. Whether anyone read the horse
    while the groom was off its work (closing their need as unassigned) changes nothing."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})
    as_(db, "mgr_k", "get", "/api/care/instruction-reviews/horses/h_k")   # a read settles: v1 closes as unassigned
    assert need(db, "groom_k", 1)["status"] == "unassigned"
    change(client, "1 qt", urgent=False)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})
    change(client, "1.5 qt", urgent=False)
    v3 = need(db, "groom_k", 3)
    assert v3["urgent"] is True and v3["urgent_carried"] is True, v3


def test_unassigned_while_v1_is_current_then_routine_v2_the_worker_back_is_held_until_v1_is_read(client, on, db):
    """The lead's exact path: unassigned while urgent v1 is current, routine v2 lands, the groom comes back."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})
    as_(db, "groom_l", "get", "/api/care/instruction-reviews/mine")        # another worker's read: any settle will do
    as_(db, "mgr_k", "get", "/api/care/instruction-reviews/horses/h_k")
    assert need(db, "groom_k", 1)["status"] == "unassigned"
    change(client, "1 qt", urgent=False)                                    # v2 skips the unassigned need
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})  # back on the work
    held = complete(client, "groom_k", "t_k", "carry-done-0101")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    assert need(db, "groom_k", 2)["urgent"] is True
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 2})
    assert status == 200, body                                              # reading v2 shows v1 too
    assert complete(client, "groom_k", "t_k", "carry-done-0102").status_code == 200


def test_an_earlier_stays_unread_urgent_need_never_carries_into_this_stay(client, on, db):
    _off_for_v2(client, db)
    db.horses.update_one({"id": "h_k"}, {"$set": {"moved_at": at()}})   # it left and came back, just now
    change(client, "1.5 qt", urgent=False)
    assert need(db, "groom_k", 3)["urgent"] is False


def test_a_worker_who_left_the_barn_and_rejoined_still_has_the_unread_urgent_change_carried(client, on, db):
    """Leaving closes and rewrites nothing; back in the barn and on the work, the urgent change they never read is
    carried into the next version, as for anyone off the work for a while."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})
    db.users.update_one({"id": "groom_k"}, {"$set": {"barn_id": "barn_elsewhere"}})   # left the barn
    change(client, "1 qt", urgent=False)
    db.users.update_one({"id": "groom_k"}, {"$set": {"barn_id": BARN}})                # rejoined
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})
    change(client, "1.5 qt", urgent=False)
    assert need(db, "groom_k", 3)["urgent"] is True



# ---------------- the hold reads the whole-stay rule itself (the lead's ruling (b), 15 Nov 2026) ----------------

def test_completing_early_beyond_the_window_is_held_until_the_urgent_change_is_read(client, on, db):
    """The groom's only task on the horse is now due beyond the seven days, and they complete it early. The hold's own
    settle closes their need as unassigned; the hold still refuses, and their review (with no open need) clears it."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"scheduled_at": at(days=10), "window_start": at(days=10)}})
    held = complete(client, "groom_k", "t_k", "carry-done-0201")
    assert held.status_code == 409 and held.json()["detail"]["code"] == "instruction_review_required", held.text
    assert held.json()["detail"]["versions"] == {"h_k": 1}
    assert need(db, "groom_k", 1)["status"] == "unassigned"
    item = _listed(db, "groom_k", "h_k")                                    # the screen's list shows what holds them
    assert (item["version"], item["urgent"], [c["version"] for c in item["changes"]]) == (1, True, [1])
    status, body = _review_from(db, "groom_k", item)
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert body["review"]["reviewed_versions"] == [1]
    assert complete(client, "groom_k", "t_k", "carry-done-0202").status_code == 200
    assert "h_k" not in _items(db, "groom_k")                               # cleared, so no longer listed


def test_after_a_routine_change_with_no_open_need_the_worker_is_held_and_may_review(client, on, db):
    """The same, after routine v2 lands while the task is beyond the window: no need for v2 at all."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"scheduled_at": at(days=10), "window_start": at(days=10)}})
    change(client, "1 qt", urgent=False)
    assert need(db, "groom_k", 2) is None
    held = complete(client, "groom_k", "t_k", "carry-done-0203")
    assert held.status_code == 409 and held.json()["detail"]["versions"] == {"h_k": 2}, held.text
    item = _listed(db, "groom_k", "h_k")
    assert (item["version"], item["urgent"]) == (2, True) and {1, 2} <= {c["version"] for c in item["changes"]}
    status, body = _review_from(db, "groom_k", item)
    assert status == 200 and body["review"]["status"] == "reviewed", body
    assert 1 in body["review"]["reviewed_versions"]                       # v1 was shown and is in the digest
    assert body["review"]["reviewed_versions"] == [c["version"] for c in item["changes"]]   # what was shown is what was kept
    assert complete(client, "groom_k", "t_k", "carry-done-0204").status_code == 200
    assert "h_k" not in _items(db, "groom_k")


def test_a_review_without_an_open_need_is_refused_to_someone_owed_nothing(client, on, db):
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=False)                                    # routine only
    status, body = as_(db, "groom_l", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 1})
    assert status == 404 and body["detail"]["code"] == "instruction_review_not_needed", body


def test_an_unread_urgent_change_more_than_twenty_versions_back_is_always_shown(client, on, db):
    """Reviewing the current version clears every lower urgent need, so the review shows each urgent change the worker
    is owed, however far back, beside the newest twenty."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "cancelled"}})   # off the work
    for i in range(21):
        change(client, f"{i + 1} qt", urgent=False)                         # v2 .. v22
    db.tasks.update_one({"id": "t_k"}, {"$set": {"status": "scheduled"}})  # back
    status, body = as_(db, "groom_k", "get", "/api/care/instruction-reviews/mine")
    assert status == 200, body
    item = next(i for i in body["items"] if i["horse_id"] == "h_k")
    shown = [c["version"] for c in item["changes"]]
    assert item["version"] == 22 and 1 in shown and len(shown) == 21, shown
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 22})
    assert status == 200 and 1 in body["review"]["reviewed_versions"], body


# ---------------- the lead's delta review of 31ca02ec (15 Nov 2026) ----------------

def test_a_worker_with_many_old_urgent_rows_still_sees_the_horse_that_holds_them(client, on, db):
    """Old urgent needs pile up: cleared, from earlier stays, on horses gone from the barn. Nothing prunes them, so the
    list reads which horses they name, never a capped page of rows, or the held horse falls off it."""
    db[cir.REVIEWS].insert_many([{
        "id": f"cir_old_{i:04d}", "horse_id": f"h_gone_{i:04d}", "barn_id": BARN, "worker_id": "groom_k",
        "version": 1, "change_id": f"cic_old_{i:04d}", "status": "superseded", "urgent": True,
        "urgent_since": at(days=-60), "opened_at": at(days=-60), "closed_at": at(days=-59),
        "superseded_by_version": 2} for i in range(150)])
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    db.tasks.update_one({"id": "t_k"}, {"$set": {"scheduled_at": at(days=10), "window_start": at(days=10)}})
    held = complete(client, "groom_k", "t_k", "carry-done-0301")
    assert held.status_code == 409, held.text
    assert need(db, "groom_k", 1)["status"] == "unassigned"
    item = _listed(db, "groom_k", "h_k")
    status, body = _review_from(db, "groom_k", item)
    assert status == 200 and body["review"]["status"] == "reviewed", body


def test_a_settle_closing_the_need_mid_review_still_records_the_review_of_an_owed_worker(client, on, db, monkeypatch):
    """The need is open when the review reads it; a settle racing it closes it as unassigned before the review's write.
    The worker is still owed the urgent change, so the review is written in one step from unassigned, never a 404."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    assert need(db, "groom_k", 1)["status"] == "open"
    real = cir._shown_changes
    raced = []

    async def a_settle_races(mdb, horse, worker_id, version):
        if not raced:
            raced.append(True)
            await mdb[cir.REVIEWS].update_one({"worker_id": worker_id, "horse_id": horse["id"], "status": "open"},
                                              {"$set": {"status": "unassigned", "closed_at": at()}})
        return await real(mdb, horse, worker_id, version)
    monkeypatch.setattr(cir, "_shown_changes", a_settle_races)
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 1})
    assert raced and status == 200 and body["review"]["status"] == "reviewed", body
    assert need(db, "groom_k", 1)["status"] == "reviewed"


# ---------------- the lead's follow-up to #1478 (15 Nov 2026) ----------------

def test_a_worker_with_more_than_a_hundred_open_needs_still_sees_the_urgent_one(client, on, db):
    """Unreviewed routine changes pile up as open needs, and the barn has more horses than one read keeps. The list
    reads which horses the open needs name, never a capped page of them, and lists every open need, so the urgent one
    is never left out while the hold refuses on it. 220 needs, past the 200 rows the list used to stop at (CodeRabbit
    on #1535)."""
    others = [f"h_many_{i:03d}" for i in range(220)]   # past both caps removed: the 100-row page and the 200-row list
    db.horses.insert_many([{"id": hid, "barn_id": BARN, "name": f"Horse {i}", "status": "active"}
                           for i, hid in enumerate(others)])
    due = at(days=1)
    db.tasks.insert_many([{"id": f"t_many_{i:03d}", "tenant_id": "default", "barn_id": BARN, "category": "custom",
                           "title": f"Task {i}", "linked_horse_ids": [hid], "assignee_user_id": "groom_k",
                           "assignee_role": None, "scheduled_at": due, "window_start": due, "window_end": due,
                           "status": "scheduled", "priority": "standard", "created_at": at(), "updated_at": at()}
                          for i, hid in enumerate(others)])
    db[cir.REVIEWS].insert_many([{
        "id": f"cir_many_{i:03d}", "horse_id": hid, "barn_id": BARN, "worker_id": "groom_k", "version": 1,
        "change_id": f"cic_many_{i:03d}", "status": "open", "urgent": False, "urgent_since": None,
        "opened_at": at(days=-5), "closed_at": None, "reviewed_at": None, "review_digest": None,
        "superseded_by_version": None} for i, hid in enumerate(others)])
    task(db, "t_k", "groom_k")                                                  # the urgent horse's work comes last
    change(client, "none", urgent=True)
    held = complete(client, "groom_k", "t_k", "carry-done-0401")
    assert held.status_code == 409, held.text
    items = _items(db, "groom_k")
    assert (items["h_k"]["version"], items["h_k"]["urgent"]) == (1, True)
    assert set(others) <= set(items)              # every open need is listed, routine ones too: no page of rows


def test_a_review_raced_by_a_new_version_is_told_to_review_the_current_one(client, on, db, monkeypatch):
    """A settle closes the need as unassigned while the review reads it, and a newer version lands too. The one-step
    retry must not record the old version as read: the worker is told to review the current one."""
    task(db, "t_k", "groom_k")
    change(client, "none", urgent=True)
    real = cir._shown_changes
    raced = []

    async def a_settle_and_a_new_version(mdb, horse, worker_id, version):
        if not raced:
            raced.append(True)
            await mdb[cir.REVIEWS].update_one({"worker_id": worker_id, "horse_id": horse["id"], "status": "open"},
                                              {"$set": {"status": "unassigned", "closed_at": at()}})
            first = await mdb[cir.CHANGES].find_one({"horse_id": horse["id"], "version": 1}, {"_id": 0})
            await mdb[cir.CHANGES].insert_one({**first, "id": "cic_raced_v2", "version": 2, "urgent": False,
                                               "created_at": at()})
        return await real(mdb, horse, worker_id, version)
    monkeypatch.setattr(cir, "_shown_changes", a_settle_and_a_new_version)
    status, body = as_(db, "groom_k", "post", "/api/care/instruction-reviews/horses/h_k/review", json={"version": 1})
    assert raced and status == 409, body
    assert body["detail"]["code"] == "instruction_version_superseded" and body["detail"]["current_version"] == 2, body
    assert need(db, "groom_k", 1)["status"] == "unassigned"                    # never recorded as read
