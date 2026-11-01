"""FF-07-R008: recipient notices for transfers and grants.

- Every transfer stage tells the people it concerns, in-app, once: create
  (the new owner; the source barn's management when it must approve),
  barn approval (the new owner and the owner), acceptance (the owner and the
  barns' management) and cancel (the other party). Never the person acting; a
  retry of a stage adds nothing.
- Grant, terms and removal notices follow the minor communication rules: a
  13 to 17 year old is told and their guardians are copied; an under-13 is
  not told directly, their guardians are; with nobody left, nothing reaches
  the minor alone and the action still completes.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_transfer_continuity as hct  # noqa: E402
import test_leasee_grants as fd08t  # noqa: E402
from core import hlc_notices  # noqa: E402
from core import minor_communication as mc  # noqa: E402

_quiet_audit = fd08t._quiet_audit


async def _told(db, tid):
    rows = await db.notifications.find({"event_id": tid}, {"_id": 0, "user_id": 1, "event_type": 1}).to_list(100)
    return sorted((r["event_type"], r["user_id"]) for r in rows)


def test_each_transfer_stage_tells_the_people_it_concerns_once(monkeypatch):
    async def check(as_user, db):
        created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "nina"})
        assert created.status_code == 200, created.text
        tid = created.json()["id"]
        assert created.json()["status"] == "owner_approved"     # barn-a to barn-b: the source barn approves first
        assert await _told(db, tid) == [("horse_transfer.barn_approval_needed", "mgr-a"),
                                        ("horse_transfer.created", "nina")]
        approved = await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})
        assert approved.status_code == 200, approved.text
        told = await _told(db, tid)
        assert ("horse_transfer.barn_approved_to", "nina") in told and ("horse_transfer.barn_approved_from", "olive") in told
        accepted = await hct._accept(as_user, tid)
        assert accepted.status_code == 200, accepted.text
        told = await _told(db, tid)
        assert ("horse_transfer.accepted", "olive") in told
        assert {u for e, u in told if e == "horse_transfer.accepted_barn"} == {"mgr-a", "mgr-b"}
        assert not any(u == "nina" and e.startswith("horse_transfer.accepted") for e, u in told)  # not the actor
        # A retry of the same acceptance adds nothing.
        before = len(told)
        again = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert again.status_code == 200, again.text
        assert len(await _told(db, tid)) == before
    hct._run(check, monkeypatch)


def test_a_canceled_transfer_tells_the_other_party(monkeypatch):
    async def check(as_user, db):
        tid = await hct._proposed(as_user)
        canceled = await as_user("olive").post(f"/api/horse-transfers/{tid}/cancel", json={})
        assert canceled.status_code == 200, canceled.text
        told = await _told(db, tid)
        assert ("horse_transfer.canceled", "nina") in told and ("horse_transfer.canceled", "olive") not in told
    hct._run(check, monkeypatch)


def _rules(monkeypatch, table):
    async def resolve(db, *, barn_id, user_ids):
        return [{"user_id": u, **table[u]} for u in user_ids if u in table]
    monkeypatch.setattr(mc, "resolve_minor_recipients", resolve)


def test_grant_notices_follow_the_minor_rules(monkeypatch):
    db = fd08t._db()
    db.users.rows += [{"id": "teen-1", "role": "rider", "barn_id": "barn-1", "email": "teen@x.test"},
                      {"id": "kid-1", "role": "rider", "barn_id": "barn-1", "email": "kid@x.test"},
                      {"id": "lone-1", "role": "rider", "barn_id": "barn-1", "email": "lone@x.test"}]
    _rules(monkeypatch, {
        "teen-1": {"rule": mc.RULE_GUARDIAN_COPY, "guardian_user_ids": ["mom-1"], "minor_status": "minor_13_17"},
        "kid-1": {"rule": mc.RULE_GUARDIAN_ONLY, "guardian_user_ids": ["dad-1"], "minor_status": "minor_under_13"},
        "lone-1": {"rule": mc.RULE_GUARDIAN_ONLY, "guardian_user_ids": [], "minor_status": "minor_under_13"},
    })
    for uid in ("teen-1", "kid-1", "lone-1", "lessee-1"):
        r = fd08t._grant(db, fd08t.OWNER, user_id=uid)
        assert r.status_code == 200, (uid, r.text)
    granted = sorted(n["user_id"] for n in db.notifications.rows if n["event_type"] == "leasee_grant.granted")
    # teen and mom; dad in place of the kid; nobody for the guardian-less kid; the adult lessee directly.
    assert granted == ["dad-1", "lessee-1", "mom-1", "teen-1"]
    # The lone kid's grant still completed.
    assert any(g["grantee_user_id"] == "lone-1" and g["status"] == "active" for g in db.horse_access_grants.rows)


def test_the_helper_never_tells_the_actor_or_repeats_people(monkeypatch):
    db = fd08t._db()
    _rules(monkeypatch, {"teen-1": {"rule": mc.RULE_GUARDIAN_COPY, "guardian_user_ids": ["mom-1"]}})
    ids = asyncio.run(hlc_notices.recipients(db, barn_id="barn-1", user_ids=["teen-1", "teen-1", "olive"],
                                             exclude=["olive"]))
    assert ids == ["teen-1", "mom-1"]



def test_only_people_who_can_act_on_transfers_are_told_and_a_retry_resends_what_was_lost(monkeypatch):
    async def check(as_user, db):
        await db.users.insert_one(hct._u("bo-a", "barn_owner", "barn-a"))   # cannot see transfers here
        created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "nina"})
        tid = created.json()["id"]
        assert "bo-a" not in {u for _e, u in await _told(db, tid)}
        assert (await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})).status_code == 200
        accepted = await hct._accept(as_user, tid)
        assert accepted.status_code == 200, accepted.text
        # The acceptance notices were lost (a failure after the commit leaves them due): the new
        # owner's retry resends them, once.
        await db.notifications.delete_many({"event_id": tid, "event_type": {"$regex": "^horse_transfer.accepted"}})
        await db.horse_transfer_requests.update_one({"id": tid}, {"$set": {"acceptance_notices": "due"}})
        again = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert again.status_code == 200, again.text
        told = await _told(db, tid)
        assert ("horse_transfer.accepted", "olive") in told
        assert {u for e, u in told if e == "horse_transfer.accepted_barn"} == {"mgr-a", "mgr-b"}
        once = len(told)
        await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert len(await _told(db, tid)) == once
        assert (await db.horse_transfer_requests.find_one({"id": tid}))["acceptance_notices"] == "sent"
    hct._run(check, monkeypatch)


def test_a_retry_never_back_fills_a_transfer_accepted_before_these_notices(monkeypatch):
    async def check(as_user, db):
        created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "nina"})
        tid = created.json()["id"]
        assert (await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})).status_code == 200
        assert (await hct._accept(as_user, tid)).status_code == 200
        row = await db.horse_transfer_requests.find_one({"id": tid})
        assert row["acceptance_notices"] == "sent"
        # As if accepted before FF-07-R008: no marker, no acceptance notices.
        await db.horse_transfer_requests.update_one({"id": tid}, {"$unset": {"acceptance_notices": ""}})
        await db.notifications.delete_many({"event_id": tid, "event_type": {"$regex": "^horse_transfer.accepted"}})
        again = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert again.status_code == 200, again.text
        assert not any(e.startswith("horse_transfer.accepted") for e, _u in await _told(db, tid))
    hct._run(check, monkeypatch)


def test_a_guardian_told_in_a_minors_place_reads_guardian_wording(monkeypatch):
    db = fd08t._db()
    db.users.rows.append({"id": "kid-1", "role": "rider", "barn_id": "barn-1", "email": "kid@x.test"})
    _rules(monkeypatch, {"kid-1": {"rule": mc.RULE_GUARDIAN_ONLY, "guardian_user_ids": ["dad-1"]}})
    assert fd08t._grant(db, fd08t.OWNER, user_id="kid-1").status_code == 200
    note = next(n for n in db.notifications.rows if n["event_type"] == "leasee_grant.granted")
    assert note["user_id"] == "dad-1" and note["summary"] == hlc_notices.GUARDIAN_SUMMARY
    assert note["title"] == hlc_notices.GUARDIAN_TITLE
    assert "granted you" not in note["summary"]


def test_in_a_batch_a_persons_own_notice_wins_over_a_guardian_copy(monkeypatch):
    db = fd08t._db()
    _rules(monkeypatch, {"teen-1": {"rule": mc.RULE_GUARDIAN_COPY, "guardian_user_ids": ["mom-1"]}})
    common = {"event_type": "horse_ledger_access.removal", "event_id": "g-1", "summary": "Yours."}
    out = asyncio.run(hlc_notices.route_notice_batch(db, horse={"barn_id": "barn-1"}, notices=[
        {**common, "user_id": "teen-1", "title": "Teen's"}, {**common, "user_id": "mom-1", "title": "Mom's"}]))
    by = {n["user_id"]: n for n in out}
    assert sorted(by) == ["mom-1", "teen-1"]
    assert by["mom-1"]["title"] == "Mom's" and by["mom-1"]["summary"] == "Yours."
    assert by["teen-1"]["title"] == "Teen's"
    assert all("_guardian" not in n for n in out)


def test_a_failed_send_stays_due_and_the_retry_dates_it_at_the_acceptance(monkeypatch):
    async def check(as_user, db):
        created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "nina"})
        tid = created.json()["id"]
        assert (await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})).status_code == 200
        real = hlc_notices.barn_management_ids

        async def down(*_a, **_k):
            raise RuntimeError("lookup down")
        hlc_notices.barn_management_ids = down
        try:
            accepted = await hct._accept(as_user, tid)
        finally:
            hlc_notices.barn_management_ids = real
        assert accepted.status_code == 200, accepted.text        # the acceptance stands
        row = await db.horse_transfer_requests.find_one({"id": tid})
        assert row["acceptance_notices"] == "due"
        assert not any(e == "horse_transfer.accepted_barn" for e, _u in await _told(db, tid))
        again = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert again.status_code == 200, again.text
        barn = await db.notifications.find({"event_id": tid, "event_type": "horse_transfer.accepted_barn"}).to_list(10)
        assert {n["user_id"] for n in barn} == {"mgr-a", "mgr-b"}
        assert all(n["occurred_at"] == row["accepted_at"] for n in barn)
        assert (await db.horse_transfer_requests.find_one({"id": tid}))["acceptance_notices"] == "sent"
    hct._run(check, monkeypatch)


def test_the_single_step_acceptance_sends_its_notices_too(monkeypatch):
    async def check(as_user, db):
        created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": "nina"})
        tid = created.json()["id"]
        assert (await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})).status_code == 200
        accepted = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={})
        assert accepted.status_code == 200, accepted.text
        told = await _told(db, tid)
        assert ("horse_transfer.accepted", "olive") in told
        assert {u for e, u in told if e == "horse_transfer.accepted_barn"} == {"mgr-a", "mgr-b"}
        row = await db.horse_transfer_requests.find_one({"id": tid})
        assert row["acceptance_notices"] == "sent" and "continuity" not in row
    hct._run(check, monkeypatch, staged=False)
