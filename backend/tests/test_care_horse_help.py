"""Founder, 8 Nov 2026 (item 9): a Help option on each horse's profile lists its care providers (trainer, vet,
farrier and other recurring providers), the owner at the top for anyone who is not the owner. Read-only, behind
CARE_HORSE_HELP_ENABLED (the route mounts only when it is on). Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import care_horse_help as help_
from core import horse_ledger_grants as hlg
from routes.care_horse_help import build_router
from test_owner_sees_everything import MANAGER, OWNER, REMOVED_TRAINER, _db

PATH = "/api/horses/h-bella/help"
VET = {"id": "vet-1", "role": "veterinarian", "barn_id": "barn-1", "full_name": "Val Vet", "email": "val@x.test",
       "phone": "555-0100"}
LESSEE = {"id": "lessee-1", "role": "horse_owner", "barn_id": "barn-1", "full_name": "Lee Lessee"}


def _client(db, user: Dict[str, Any]) -> TestClient:
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def _world():
    db = _db()
    db.users.rows += [{**dict(OWNER), "full_name": "Olive Owner"}, dict(VET), dict(LESSEE),
                      {"id": "trainer-1", "role": "trainer", "barn_id": "barn-1", "full_name": "Terry Trainer"},
                      {"id": "fay-1", "role": "farrier", "barn_id": "barn-1", "full_name": "Fay Farrier"},
                      {"id": "dee-1", "role": "service_provider", "barn_id": "barn-1", "full_name": "Dee Dentist"},
                      {"id": "dan-1", "role": "service_provider", "barn_id": "barn-1", "full_name": "Dan Dentist"}]
    db.users.rows = [u for u in db.users.rows if not (u["id"] == "owner-1" and "full_name" not in u)]
    db.barns.rows.append({"id": "barn-1", "status": "active"})
    db.service_providers.rows.append({"id": "sp-1", "barn_id": "barn-1", "name": "Fay Farrier", "company": "Fay's Forge",
                                      "phone": "555-0199", "email": "fay@forge.test", "provider_user_id": "fay-1"})
    db.horse_provider_assignments.rows += [
        {"id": "hpa-2", "horse_id": "h-bella", "barn_id": "barn-1", "category": "dentist", "status": "active",
         "provider_user_ids": ["dee-1", "dan-1"], "practice_name": "Smile Equine"},
        {"id": "hpa-old", "horse_id": "h-bella", "barn_id": "barn-old", "category": "vet", "status": "active",
         "provider_user_id": "vet-elsewhere"},
        {"id": "hpa-ended", "horse_id": "h-bella", "barn_id": "barn-1", "category": "chiropractor", "status": "ended",
         "provider_user_id": "dan-1"}]
    db[hlg.COLLECTION].rows.append({"id": "g-1", "horse_id": "h-bella", "barn_id": "barn-1", "grant_type": hlg.GRANT_TYPE,
                                    "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_ACTIVE,
                                    "grantee_user_id": "vet-1", "redactions": []})
    db.horses.rows[0]["lessee_user_ids"] = ["lessee-1"]
    db[hlg.fd08.COLLECTION].rows.append({"id": "lease-1", "horse_id": "h-bella", "barn_id": "barn-1",
                                         "grant_type": hlg.fd08.GRANT_TYPE, "grantee_user_id": "lessee-1",
                                         "status": hlg.fd08.STATUS_ACTIVE})
    return db


def _items(db, user):
    r = _client(db, user).get(PATH)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _names(items):
    return [(i["kind"], i["name"]) for i in items]


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def routed(db, *, barn_id, user_ids, exclude=()):
        return [(u, False) for u in user_ids if u not in exclude]
    monkeypatch.setattr("core.hlc_notices.routed", routed)


def test_the_switch_starts_off():
    assert help_.enabled({}) is False and help_.enabled({help_.ENV: "1"}) is True


def test_barn_staff_see_the_owner_first_then_the_trainer_then_providers_in_order():
    assert _names(_items(_world(), MANAGER)) == [
        ("owner", "Olive Owner"), ("trainer", "Terry Trainer"), ("vet", "Val Vet"),
        ("farrier", "Fay Farrier"), ("dentist", "Dan Dentist"), ("dentist", "Dee Dentist")]


def test_the_owner_sees_the_providers_without_themselves():
    assert [k for k, _ in _names(_items(_world(), OWNER))] == ["trainer", "vet", "farrier", "dentist", "dentist"]


def test_a_lessee_sees_the_owner_first():
    assert _names(_items(_world(), LESSEE))[0] == ("owner", "Olive Owner")


def test_a_provider_sees_the_owner_first_unless_their_grant_hides_the_owners_identity():
    db = _world()
    assert _names(_items(db, VET))[0] == ("owner", "Olive Owner")
    db[hlg.COLLECTION].rows[0]["redactions"] = [help_.OWNER_IDENTITY]
    assert "owner" not in [k for k, _ in _names(_items(db, VET))]


def test_a_company_or_practice_is_named_and_no_phone_or_email_is_ever_shown():
    items = _items(_world(), MANAGER)
    by = {(i["kind"], i["name"]): i for i in items}
    assert by[("farrier", "Fay Farrier")]["company"] == "Fay's Forge"
    assert by[("dentist", "Dee Dentist")]["company"] == "Smile Equine"
    text = str(items)
    for private in ("555-01", "@", "fay@forge.test", "val@x.test"):
        assert private not in text


def test_only_current_providers_where_the_horse_is_now():
    names = [n for _, n in _names(_items(_world(), MANAGER))]
    assert "vet-elsewhere" not in str(names) and names.count("Dan Dentist") == 1  # the ended chiropractor row is gone


def test_nobody_the_owner_removed_is_listed_or_answered():
    db = _world()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["trainer-0", "fay-1"]
    names = [n for _, n in _names(_items(db, MANAGER))]
    assert "Fay Farrier" not in names
    assert _client(db, REMOVED_TRAINER).get(PATH).status_code == 404


def test_a_removed_trainer_of_record_is_not_shown_as_the_trainer():
    db = _world()
    db.horses.rows[0]["removed_custodian_user_ids"] = ["trainer-1"]
    assert "trainer" not in [k for k, _ in _names(_items(db, MANAGER))]


def test_a_stranger_and_another_barns_staff_get_404():
    db = _world()
    for user in ({"id": "nobody", "role": "horse_owner", "barn_id": "barn-1"},
                 {**MANAGER, "id": "mgr-9", "barn_id": "barn-2"},
                 {"id": "vet-9", "role": "veterinarian", "barn_id": "barn-1"}):
        assert _client(db, user).get(PATH).status_code == 404, user


def test_a_disabled_barn_lists_no_providers():
    db = _world()
    db.barns.rows[0]["status"] = "disabled"
    assert [k for k, _ in _names(_items(db, MANAGER))] == ["owner", "trainer"]


def test_a_minor_owners_verified_guardian_is_listed_in_their_place(monkeypatch):
    async def routed(db, *, barn_id, user_ids, exclude=()):
        return [("guardian-1", True)]
    monkeypatch.setattr("core.hlc_notices.routed", routed)
    db = _world()
    db.users.rows.append({"id": "guardian-1", "role": "parent", "barn_id": "barn-1", "full_name": "Gwen Guardian"})
    first = _items(db, MANAGER)[0]
    assert (first["kind"], first["label"], first["name"]) == ("owner_guardian", "Owner's guardian", "Gwen Guardian")
