"""Founder 14d (9 Nov 2026): the owner sees who recorded each clinical entry, with their role and organisation at the
time, including entries recorded at a barn the horse has left. New-barn staff, a manager's owner preview, providers and
ledger shares keep today's hiding. Behind ``historical_attribution`` (off): with it off the owner's page is as before.

Real app and Mongo. The move is the shared copy step (core/horse_moves.carry_health_history) a facility move and a sale
both run.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import authorship
from core import horse_ledger_grants as hlg
from core import horse_moves
from core.auth import create_token
from test_c103_minor_owner_writes import BARN, _headers, _seed

NEW_BARN = "barn_c103_b"
OLD_ROWS = {
    "medications": {"id": "med_old", "name": "Bute", "dosage": "1 g", "frequency": "daily"},
    "vet_records": {"id": "vet_old", "type": "exam", "title": "Lameness exam", "date": "2026-10-01"},
    "injuries": {"id": "inj_old", "title": "Heel cut", "status": "active"},
}
AUTHOR = {"created_by_user_id": "manager", "created_by_name": "Mia Manager", "created_by_role": "barn_manager",
          "created_by_org": "C103"}


def _at(uid, role, barn):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def _motor(db, work):
    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(run())


def _move(db):
    """The old barn recorded three entries; the horse and its owner go to the new barn, which gets the cleaned copies."""
    for name, row in OLD_ROWS.items():
        db[name].insert_one({**row, "horse_id": "h_adult", "barn_id": BARN, "created_at": "2026-10-01T10:00:00+00:00",
                             **AUTHOR})
    carried = _motor(db, lambda m: horse_moves.carry_health_history(m, "h_adult", BARN, NEW_BARN,
                                                                    now="2026-11-01T00:00:00+00:00", stamp={}))
    assert carried == {"medications": 1, "vet_records": 1, "farrier_history": 0, "injuries": 1, "wellness": 0}
    db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": NEW_BARN}})
    db.users.update_one({"id": "adult"}, {"$set": {"barn_id": NEW_BARN}})
    db.users.insert_one({"id": "new_manager", "email": "new-manager@example.com", "full_name": "Nell New",
                         "role": "barn_manager", "barn_id": NEW_BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active"})


def _owner_health(client):
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_at("adult", "horse_owner", NEW_BARN))
    assert page.status_code == 200, page.text
    health = page.json()["visible_sections"]["health"]
    return page, [*health["medications"], *health["vet_records_recent"], *health["injuries_active"]]


@pytest.mark.parametrize("url,collection,body", [
    ("/api/medications", "medications", {"name": "Bute", "dosage": "1 g", "frequency": "daily"}),
    ("/api/vet-records", "vet_records", {"type": "vaccination", "title": "Spring vaccines", "date": "2026-11-01"}),
    ("/api/injuries", "injuries", {"title": "Heel cut"}),
])
def test_a_new_clinical_row_records_the_authors_role_and_barn_then(client, isolated_app_database, url, collection, body):
    db = isolated_app_database
    _seed(db, client)
    db.users.update_one({"id": "manager"}, {"$set": {"full_name": "Mia Manager"}})
    made = client.post(url, headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **body})
    assert made.status_code == 200, made.text
    row = db[collection].find_one({"id": made.json()["id"]}, {"_id": 0})
    assert {k: row.get(k) for k in authorship.AUTHOR_FIELDS} == AUTHOR


def test_a_move_copies_no_author_and_keeps_it_for_the_owner(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    _move(db)
    for name in OLD_ROWS:
        copy = db[name].find_one({"horse_id": "h_adult", "barn_id": NEW_BARN}, {"_id": 0})
        assert copy["carried_origin_id"] == OLD_ROWS[name]["id"]
        assert not set(authorship.AUTHOR_FIELDS) & set(copy), copy
    kept = {k["collection"]: k for k in db[authorship.AUTHORS].find({"horse_id": "h_adult"}, {"_id": 0})}
    assert set(kept) == set(OLD_ROWS)
    assert all({f: k[f] for f in authorship.AUTHOR_FIELDS} == AUTHOR for k in kept.values())


def test_with_the_switch_off_the_owner_page_shows_no_attribution(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _move(db)
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    page, rows = _owner_health(client)
    assert len(rows) == 3 and not any("attribution" in r for r in rows)
    assert "Mia Manager" not in page.text


def test_with_the_switch_on_the_owner_reads_who_recorded_it_at_the_barn_it_left(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _move(db)
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    _page, rows = _owner_health(client)
    assert len(rows) == 3
    for row in rows:
        assert row["attribution"] == {"name": "Mia Manager", "role": "barn_manager", "org": "C103",
                                      "recorded_at": "2026-10-01T10:00:00+00:00"}, row


def test_a_row_the_current_barn_recorded_reads_its_own_author(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    db.users.update_one({"id": "manager"}, {"$set": {"full_name": "Mia Manager"}})
    assert client.post("/api/vet-records", headers=_headers("manager", "barn_manager"),
                       json={"horse_id": "h_adult", "title": "Teeth", "type": "dental", "date": "2026-11-02"}).status_code == 200
    db.vet_records.insert_one({"id": "vet_unsigned", "horse_id": "h_adult", "barn_id": BARN, "title": "Older",
                               "date": "2026-01-01"})
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    assert page.status_code == 200, page.text
    rows = {r["title"]: r for r in page.json()["visible_sections"]["health"]["vet_records_recent"]}
    assert rows["Teeth"]["attribution"]["name"] == "Mia Manager" and rows["Teeth"]["attribution"]["org"] == "C103"
    assert rows["Older"]["attribution"] is None   # nothing recorded: no guess from today's staff


def test_new_barn_staff_never_read_the_old_barns_authors(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _move(db)
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    staff = _at("new_manager", "barn_manager", NEW_BARN)
    ledger = client.get("/api/horse-ledger/h_adult", headers=staff)
    assert ledger.status_code == 200, ledger.text
    preview = client.get("/api/horse-ledger/h_adult/owner-summary", headers=staff)   # a manager's owner preview
    assert preview.status_code == 200, preview.text
    lists = [client.get(f"/api/{path}?horse_id=h_adult", headers=staff) for path in ("medications", "vet-records", "injuries")]
    for response in (ledger, preview, *lists):
        assert response.status_code == 200, response.text
        assert "Mia Manager" not in response.text and "attribution" not in response.text
        assert "created_by_org" not in response.text and "created_by_role" not in response.text


def test_a_share_never_carries_the_role_or_organisation(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    assert client.post("/api/injuries", headers=_headers("manager", "barn_manager"),
                       json={"horse_id": "h_adult", "title": "Heel cut"}).status_code == 200
    horse = db.horses.find_one({"id": "h_adult"}, {"_id": 0})
    shared = _motor(db, lambda m: hlg.compose_granted_view(m, horse, {"id": "g1", "category": "provider", "redactions": []}))
    rows = shared["health"]["injuries"]
    assert len(rows) == 1 and not set(authorship.AUTHOR_FIELDS) & set(rows[0])


def test_a_horse_that_comes_back_keeps_the_first_author(client, isolated_app_database):
    db = isolated_app_database
    row = {"created_at": "2026-10-01T10:00:00+00:00", **AUTHOR}

    async def twice(m):
        await authorship.keep_for_the_owner(m, "injuries", "h_adult", "inj_old", row, now="2026-11-01")
        await authorship.keep_for_the_owner(m, "injuries", "h_adult", "inj_old", {**row, "created_by_name": "Later"},
                                            now="2026-12-01")
        await authorship.keep_for_the_owner(m, "injuries", "h_adult", "inj_none", {"created_at": "x"}, now="2026-12-01")
    _motor(db, twice)
    kept = list(db[authorship.AUTHORS].find({}, {"_id": 0}))
    assert len(kept) == 1 and kept[0]["created_by_name"] == "Mia Manager" and kept[0]["kept_at"] == "2026-11-01"


def test_every_clinical_writer_takes_the_snapshot():
    """The three care routes, the medication import and a completed vet task write the same four fields."""
    backend = Path(__file__).resolve().parents[1]
    care = (backend / "routes" / "care.py").read_text()
    assert care.count('doc.update(await author_snapshot(db, user, barn_id=doc["barn_id"]))') == 2
    # The medication order moved to its one path, which an accepted provider recommendation shares (20b).
    assert 'doc.update(await author_snapshot(db, actor, barn_id=doc["barn_id"]))' in (
        backend / "core" / "medication_orders.py").read_text()
    assert "authored_by(" not in care
    assert 'ctx.lookups["author"] = await author_snapshot(db, user, barn_id=ctx.barn_id)' in (
        backend / "core" / "onboarding_import_kinds.py").read_text()
    assert "rec.update(await author_snapshot(self.db, user, barn_id=barn_id))" in (backend / "task_engine.py").read_text()


def _signed_row(db, coll="vet_records", horse="h_adult", rid="vet_here"):
    db[coll].insert_one({"id": rid, "horse_id": horse, "barn_id": BARN, "title": "Exam", "date": "2026-11-01",
                         "created_at": "2026-11-01T10:00:00+00:00", **AUTHOR})


def test_with_the_switch_off_the_owner_summary_has_no_new_fields(client, isolated_app_database, monkeypatch):
    """Off, the owner's page reads as before 14d: the role and organisation stored since never reach it."""
    db = isolated_app_database
    _seed(db, client)
    _signed_row(db)
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    assert page.status_code == 200, page.text
    (row,) = page.json()["visible_sections"]["health"]["vet_records_recent"]
    assert "created_by_role" not in row and "created_by_org" not in row and "attribution" not in row
    assert row["created_by_name"] == "Mia Manager"   # as before 14d


def test_a_lessee_reads_no_attribution(client, isolated_app_database, monkeypatch):
    """Founder 14d names the owner. An active lessee reads the owner's page (FD-08) but not who recorded entries."""
    db = isolated_app_database
    _seed(db, client)
    _signed_row(db)
    db.horse_access_grants.insert_one({"id": "g_lease", "horse_id": "h_adult", "barn_id": BARN, "grant_type": "lessee",
                                       "status": "active", "grantee_user_id": "buyer"})
    db.horses.update_one({"id": "h_adult"}, {"$set": {"lessee_user_ids": ["buyer"]}})
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("buyer"))   # an adult horse_owner leasing it
    assert page.status_code == 200, page.text
    (row,) = page.json()["visible_sections"]["health"]["vet_records_recent"]
    assert "attribution" not in row and "created_by_role" not in row
    owner = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    assert owner.json()["visible_sections"]["health"]["vet_records_recent"][0]["attribution"]["org"] == "C103"


def test_a_guardian_acting_for_a_minor_owner_reads_it(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _signed_row(db, horse="h_minor", rid="vet_minor")
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    page = client.get("/api/horse-ledger/h_minor/owner-summary", headers=_headers("guardian", "parent"))
    assert page.status_code == 200, page.text
    (row,) = page.json()["visible_sections"]["health"]["vet_records_recent"]
    assert row["attribution"]["name"] == "Mia Manager"


def test_a_duplicate_merge_takes_the_kept_authors_to_the_kept_horse(client, isolated_app_database, monkeypatch):
    """The kept author belongs to the horse, not a barn: a merge moves it with the carried copies, so the owner of
    the kept horse still reads who recorded them (core/horse_merge_registry MOVE_SCOPES no_barn)."""
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("HLC_FEATURES", f"merge_moves_records,{authorship.FEATURE}")
    db.users.update_one({"id": "manager"}, {"$set": {"role": "admin"}})
    db.horses.insert_one({"id": "h_dup", "barn_id": BARN, "name": "adult's", "status": "active", "owner_id": "adult"})
    db.vet_records.insert_one({"id": "vet_copy", "horse_id": "h_dup", "barn_id": BARN, "title": "Carried", "date": "2026-10-01",
                               "created_at": "2026-10-01T10:00:00+00:00", "carried_origin_id": "vet_far"})
    _motor(db, lambda m: authorship.keep_for_the_owner(m, "vet_records", "h_dup", "vet_far",
                                                       {"created_at": "2026-10-01T10:00:00+00:00", **AUTHOR}, now="2026-11-01"))
    admin = _headers("manager", "admin")
    version = client.get("/api/horses/h_adult/merge-preview?source_horse_id=h_dup", headers=admin).json()["version"]
    started = client.post("/api/horses/h_adult/merge", headers=admin,
                          json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version})
    assert started.status_code == 200, started.text
    run = started.json()["run"]
    for _ in range(20):
        if run["state"] != "running":
            break
        run = client.post(f"/api/horses/h_adult/merge-runs/{run['id']}/continue", headers=admin).json()
    assert run["state"] == "completed", run
    assert db[authorship.AUTHORS].find_one({"origin_id": "vet_far"})["horse_id"] == "h_adult"
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    rows = {r["title"]: r for r in page.json()["visible_sections"]["health"]["vet_records_recent"]}
    assert rows["Carried"]["attribution"]["name"] == "Mia Manager"


SNAPSHOT = ("created_by_role", "created_by_org")


def _signed_everywhere(db, horse):
    for name, row in OLD_ROWS.items():
        db[name].insert_one({**row, "id": f"{row['id']}_{horse}", "horse_id": horse, "barn_id": BARN,
                             "created_at": "2026-11-01T10:00:00+00:00", **AUTHOR})


@pytest.mark.parametrize("switch", ["", authorship.FEATURE])
@pytest.mark.parametrize("who", ["lessee", "rider"])
def test_a_lessee_or_rider_never_reads_the_role_or_organisation_on_the_lists(client, isolated_app_database, monkeypatch,
                                                                             switch, who):
    """GET /medications, /vet-records and /injuries return rows whole to a horse's own reader (care_read_filter):
    the role and organisation then leave every row, switch on or off. They're for the owner side's attribution."""
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("HLC_FEATURES", switch)
    if who == "lessee":
        horse, headers = "h_adult", _headers("buyer")
        db.horse_access_grants.insert_one({"id": "g_lease", "horse_id": "h_adult", "barn_id": BARN, "grant_type": "lessee",
                                           "status": "active", "grantee_user_id": "buyer"})
        db.horses.update_one({"id": "h_adult"}, {"$set": {"lessee_user_ids": ["buyer"]}})
    else:
        horse, headers = "h_rider", _headers("minor_rider", "rider")
    _signed_everywhere(db, horse)
    for path in ("medications", "vet-records", "injuries"):
        listed = client.get(f"/api/{path}?horse_id={horse}", headers=headers)
        assert listed.status_code == 200, listed.text
        rows = [r for r in listed.json() if r.get("horse_id") == horse]
        assert rows, (who, path, listed.text)   # the reader does read the rows: the test is about their fields
        assert not any(set(SNAPSHOT) & set(r) for r in rows), (who, path, rows)


def test_a_create_response_never_returns_the_role_or_organisation(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, client)
    for url, body in (("/api/medications", {"name": "Bute", "dosage": "1 g", "frequency": "daily"}),
                      ("/api/vet-records", {"type": "exam", "title": "Exam", "date": "2026-11-01"}),
                      ("/api/injuries", {"title": "Cut"})):
        made = client.post(url, headers=_headers("manager", "barn_manager"), json={"horse_id": "h_adult", **body})
        assert made.status_code == 200, made.text
        assert not set(SNAPSHOT) & set(made.json()), made.json()
        assert set(SNAPSHOT) <= set(db[url.split("/")[-1].replace("-", "_")].find_one({"id": made.json()["id"]}))


def test_with_the_switch_off_the_staff_ledger_has_no_new_fields(client, isolated_app_database, monkeypatch):
    """GET /horse-ledger/{id} keeps the current barn's author id and name on its own rows, as before 14d, and nothing new."""
    db = isolated_app_database
    _seed(db, client)
    _signed_everywhere(db, "h_adult")
    monkeypatch.delenv("HLC_FEATURES", raising=False)
    for headers in (_headers("adult"), _headers("manager", "barn_manager")):
        page = client.get("/api/horse-ledger/h_adult", headers=headers)
        assert page.status_code == 200, page.text
        assert "created_by_org" not in page.text and "created_by_role" not in page.text and "attribution" not in page.text


def test_the_owners_attribution_takes_the_raw_author_fields_off_the_row(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    _signed_row(db)
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_headers("adult"))
    (row,) = page.json()["visible_sections"]["health"]["vet_records_recent"]
    assert row["attribution"]["role"] == "barn_manager"
    assert not set(authorship.AUTHOR_FIELDS) & set(row), row


def test_the_recording_barns_own_manager_never_reads_the_role_or_organisation(client, isolated_app_database, monkeypatch):
    """Switch on, the barn that recorded the rows keeps the id and name as before, and nothing new."""
    db = isolated_app_database
    _seed(db, client)
    _signed_everywhere(db, "h_adult")
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    staff = _headers("manager", "barn_manager")
    responses = [client.get("/api/horse-ledger/h_adult", headers=staff),
                 client.get("/api/horse-ledger/h_adult/owner-summary", headers=staff),
                 *[client.get(f"/api/{p}?horse_id=h_adult", headers=staff) for p in ("medications", "vet-records", "injuries")]]
    for response in responses:
        assert response.status_code == 200, response.text
        assert "Mia Manager" in response.text   # their own barn's rows keep the name, as before 14d
        assert "created_by_org" not in response.text and "created_by_role" not in response.text
        assert "attribution" not in response.text


def test_a_second_move_keeps_the_first_barns_author(client, isolated_app_database, monkeypatch):
    """A to B to C: the copy at B has no author, so the copy at C reads the one kept at the first move."""
    db = isolated_app_database
    _seed(db, client)
    _move(db)   # A (BARN) to B (NEW_BARN), the owner and horse now at B
    db.barns.insert_one({"id": "barn_c103_c", "name": "Third", "status": "active", "timezone": "America/Denver"})
    _motor(db, lambda m: horse_moves.carry_health_history(m, "h_adult", NEW_BARN, "barn_c103_c",
                                                          now="2026-12-01T00:00:00+00:00", stamp={}))
    db.horses.update_one({"id": "h_adult"}, {"$set": {"barn_id": "barn_c103_c"}})
    db.users.update_one({"id": "adult"}, {"$set": {"barn_id": "barn_c103_c"}})
    assert db[authorship.AUTHORS].count_documents({"horse_id": "h_adult"}) == 3
    monkeypatch.setenv("HLC_FEATURES", authorship.FEATURE)
    page = client.get("/api/horse-ledger/h_adult/owner-summary", headers=_at("adult", "horse_owner", "barn_c103_c"))
    assert page.status_code == 200, page.text
    health = page.json()["visible_sections"]["health"]
    rows = [*health["medications"], *health["vet_records_recent"], *health["injuries_active"]]
    assert len(rows) == 3 and all(r["attribution"]["org"] == "C103" for r in rows), rows
