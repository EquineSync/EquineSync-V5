"""Lead, 9 Nov 2026 (after #1277): who recorded a medication, vet record or injury (FF-06-R008) is read by the barn's
own staff and the horse's owner side, and nobody else. GET /medications, /vet-records and /injuries list a non-staff
reader's own horses (core/horse_scope.care_read_filter): owner, co-owner, guardian, rider or lessee. A lessee or rider
now gets those rows without the author. No switch: this closes a gap. Real app and Mongo.
"""
from __future__ import annotations

import pytest

from core import authorship
from test_c103_minor_owner_writes import BARN, _headers, _seed

AUTHOR = {"created_by_user_id": "manager", "created_by_name": "Mia Manager"}
PATHS = ("medications", "vet-records", "injuries")
ROWS = {"medications": {"name": "Bute", "dosage": "1 g", "frequency": "daily"},
        "vet_records": {"type": "exam", "title": "Exam", "date": "2026-11-01"},
        "injuries": {"title": "Heel cut", "status": "active"}}


def _signed(db, horse):
    for coll, row in ROWS.items():
        db[coll].insert_one({**row, "id": f"{coll}_{horse}", "horse_id": horse, "barn_id": BARN,
                             "created_at": "2026-11-01T10:00:00+00:00", **AUTHOR})


def _lease(db, horse, uid):
    db.horse_access_grants.insert_one({"id": f"g_{horse}_{uid}", "horse_id": horse, "barn_id": BARN, "grant_type": "lessee",
                                       "status": "active", "grantee_user_id": uid})
    db.horses.update_one({"id": horse}, {"$addToSet": {"lessee_user_ids": uid}})


def _lists(client, headers, horse):
    out = {}
    for path in PATHS:
        response = client.get(f"/api/{path}?horse_id={horse}", headers=headers)
        assert response.status_code == 200, (path, response.text)
        rows = [r for r in response.json() if r.get("horse_id") == horse]
        assert rows, (path, response.text)   # the reader does read the rows: the test is about who recorded them
        out[path] = rows
    return out


@pytest.mark.parametrize("uid,role", [("buyer", "horse_owner"), ("no_age", "rider")])
def test_a_lessee_reads_the_rows_without_who_recorded_them(client, isolated_app_database, uid, role):
    db = isolated_app_database
    _seed(db, client)
    _signed(db, "h_adult")
    _lease(db, "h_adult", uid)
    for path, rows in _lists(client, _headers(uid, role), "h_adult").items():
        assert not any(set(authorship.AUTHOR_FIELDS) & set(r) for r in rows), (path, rows)


@pytest.mark.parametrize("uid,role,horse", [("adult", "horse_owner", "h_adult"), ("guardian", "parent", "h_minor"),
                                            ("manager", "barn_manager", "h_adult")])
def test_the_owner_side_and_the_barns_staff_still_read_who_recorded_them(client, isolated_app_database, uid, role, horse):
    db = isolated_app_database
    _seed(db, client)
    _signed(db, horse)
    for path, rows in _lists(client, _headers(uid, role), horse).items():
        assert all(r.get("created_by_name") == "Mia Manager" for r in rows), (path, rows)


def test_it_is_decided_horse_by_horse(client, isolated_app_database):
    """One reader owns one horse and leases another: the author stays on the first and leaves the second."""
    db = isolated_app_database
    _seed(db, client)
    db.horses.insert_one({"id": "h_buyer", "barn_id": BARN, "name": "Buyer's", "status": "active", "owner_id": "buyer"})
    _signed(db, "h_buyer")
    _signed(db, "h_adult")
    _lease(db, "h_adult", "buyer")
    response = client.get("/api/vet-records", headers=_headers("buyer"))
    assert response.status_code == 200, response.text
    by_horse = {r["horse_id"]: r for r in response.json()}
    assert by_horse["h_buyer"]["created_by_name"] == "Mia Manager"
    assert "created_by_name" not in by_horse["h_adult"] and "created_by_user_id" not in by_horse["h_adult"]


def test_a_row_with_no_single_horse_loses_its_author_and_never_fails(isolated_app_database):
    """A legacy row naming several horses, or none, isn't any one horse's: it reads without the author."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    db = isolated_app_database
    rows = [{"id": "a", "horse_id": ["h1", "h2"], **AUTHOR}, {"id": "b", **AUTHOR}]

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await authorship.authors_for_the_owner_side(mongo[db.name], {"id": "adult", "role": "horse_owner"}, rows)
        finally:
            mongo.close()
    out = asyncio.run(run())
    assert [set(authorship.AUTHOR_FIELDS) & set(r) for r in out] == [set(), set()]


@pytest.mark.parametrize("uid,role", [("buyer", "horse_owner"), ("adult", "horse_owner")])
def test_a_route_listing_a_row_that_names_several_horses_still_answers_and_drops_the_author(client, isolated_app_database,
                                                                                            uid, role):
    """The list horse_id guard, through the route: a legacy vet record naming two horses reaches the lessee and the
    owner of one of them (care_read_filter's $in matches the array). It isn't one horse's, so neither reads who
    recorded it, and the list still answers 200."""
    db = isolated_app_database
    _seed(db, client)
    _lease(db, "h_adult", "buyer")
    db.vet_records.insert_one({"id": "vet_two", "horse_id": ["h_adult", "h_other"], "barn_id": BARN, "title": "Shared visit",
                               "date": "2026-11-01", "created_at": "2026-11-01T10:00:00+00:00", **AUTHOR})
    response = client.get("/api/vet-records", headers=_headers(uid, role))
    assert response.status_code == 200, response.text
    (row,) = [r for r in response.json() if r.get("id") == "vet_two"]
    assert not set(authorship.AUTHOR_FIELDS) & set(row), row
