"""Founder, 8 Nov 2026 22:29Z (item 2, #1187): an owner may undo a removal they made on a horse. Behind
HLC_FEATURES=removal_undo, which starts off.

Undoing lifts only the FD-27 fence on that person, so they see again what their own role gives them. The transfer of care
stands: the successor keeps the role, and access the removal ended stays ended. Any one owner decides (C98), and a guardian
who was part of the transfer leaves it to someone else, as with approving.
"""
from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_horse_ledger_grants as fd27  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402

_quiet_audit = fd27._quiet_audit


@pytest.fixture
def switch_on(monkeypatch):
    monkeypatch.setenv("HLC_FEATURES", "removal_undo")


def _removed(db, *, end_grant=False, successor="trainer-2"):
    """The owner removes the trainer and approves the transfer of care to trainer-2, through the real routes."""
    issued = fd27._grant(db, fd27.TRAINER, user_id="vet-1").json()["grant"]["id"] if end_grant else None
    r = fd27._removal(db, fd27.OWNER, target_user_id="trainer-1", reason="Moving to a dressage program")
    assert r.status_code == 200, r.text
    rid = r.json()["removal"]["id"]
    done = fd27._client(db, fd27.OWNER).post(f"/api/horses/h-bella/custodian-removals/{rid}/approve",
                                             json={"successor_user_id": successor,
                                                   "end_issued_grant_ids": [issued] if issued else []})
    assert done.status_code == 200, done.text
    assert "trainer-1" in fd27._horse(db)["removed_custodian_user_ids"]
    return rid, issued


def _undo(db, rid, by=fd27.OWNER):
    return fd27._client(db, by).post(f"/api/horses/h-bella/custodian-removals/{rid}/undo")


def _row(db, rid):
    return next(r for r in db.custodian_removal_requests.rows if r["id"] == rid)


def test_with_the_switch_off_there_is_no_undo(_quiet_audit, monkeypatch):
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    db = fd27._db()
    rid, _ = _removed(db)
    assert _undo(db, rid).status_code == 404
    assert "trainer-1" in fd27._horse(db)["removed_custodian_user_ids"] and _row(db, rid)["status"] == "approved"
    view = fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()
    assert view["removal_undo"] is False


def test_the_owner_undoes_a_removal_and_only_the_fence_lifts(_quiet_audit, switch_on):
    db = fd27._db()
    assert fd27._client(db, fd27.OWNER).get("/api/horses/h-bella/ledger-access").json()["removal_undo"] is True
    rid, issued = _removed(db, end_grant=True)
    assert fd27._client(db, fd27.TRAINER).get("/api/horses/h-bella/ledger-access").status_code == 403
    r = _undo(db, rid)
    assert r.status_code == 200, r.text
    row = r.json()["removal"]
    assert row["status"] == "undone" and row["undone_by_user_id"] == fd27.OWNER["id"] and row["undone_at"]
    assert row["history"][-1]["event"] == "undone"
    horse = fd27._horse(db)
    assert "trainer-1" not in (horse.get("removed_custodian_user_ids") or [])
    assert not hlg.is_removed_custodian(fd27.TRAINER, horse)
    # The transfer of care stands, and what it ended stays ended.
    assert horse["trainer_id"] == "trainer-2"
    assert next(g for g in db.horse_access_grants.rows if g["id"] == issued)["status"] == "revoked"
    told = {n["user_id"]: n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"}
    assert "trainer-1" in told and "stays ended" in told["trainer-1"]["summary"]
    assert fd27.OWNER["id"] not in told
    audit = next(a for a in _quiet_audit if a["action"] == "custodian_removal.undone")
    assert audit["metadata"]["target_user_id"] == "trainer-1" and audit["metadata"]["still_removed_by"] is None


def test_any_co_owner_may_undo_and_the_others_are_told(_quiet_audit, switch_on):
    db = fd27._db()
    fd27._horse(db)["secondary_owner_ids"] = [fd27.BUYER["id"]]
    db.account_memberships.rows.append({"id": "am-buyer", "user_id": fd27.BUYER["id"], "account_type": "individual_owner",
                                        "barn_id": None, "membership_status": "active"})
    rid, _ = _removed(db)
    assert _undo(db, rid, by=fd27.BUYER).status_code == 200
    told = {n["user_id"]: n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"}
    assert fd27.BUYER["full_name"] in told[fd27.OWNER["id"]]["summary"]
    assert fd27.BUYER["id"] not in told


@pytest.mark.parametrize("who", ["TRAINER", "MANAGER", "GROOM"])
def test_only_an_owner_may_undo(_quiet_audit, switch_on, who):
    db = fd27._db()
    rid, _ = _removed(db)
    assert _undo(db, rid, by=getattr(fd27, who)).status_code == 403
    assert "trainer-1" in fd27._horse(db)["removed_custodian_user_ids"] and _row(db, rid)["status"] == "approved"


def test_only_an_approved_removal_can_be_undone(_quiet_audit, switch_on):
    db = fd27._db()
    pending = fd27._removal(db, fd27.OWNER, target_user_id="trainer-1", reason="Moving to a dressage program").json()["removal"]
    refused = _undo(db, pending["id"])
    assert refused.status_code == 409 and refused.json()["detail"] == hlg.UNDO_NOT_APPROVED
    assert _row(db, pending["id"])["status"] == "pending_owner_approval"


def test_undoing_twice_changes_nothing_more(_quiet_audit, switch_on):
    db = fd27._db()
    rid, _ = _removed(db)
    assert _undo(db, rid).status_code == 200
    again = _undo(db, rid)
    assert again.status_code == 409 and _row(db, rid)["status"] == "undone"


def test_an_undo_cut_short_after_its_claim_is_finished_by_undoing_again(_quiet_audit, switch_on):
    db = fd27._db()
    rid, _ = _removed(db)
    row = _row(db, rid)
    row["status"] = "undone"   # the request was marked, and the person never came off the list
    assert "trainer-1" in fd27._horse(db)["removed_custodian_user_ids"]
    assert _undo(db, rid).status_code == 200
    assert "trainer-1" not in (fd27._horse(db).get("removed_custodian_user_ids") or [])
    # The first pass stopped before anyone was told, so finishing tells them now.
    assert [n["user_id"] for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"] == ["trainer-1"]


def test_finishing_an_undo_already_told_tells_nobody_twice(_quiet_audit, switch_on):
    db = fd27._db()
    rid, _ = _removed(db)
    _row(db, rid)["status"] = "undone"
    db.notifications.rows.append({"id": "n-first", "user_id": "trainer-1", "event_id": rid,
                                  "event_type": "custodian_removal.undone"})
    assert _undo(db, rid).status_code == 200
    assert "trainer-1" not in (fd27._horse(db).get("removed_custodian_user_ids") or [])
    assert [n["id"] for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"] == ["n-first"]


def test_another_approved_removal_of_the_same_person_keeps_them_off(_quiet_audit, switch_on):
    db = fd27._db()
    rid, _ = _removed(db)
    db.custodian_removal_requests.rows.append({**_row(db, rid), "id": "hcr_other", "history": []})
    r = _undo(db, rid)
    assert r.status_code == 200
    assert "trainer-1" in fd27._horse(db)["removed_custodian_user_ids"]
    audit = next(a for a in _quiet_audit if a["action"] == "custodian_removal.undone")
    assert audit["metadata"]["still_removed_by"] == "hcr_other"
    # They still can't see, so they aren't told they can.
    assert not [n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"
                and n["user_id"] == "trainer-1"]
    # Nothing is left to finish while the other removal stands, so a second undo is refused and tells nobody again.
    told = len([n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"])
    assert _undo(db, rid).status_code == 409
    assert len([n for n in db.notifications.rows if n.get("event_type") == "custodian_removal.undone"]) == told


def test_care_passed_to_a_manager_doesnt_make_them_the_trainer_again(_quiet_audit, switch_on):
    """Approval moves the trainer field only to a trainer successor, so with care passed to a manager the field still
    names the removed trainer. Undoing clears it with the fence: they aren't the assigned trainer again."""
    db = fd27._db()
    rid, _ = _removed(db, successor=fd27.MANAGER["id"])
    assert fd27._horse(db).get("trainer_id") == "trainer-1"
    assert _undo(db, rid).status_code == 200, "undo"
    horse = fd27._horse(db)
    assert "trainer-1" not in (horse.get("removed_custodian_user_ids") or [])
    assert horse.get("trainer_id") is None and hlg.custodian_role_of(fd27.TRAINER, horse) is None


def test_a_trainer_the_barn_assigned_again_stays_assigned(_quiet_audit, switch_on):
    """Care passed to trainer-2, then the barn moved the trainer back to trainer-1. The undo lifts the fence and leaves
    that choice alone: only approval's left-behind field (care passed to a non-trainer) is cleared."""
    db = fd27._db()
    rid, _ = _removed(db)
    fd27._horse(db)["trainer_id"] = "trainer-1"
    assert _undo(db, rid).status_code == 200
    assert fd27._horse(db)["trainer_id"] == "trainer-1"


@pytest.mark.requires_mongo
def test_a_list_that_changes_under_the_write_is_read_again(_require_mongo):
    """The write is guarded on the list as read. When it has changed since, the horse is read again and the person still
    comes off, with everyone else on the list left as it now is."""
    from test_access_editor_recovery import run_db

    async def check(db):
        await db.horses.insert_one({"id": "h1", "barn_id": "barn", hlg.REMOVED_FIELD: ["trainer", "groom"], "trainer_id": "trainer"})
        stale = {"id": "h1", "barn_id": "barn", hlg.REMOVED_FIELD: ["trainer"], "trainer_id": "trainer"}
        await hlg._lift_the_fence(db, stale, "trainer", clear_trainer=True)
        horse = await db.horses.find_one({"id": "h1"})
        assert horse[hlg.REMOVED_FIELD] == ["groom"] and horse["trainer_id"] is None
    run_db(check)


# --- the editor command the owner's page sends, on a real database ----------------------------------------------------

@pytest.mark.requires_mongo
def test_the_owners_page_undoes_through_the_editor_command(_require_mongo, monkeypatch):
    from test_access_editor_recovery import SOURCE_VERSION, access_app, access_seed, run_db
    monkeypatch.setenv("HLC_FEATURES", "removal_undo")

    async def check(db):
        await access_seed(db)
        await db.horses.update_one({"id": "horse"}, {"$set": {"trainer_id": "manager", hlg.REMOVED_FIELD: ["trainer"]}})
        await db.account_memberships.insert_one({"user_id": "owner", "account_type": "individual_owner", "membership_status": "active"})
        await db[hlg.REMOVAL_COLLECTION].insert_one({
            "id": "removal", "horse_id": "horse", "barn_id": "barn", "status": "approved", "target_user_id": "trainer",
            "target_role": "trainer", "owner_user_id": "owner", "initiated_by_user_id": "owner", "successor_user_id": "manager",
            "history": []})
        user = {"id": "owner", "barn_id": "barn", "role": "horse_owner"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, user)), base_url="http://test") as client:
            source = await client.get("/editor-sources/care_editor_access_ledger", params={"subject_id": "horse"})
            assert source.status_code == 200, source.text
            body = {"request_id": "undo-a-removal", "context": {"subject_id": "horse", "record_id": None, "source_version": SOURCE_VERSION},
                    "base_version": source.json()["source_version"], "data": {"removal_id": "removal"}}
            path = "/editor-commands/care_editor_access_ledger/undo_removal"
            response = await client.post(path, json=body)
            assert response.status_code == 200, response.text
            assert response.json()["state"] == "completed", response.text
            assert (await client.post(path, json=body)).json() == response.json()
        horse = await db.horses.find_one({"id": "horse"})
        assert "trainer" not in (horse.get(hlg.REMOVED_FIELD) or []) and horse["trainer_id"] == "manager"
        assert (await db[hlg.REMOVAL_COLLECTION].find_one({"id": "removal"}))["status"] == "undone"
    run_db(check)


@pytest.mark.requires_mongo
def test_the_editor_command_refuses_before_its_receipt_with_the_switch_off(_require_mongo, monkeypatch):
    from test_access_editor_recovery import SOURCE_VERSION, access_app, access_seed, run_db
    monkeypatch.delenv("HLC_FEATURES", raising=False)

    async def check(db):
        await access_seed(db)
        await db.horses.update_one({"id": "horse"}, {"$set": {hlg.REMOVED_FIELD: ["trainer"]}})
        await db[hlg.REMOVAL_COLLECTION].insert_one({"id": "removal", "horse_id": "horse", "barn_id": "barn", "status": "approved",
                                                     "target_user_id": "trainer", "target_role": "trainer", "history": []})
        user = {"id": "owner", "barn_id": "barn", "role": "horse_owner"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=access_app(db, user)), base_url="http://test") as client:
            source = await client.get("/editor-sources/care_editor_access_ledger", params={"subject_id": "horse"})
            body = {"request_id": "undo-switched-off", "context": {"subject_id": "horse", "record_id": None, "source_version": SOURCE_VERSION},
                    "base_version": source.json()["source_version"], "data": {"removal_id": "removal"}}
            response = await client.post("/editor-commands/care_editor_access_ledger/undo_removal", json=body)
            assert response.status_code in (403, 404), response.text
        assert await db.registered_editor_command_receipts.count_documents({}) == 0
        assert "trainer" in (await db.horses.find_one({"id": "horse"}))[hlg.REMOVED_FIELD]
    run_db(check)


def test_a_row_approved_before_the_role_was_stored_reads_the_successors_account(_quiet_audit, switch_on):
    """No successor_role on an older row: the successor's own account says whether care passed to a trainer, so a trainer
    the barn assigned again isn't cleared."""
    db = fd27._db()
    rid, _ = _removed(db)
    _row(db, rid).pop("successor_role", None)
    fd27._horse(db)["trainer_id"] = "trainer-1"
    assert _undo(db, rid).status_code == 200
    assert fd27._horse(db)["trainer_id"] == "trainer-1"



def test_an_older_row_reads_the_role_its_approval_recorded_before_the_account(_quiet_audit, switch_on):
    """The approval's history says care passed to a manager; the account says trainer today. The history decides."""
    db = fd27._db()
    rid, _ = _removed(db, successor=fd27.MANAGER["id"])
    row = _row(db, rid)
    row.pop("successor_role", None)
    assert any(h.get("successor_role") == "barn_manager" for h in row["history"])
    next(u for u in db.users.rows if u["id"] == fd27.MANAGER["id"])["role"] = "trainer"
    assert _undo(db, rid).status_code == 200
    assert fd27._horse(db).get("trainer_id") is None


def test_an_undos_notices_can_be_repaired_from_the_editor(client):
    """The owner's page repairs a notice batch an editor command cut short, as for approve and cancel."""
    paths = {getattr(r, "path", "") for r in client.app.routes}
    for action in ("approve_removal", "undo_removal"):
        assert f"/api/editor-commands/care_editor_access_ledger/{action}/{{request_id}}/local-notices" in paths, action
