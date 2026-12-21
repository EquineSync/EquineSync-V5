"""FF-07-R005/R010/R011: ownership transfer as staged continuity.

Accepting changes the owner only. A cross-barn horse moves through an ordinary
facility move linked to the transfer, and the case stays held until the horse
has moved and each critical care item is confirmed handed over. Runs against
an isolated loopback replica set because acceptance is one transaction.
"""
from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import hlc_features
from core import horse_transfer_continuity as continuity
from routes import horse_moves as moves_routes
from routes import horse_transfers

FUTURE = "2999-01-01"


def _u(uid, role, barn):
    return {"id": uid, "role": role, "barn_id": barn, "email": f"{uid}@x.test", "full_name": uid.title()}


USERS = {u["id"]: u for u in (
    _u("olive", "horse_owner", "barn-a"), _u("nina", "horse_owner", "barn-b"),
    _u("sam", "horse_owner", "barn-a"), _u("mgr-a", "barn_manager", "barn-a"),
    _u("mgr-b", "barn_manager", "barn-b"), _u("tr-a", "trainer", "barn-a"),
)}


def _run(callback, monkeypatch, *, staged=True, medication=True):
    url = os.getenv("HLC_TEST_MONGO_URL") or os.getenv("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set HLC_TEST_MONGO_URL to an isolated loopback replica set")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or "," in parsed.netloc:
        raise RuntimeError("Only isolated loopback Mongo is permitted")
    monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS if staged else "")
    monkeypatch.setattr("routes.horse_transfers.audit.record", AsyncMock())
    monkeypatch.setattr("routes.horse_moves.audit.record", AsyncMock())

    async def main():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
        db = client["es_hlc_transfer_" + uuid4().hex]
        await db.users.insert_many([dict(u) for u in USERS.values()])
        await db.barns.insert_many([{"id": "barn-a", "name": "Alder Farm", "status": "active"},
                                    {"id": "barn-b", "name": "Birch Stables", "status": "active"}])
        await db.horses.insert_one({"id": "h-1", "barn_id": "barn-a", "name": "Bella", "owner_id": "olive",
                                    "primary_owner_id": "olive", "owner_user_id": "olive", "stall": "A-4"})
        await db.horse_equipment.insert_one({"id": "eq-1", "horse_id": "h-1", "barn_id": "barn-a", "status": "active"})
        if medication:
            await db.medications.insert_many([
                {"id": "med-1", "horse_id": "h-1", "barn_id": "barn-a", "name": "Bute", "dosage": "1 g", "end_date": FUTURE},
                {"id": "med-old", "horse_id": "h-1", "barn_id": "barn-a", "name": "Old", "end_date": "2020-01-01"}])
            await db.injuries.insert_one({"id": "inj-1", "horse_id": "h-1", "barn_id": "barn-a",
                                          "title": "RF heel", "status": "active"})
        holder = {"user": USERS["olive"]}

        async def current():
            return dict(holder["user"])

        app = FastAPI()
        app.include_router(horse_transfers.build_router(db=db, get_current_user=current, new_id=lambda: uuid4().hex),
                           prefix="/api")
        app.include_router(moves_routes.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                def as_user(uid):
                    holder["user"] = USERS[uid]
                    return c
                await callback(as_user, db)
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(main())


async def _proposed(as_user, *, to="nina"):
    created = await as_user("olive").post("/api/horse-transfers", json={"horse_id": "h-1", "new_owner_user_id": to})
    assert created.status_code == 200, created.text
    tid = created.json()["id"]
    if created.json()["status"] == "owner_approved":
        approved = await as_user("mgr-a").post(f"/api/horse-transfers/{tid}/barn-approve", json={})
        assert approved.status_code == 200, approved.text
    return tid


async def _accept(as_user, tid, *, request_id="accept-0001", uid="nina"):
    preview = await as_user(uid).get(f"/api/horse-transfers/{tid}/continuity-preview")
    assert preview.status_code == 200, preview.text
    return await as_user(uid).post(f"/api/horse-transfers/{tid}/accept", json={
        "request_id": request_id, "review_version": preview.json()["review_version"]})


@pytest.mark.parametrize("staged", [False, True], ids=["single-step", "staged"])
def test_the_seller_authorization_ends_only_on_acceptance_and_is_recorded(monkeypatch, staged):
    from core import safeguarding as sg

    async def check(as_user, db):
        grant = {"authorized": True, "updated_at": "2001-01-01T00:00:00Z", "max_amount": 425, "notes": "Seller only"}
        await db.horses.update_one({"id": "h-1"}, {"$set": {"emergency_vet_authorization": grant}})
        tid = await _proposed(as_user, to="sam")
        assert sg.authorization_view(await db.horses.find_one({"id": "h-1"}))["authorized"] is True
        if staged:
            accepted = await _accept(as_user, tid, uid="sam")
        else:
            accepted = await as_user("sam").post(f"/api/horse-transfers/{tid}/accept", json={})
        assert accepted.status_code == 200, accepted.text
        sold = await db.horses.find_one({"id": "h-1"})
        assert sold["owner_id"] == "sam"
        assert not sold.get("emergency_vet_authorization")
        view = sg.authorization_view(sold)
        assert view["state"] == "lapsed" and view["owner_change_confirmed"] is True
        assert view["owner_changed_at"] == sold["ownership_transfer_last_at"]
        assert sold["emergency_vet_owner_change"] == {"at": sold["ownership_transfer_last_at"], "transfer_id": tid,
                                                      "ended_record": True, "owner_change_confirmed": True}
    _run(check, monkeypatch, staged=staged, medication=False)


def test_the_seller_vet_lists_end_with_the_sale(monkeypatch):
    """#1588: the approved and excluded vets are part of the seller's instructions, so a sale ends them with the rest,
    whatever CARE_EMERGENCY_VET_LISTS_ENABLED says, and the new owner reads none of them."""
    from core import emergency_vet_lists as vet_lists
    from core import safeguarding as sg
    monkeypatch.delenv(vet_lists.ENV, raising=False)

    async def check(as_user, db):
        lists = {"approved_vets": [{"name": "Dr Ada Hart", "phone": "555-0101", "practice": None}],
                 "excluded_vets": [{"name": "Dr Bo Crane", "phone": None, "practice": None}]}
        grant = {"authorized": True, "updated_at": "2001-01-01T00:00:00Z", "max_amount": 425, **lists}
        await db.horses.update_one({"id": "h-1"}, {"$set": {"emergency_vet_authorization": grant}})
        tid = await _proposed(as_user, to="sam")
        before = sg.authorization_view(await db.horses.find_one({"id": "h-1"}))
        assert (before["approved_vets"], before["excluded_vets"]) == (lists["approved_vets"], lists["excluded_vets"])
        accepted = await as_user("sam").post(f"/api/horse-transfers/{tid}/accept", json={})
        assert accepted.status_code == 200, accepted.text
        sold = await db.horses.find_one({"id": "h-1"})
        assert sold["owner_id"] == "sam" and not sold.get("emergency_vet_authorization")
        assert not {"approved_vets", "excluded_vets"} & set(sg.authorization_view(sold))
    _run(check, monkeypatch, staged=False, medication=False)


def test_switch_off_keeps_single_step_acceptance_and_says_why(monkeypatch):
    async def check(as_user, db):
        caps = (await as_user("nina").get("/api/horse-transfers/capabilities")).json()
        assert caps["staged_continuity"]["available"] is False and caps["staged_continuity"]["reason"]
        assert caps["management_recorded_ownership"]["available"] is True  # the live note route, said plainly
        tid = await _proposed(as_user)
        assert (await as_user("nina").get(f"/api/horse-transfers/{tid}/continuity-preview")).status_code == 404
        accepted = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={})
        assert accepted.status_code == 200, accepted.text
        assert "continuity" not in accepted.json()
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["owner_id"] == "nina" and horse["barn_id"] == "barn-b"
    _run(check, monkeypatch, staged=False)


def test_cross_barn_acceptance_changes_owner_only_and_holds_the_case(monkeypatch):
    async def check(as_user, db):
        assert (await as_user("nina").get("/api/horse-transfers/capabilities")).json()["staged_continuity"]["available"]
        tid = await _proposed(as_user)
        # The recipient sees what will be handed over but not care record names.
        preview = (await as_user("nina").get(f"/api/horse-transfers/{tid}/continuity-preview")).json()
        assert preview["physical_movement_required"] is True and preview["horse_stays_at_barn_id"] == "barn-a"
        assert [i["id"] for i in preview["critical_items"]] == ["injury:inj-1", "medication:med-1"]
        assert all("label" not in i for i in preview["critical_items"])
        labelled = (await as_user("mgr-a").get(f"/api/horse-transfers/{tid}/continuity-preview")).json()
        assert {i["label"] for i in labelled["critical_items"]} == {"RF heel", "Bute 1 g"}
        assert (await as_user("sam").get(f"/api/horse-transfers/{tid}/continuity-preview")).status_code == 404

        stale = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept",
                                           json={"request_id": "accept-0001", "review_version": "0" * 64})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "transfer_review_changed"
        missing_id = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept",
                                                json={"review_version": preview["review_version"]})
        assert missing_id.status_code == 422

        accepted = await _accept(as_user, tid)
        assert accepted.status_code == 200, accepted.text
        body = accepted.json()
        assert body["status"] == "accepted" and body["archive_id"] == f"hta_{tid}"
        staged = body["continuity"]
        assert staged["state"] == "held"
        assert staged["hold_reasons"] == ["physical_movement_pending", "reconciliation_pending"]
        assert staged["stages"]["physical_movement"]["state"] == "pending"
        assert staged["stages"]["responsibility_access"]["previous_owner_ids"] == ["olive"]
        assert staged["stages"]["responsibility_access"]["successor_access"] == "membership_granted"
        assert staged["can_start_move"] and not staged["can_reconcile"]

        horse = await db.horses.find_one({"id": "h-1"}, {"_id": 0})
        assert horse["barn_id"] == "barn-a" and horse["stall"] == "A-4"
        assert [horse[f] for f in ("owner_id", "primary_owner_id", "owner_user_id")] == ["nina"] * 3
        assert horse["owner_user_ids"] == ["nina"] and horse["secondary_owner_ids"] == []
        assert (await db.horse_equipment.find_one({"id": "eq-1"}))["barn_id"] == "barn-a"
        assert await db.account_memberships.count_documents({"user_id": "nina", "barn_id": "barn-a"}) == 1

        # The same attempt again is the recorded result; a new attempt is refused.
        again = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0001"})
        assert again.status_code == 200 and again.json()["continuity"]["version"] == staged["version"]
        other = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={"request_id": "accept-0002"})
        assert other.status_code == 409
        assert await db.horse_transfer_archives.count_documents({"transfer_id": tid}) == 1

        # Still listed as pending work, for both sides.
        assert tid in [t["id"] for t in (await as_user("nina").get("/api/horse-transfers/pending")).json()["items"]]
        assert tid in [t["id"] for t in (await as_user("mgr-b").get("/api/horse-transfers/pending")).json()["items"]]
        early = await as_user("nina").post(f"/api/horse-transfers/{tid}/reconcile", json={
            "request_id": "recon-0001", "continuity_version": staged["version"],
            "acknowledged_item_ids": ["injury:inj-1", "medication:med-1"]})
        assert early.status_code == 409 and "not arrived" in early.text
    _run(check, monkeypatch)


def test_linked_move_then_reconciliation_closes_the_case(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        assert (await _accept(as_user, tid)).status_code == 200
        assert (await as_user("sam").post(f"/api/horse-transfers/{tid}/start-move", json={})).status_code == 404
        assert (await as_user("tr-a").post(f"/api/horse-transfers/{tid}/start-move", json={})).status_code == 404
        # The previous owner is still a party to the transfer but no longer moves the horse.
        assert (await as_user("olive").post(f"/api/horse-transfers/{tid}/start-move", json={})).status_code == 403
        started = await as_user("nina").post(f"/api/horse-transfers/{tid}/start-move", json={"note": "Trailer Sat"})
        assert started.status_code == 200, started.text
        physical = started.json()["continuity"]["stages"]["physical_movement"]
        assert physical["state"] == "in_progress"
        move = await db.horse_move_requests.find_one({"id": physical["move_id"]}, {"_id": 0})
        assert move["transfer_id"] == tid and move["status"] == "awaiting_destination"
        repeat = await as_user("nina").post(f"/api/horse-transfers/{tid}/start-move", json={})
        assert repeat.json()["continuity"]["stages"]["physical_movement"]["move_id"] == move["id"]

        # The receiving barn turns the horse away: the move stage is pending again.
        declined = await as_user("mgr-b").post(f"/api/horse-moves/{move['id']}/decline", json={"reason": "No stall"})
        assert declined.status_code == 200, declined.text
        after = (await as_user("nina").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert after["stages"]["physical_movement"]["state"] == "pending"
        assert after["stages"]["physical_movement"]["last_move_outcome"] == "declined"

        restarted = await as_user("nina").post(f"/api/horse-transfers/{tid}/start-move", json={})
        move_id = restarted.json()["continuity"]["stages"]["physical_movement"]["move_id"]
        arrived = await as_user("mgr-b").post(f"/api/horse-moves/{move_id}/approve")
        assert arrived.status_code == 200, arrived.text
        assert (await db.horses.find_one({"id": "h-1"}))["barn_id"] == "barn-b"
        view = (await as_user("mgr-b").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert view["stages"]["physical_movement"]["state"] == "completed"
        assert view["hold_reasons"] == ["reconciliation_pending"] and view["can_reconcile"]
        assert not (await as_user("mgr-a").get(f"/api/horse-transfers/{tid}")).json()["continuity"]["can_reconcile"]

        partial = await as_user("mgr-b").post(f"/api/horse-transfers/{tid}/reconcile", json={
            "request_id": "recon-0001", "continuity_version": view["version"], "acknowledged_item_ids": ["injury:inj-1"]})
        assert partial.status_code == 422
        stale = await as_user("mgr-b").post(f"/api/horse-transfers/{tid}/reconcile", json={
            "request_id": "recon-0001", "continuity_version": view["version"] - 1,
            "acknowledged_item_ids": ["injury:inj-1", "medication:med-1"]})
        assert stale.status_code == 409
        done = await as_user("mgr-b").post(f"/api/horse-transfers/{tid}/reconcile", json={
            "request_id": "recon-0001", "continuity_version": view["version"],
            "acknowledged_item_ids": ["medication:med-1", "injury:inj-1"], "note": "Meds in tack trunk"})
        assert done.status_code == 200, done.text
        closed = done.json()["continuity"]
        assert closed["state"] == "completed" and closed["hold_reasons"] == []
        assert closed["stages"]["reconciliation"]["by_user_id"] == "mgr-b"
        replay = await as_user("mgr-b").post(f"/api/horse-transfers/{tid}/reconcile", json={
            "request_id": "recon-0001", "continuity_version": view["version"],
            "acknowledged_item_ids": ["medication:med-1", "injury:inj-1"]})
        assert replay.status_code == 200 and replay.json()["continuity"]["version"] == closed["version"]
        assert tid not in [t["id"] for t in (await as_user("nina").get("/api/horse-transfers/pending")).json()["items"]]
    _run(check, monkeypatch)


def test_same_barn_transfer_without_critical_care_closes_at_acceptance(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user, to="sam")
        accepted = await _accept(as_user, tid, uid="sam")
        assert accepted.status_code == 200, accepted.text
        staged = accepted.json()["continuity"]
        assert staged["state"] == "completed" and staged["hold_reasons"] == []
        assert staged["stages"]["physical_movement"]["state"] == "not_applicable"
        assert staged["stages"]["reconciliation"]["state"] == "not_required"
        assert staged["stages"]["responsibility_access"]["successor_access"] == "same_barn"
    _run(check, monkeypatch, medication=False)


# Every owner field names only the new owner: anyone left in one is exempt from the fence (FD-27).
OLD_OWNER_FIELDS = {"primary_owner_id": "seller", "owner_user_id": "seller", "secondary_owner_ids": ["co-seller"],
                    "owner_user_ids": ["seller", "co-seller"]}


def _names_only(horse, uid):
    return (horse["owner_id"], horse["primary_owner_id"], horse["owner_user_id"], horse["secondary_owner_ids"],
            horse["owner_user_ids"]) == (uid, uid, uid, [], [uid])


def test_someone_the_owner_removed_who_receives_the_horse_comes_off_the_list(monkeypatch):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": ["sam", "mgr-a"]}})
        tid = await _proposed(as_user, to="sam")
        accepted = await _accept(as_user, tid, uid="sam")
        assert accepted.status_code == 200, accepted.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["owner_id"] == "sam" and horse["removed_custodian_user_ids"] == ["mgr-a"]   # only them
    _run(check, monkeypatch, medication=False)


def test_with_the_switch_off_too_a_removed_person_who_receives_the_horse_comes_off_the_list(monkeypatch):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": ["nina", "mgr-a"]}})
        tid = await _proposed(as_user)
        await db.horses.update_one({"id": "h-1"}, {"$set": OLD_OWNER_FIELDS})
        accepted = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={})
        assert accepted.status_code == 200, accepted.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert _names_only(horse, "nina") and horse["removed_custodian_user_ids"] == ["mgr-a"]
    _run(check, monkeypatch, staged=False)


@pytest.mark.parametrize("staged", [True, False], ids=["staged", "switch_off"])
def test_a_list_a_move_left_null_does_not_refuse_the_transfer(monkeypatch, staged):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": None}})
        tid = await _proposed(as_user, to="sam")
        accepted = await (_accept(as_user, tid, uid="sam") if staged
                          else as_user("sam").post(f"/api/horse-transfers/{tid}/accept", json={}))
        assert accepted.status_code == 200, accepted.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["owner_id"] == "sam" and horse["removed_custodian_user_ids"] is None
    _run(check, monkeypatch, staged=staged, medication=False)


def test_acceptance_is_one_transaction(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        # The horse write is the last write; when it fails, nothing remains.
        monkeypatch.setattr(continuity, "_horse_guard", lambda horse: {"id": horse["id"], "barn_id": "elsewhere"})
        failed = await _accept(as_user, tid)
        assert failed.status_code == 409, failed.text
        row = await db.horse_transfer_requests.find_one({"id": tid})
        assert row["status"] == "barn_approved" and "continuity" not in row
        assert await db.horse_transfer_archives.count_documents({}) == 0
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "olive"
    _run(check, monkeypatch)


def test_ownership_changed_after_proposal_is_refused(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        preview = (await as_user("nina").get(f"/api/horse-transfers/{tid}/continuity-preview")).json()
        await db.horses.update_one({"id": "h-1"}, {"$set": {"owner_id": "sam", "primary_owner_id": "sam",
                                                            "owner_user_id": "sam"}})
        refused = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={
            "request_id": "accept-0001", "review_version": preview["review_version"]})
        assert refused.status_code == 409 and "ownership changed" in refused.text
    _run(check, monkeypatch)


def test_an_ordinary_move_also_completes_the_physical_stage(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        assert (await _accept(as_user, tid)).status_code == 200
        # Moved through the ordinary facility-move screen, not from the transfer.
        started = await as_user("nina").post("/api/horse-moves/facility", json={
            "horse_id": "h-1", "destination_barn_id": "barn-b"})
        assert started.status_code == 201, started.text
        view = (await as_user("nina").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert view["stages"]["physical_movement"]["state"] == "in_progress"
        assert not view["can_start_move"]
        assert (await as_user("mgr-b").post(f"/api/horse-moves/{started.json()['id']}/approve")).status_code == 200
        view = (await as_user("mgr-b").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert view["stages"]["physical_movement"]["state"] == "completed" and view["can_reconcile"]
    _run(check, monkeypatch)


def test_two_starts_at_once_make_one_move(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        assert (await _accept(as_user, tid)).status_code == 200
        transfer = await continuity.load(db, tid)
        owner = {**USERS["nina"]}
        manager = {**USERS["mgr-a"]}
        results = await asyncio.gather(continuity.start_move(db, owner, transfer, note=None),
                                       continuity.start_move(db, manager, transfer, note=None),
                                       return_exceptions=True)
        assert not [r for r in results if isinstance(r, BaseException)], results
        assert await db.horse_move_requests.count_documents({"horse_id": "h-1"}) == 1
        view = (await as_user("nina").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert view["stages"]["physical_movement"]["state"] == "in_progress"
    _run(check, monkeypatch)


def test_access_left_pending_by_a_crash_can_be_retried(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        async def lost(db, transfer):  # the process stopped after the commit
            return "pending"
        monkeypatch.setattr(continuity, "grant_successor_access", lost)
        assert (await _accept(as_user, tid)).status_code == 200
        monkeypatch.undo()
        monkeypatch.setenv(hlc_features.ENV_VAR, hlc_features.STAGED_TRANSFERS)
        view = (await as_user("nina").get(f"/api/horse-transfers/{tid}")).json()["continuity"]
        assert view["stages"]["responsibility_access"]["successor_access"] == "pending"
        assert view["can_retry_successor_access"]
        retried = await as_user("nina").post(f"/api/horse-transfers/{tid}/successor-access")
        assert retried.status_code == 200, retried.text
        stage = retried.json()["continuity"]["stages"]["responsibility_access"]
        assert stage["successor_access"] == "membership_granted"
    _run(check, monkeypatch)


def test_switching_off_does_not_strand_a_held_transfer(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        assert (await _accept(as_user, tid)).status_code == 200
        monkeypatch.setenv(hlc_features.ENV_VAR, "")
        started = await as_user("nina").post(f"/api/horse-transfers/{tid}/start-move", json={})
        assert started.status_code == 200, started.text
    _run(check, monkeypatch)


def test_care_added_during_acceptance_is_not_left_out(monkeypatch):
    async def check(as_user, db):
        tid = await _proposed(as_user)
        original = continuity.critical_items

        reads = []

        async def raced(db_, horse, session=None):
            found = await original(db_, horse, session)
            reads.append(session)
            if len(reads) == 2:  # the preview, then acceptance's own check; a medication lands after it
                await db.medications.insert_one({"id": "med-new", "horse_id": "h-1", "barn_id": "barn-a",
                                                 "name": "Omeprazole", "end_date": FUTURE})
            return found
        monkeypatch.setattr(continuity, "critical_items", raced)
        refused = await _accept(as_user, tid)
        assert refused.status_code == 409 and "care changed" in refused.text
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "olive"
    _run(check, monkeypatch)


@pytest.mark.parametrize("listed,left", [(["sam", "someone"], ["someone"]), (None, None)], ids=["on_the_list", "list_left_null_by_a_move"])
def test_the_completed_transfer_note_takes_the_new_owner_off_the_list(monkeypatch, listed, left):
    from routes import horses as horse_routes

    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"removed_custodian_user_ids": listed, **OLD_OWNER_FIELDS}})

        async def current():
            return dict(USERS["mgr-a"])
        app = FastAPI()
        app.include_router(horse_routes.build_router(db=db, get_current_user=current, list_collection=None,
                                                     clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                                     new_id=lambda: uuid4().hex), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            done = await c.post("/api/horses/h-1/transfer", json={"to_owner_id": "sam", "reason": "Sold",
                                                                  "transfer_status": "completed"})
            assert done.status_code == 200, done.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert _names_only(horse, "sam") and horse["removed_custodian_user_ids"] == left
    _run(check, monkeypatch, staged=False)


def test_the_completed_transfer_note_stamps_the_change_of_hands(monkeypatch):
    from routes import horses as horse_routes

    async def check(as_user, db):
        async def current():
            return dict(USERS["mgr-a"])
        app = FastAPI()
        app.include_router(horse_routes.build_router(db=db, get_current_user=current, list_collection=None,
                                                     clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                                     new_id=lambda: uuid4().hex), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            done = await c.post("/api/horses/h-1/transfer", json={"to_owner_id": "sam", "reason": "Sold",
                                                                  "transfer_status": "completed"})
            assert done.status_code == 200, done.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert horse["ownership_transfer_last_id"] and horse["ownership_transfer_last_at"]
    _run(check, monkeypatch, staged=False)


def test_a_completed_note_to_an_owner_record_names_no_user(monkeypatch):
    """owner_user_id and owner_user_ids hold users only, and a record id there holds the horse's ownership out."""
    from routes import horses as horse_routes

    async def check(as_user, db):
        await db.owners.insert_one({"id": "rec-a", "barn_id": "barn-a", "name": "Alder syndicate"})
        await db.horses.update_one({"id": "h-1"}, {"$set": OLD_OWNER_FIELDS})

        async def current():
            return dict(USERS["mgr-a"])
        app = FastAPI()
        app.include_router(horse_routes.build_router(db=db, get_current_user=current, list_collection=None,
                                                     clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                                     new_id=lambda: uuid4().hex), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            done = await c.post("/api/horses/h-1/transfer", json={"to_owner_id": "rec-a", "reason": "Sold",
                                                                  "transfer_status": "completed"})
            assert done.status_code == 200, done.text
        horse = await db.horses.find_one({"id": "h-1"})
        assert (horse["owner_id"], horse["primary_owner_id"], horse["secondary_owner_ids"]) == ("rec-a", "rec-a", [])
        assert "owner_user_id" not in horse and "owner_user_ids" not in horse
    _run(check, monkeypatch, staged=False)


def test_management_cannot_complete_ownership_around_the_stages(monkeypatch):
    """The live POST /horses/{id}/transfer note may not change the owner while
    staged transfers are on, and capabilities says which way it is."""
    from routes import horses as horse_routes

    async def check(as_user, db):
        caps = (await as_user("mgr-a").get("/api/horse-transfers/capabilities")).json()
        assert caps["management_recorded_ownership"]["available"] is False
        app = FastAPI()

        async def current():
            return dict(USERS["mgr-a"])
        app.include_router(horse_routes.build_router(db=db, get_current_user=current, list_collection=None,
                                                     clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                                     new_id=lambda: uuid4().hex), prefix="/api")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            done = await c.post("/api/horses/h-1/transfer", json={"to_owner_id": "nina", "reason": "Sold",
                                                                  "transfer_status": "completed"})
            assert done.status_code == 409, done.text
            assert done.json()["detail"]["code"] == "ownership_change_needs_owner_transfer"
            noted = await c.post("/api/horses/h-1/transfer", json={"to_owner_id": "nina", "reason": "Sale agreed"})
            assert noted.status_code == 200, noted.text
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "olive"
    _run(check, monkeypatch)
    _run(lambda as_user, db: _caps_off(as_user), monkeypatch, staged=False)



def test_a_management_transfer_never_names_another_barns_owner_record(monkeypatch):
    """The legacy POST /horses/{id}/transfer (barn:manage) names the new owner
    by id, and the owner side reads records and named people by id in any
    barn. Refused: another barn's owner record, an unknown id, an ended
    account, a vet, and an outside account on a completed note (which writes
    owner_id at once, with no acceptance). Taken: this barn's record, its
    members (staff keep horses too) and the caller; an outside horse-owner
    account only on a pending note, which writes pending_owner_id alone."""
    from routes import horses as horse_routes

    async def check(as_user, db):
        await db.owners.insert_many([{"id": "rec-a", "barn_id": "barn-a", "name": "Alder syndicate"},
                                     {"id": "rec-b", "barn_id": "barn-b", "name": "Birch syndicate"}])
        await db.users.insert_many([{**_u("gone", "horse_owner", "barn-a"), "account_status": "deleted"},
                                    _u("vet-a", "veterinarian", "barn-a")])
        app = FastAPI()

        async def current():
            return dict(USERS["mgr-a"])
        app.include_router(horse_routes.build_router(db=db, get_current_user=current, list_collection=None,
                                                     clean=lambda row: {k: v for k, v in row.items() if k != "_id"},
                                                     new_id=lambda: uuid4().hex), prefix="/api")

        async def transfer(to, status="pending"):
            return await c.post("/api/horses/h-1/transfer", json={"to_owner_id": to, "reason": "Sold",
                                                                  "transfer_status": status})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            for refused_id in ("rec-b", "nobody", "gone", "vet-a", "mgr-b", " "):
                for status in ("pending", "completed"):
                    r = await transfer(refused_id, status)
                    assert r.status_code == 422, (refused_id, status, r.text)
            outside = await transfer("nina", "completed")
            assert outside.status_code == 422, outside.text
            assert await db.horse_transfers.count_documents({}) == 0
            horse = await db.horses.find_one({"id": "h-1"})
            assert horse["owner_id"] == "olive" and "pending_owner_id" not in horse
            for taken_id in ("rec-a", "nina", "tr-a", "mgr-a", "sam"):
                r = await transfer(taken_id)
                assert r.status_code == 200, (taken_id, r.text)
            spaced = await transfer(" tr-a ", "approved")
            assert spaced.status_code == 200 and spaced.json()["to_owner_id"] == "tr-a", spaced.text
            assert (await db.horses.find_one({"id": "h-1"}))["pending_owner_id"] == "tr-a"
            done = await transfer(" rec-a ", "completed")
            assert done.status_code == 200, done.text
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "rec-a"
    _run(check, monkeypatch, staged=False)

async def _caps_off(as_user):
    caps = (await as_user("mgr-a").get("/api/horse-transfers/capabilities")).json()
    assert caps["management_recorded_ownership"]["available"] is True
    assert "replaces the recorded owner only" in caps["management_recorded_ownership"]["reason"]


def test_an_open_injury_corrected_after_the_review_needs_a_fresh_review(monkeypatch):
    """FF-06-R008-A lets the barn correct an open injury's title. The new owner reviewed the old one, so accepting
    against that review is refused: the critical items' words are part of what was reviewed, not only their ids."""
    async def body(as_user, db):
        tid = await _proposed(as_user)
        preview = await as_user("nina").get(f"/api/horse-transfers/{tid}/continuity-preview")
        assert preview.status_code == 200, preview.text
        await db.injuries.update_one({"id": "inj-1"}, {"$set": {"title": "LF heel"}})   # as a correction writes it
        stale = await as_user("nina").post(f"/api/horse-transfers/{tid}/accept", json={
            "request_id": "accept-0001", "review_version": preview.json()["review_version"]})
        assert stale.status_code == 409 and "Review it again" in stale.text, stale.text
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "olive"
    _run(body, monkeypatch)


def test_an_injurys_words_changing_while_the_acceptance_commits_refuses_it(monkeypatch):
    async def body(as_user, db):
        tid = await _proposed(as_user)
        real = continuity.critical_items

        async def relabelled_inside(db_, horse, session=None):
            items = await real(db_, horse, session)
            return [{**i, "label": "LF heel"} if session is not None and i["kind"] == "injury" else i for i in items]
        monkeypatch.setattr(continuity, "critical_items", relabelled_inside)
        refused = await _accept(as_user, tid)
        assert refused.status_code == 409 and "care changed" in refused.text, refused.text
        assert (await db.horses.find_one({"id": "h-1"}))["owner_id"] == "olive"
    _run(body, monkeypatch)
