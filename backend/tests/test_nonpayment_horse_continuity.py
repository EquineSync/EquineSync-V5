"""FF-07-R007 through the real routes: a past-due barn that's read-only (founder C37) still lets a horse be sold, with each
step's own check of who may act. Lead 7 Nov; the founder confirms before FINANCE_FEATURES=nonpayment_read_only goes on."""
from __future__ import annotations

import pytest

from test_c103_minor_owner_writes import BARN, _headers, _seed, _transfer


@pytest.fixture
def read_only(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db, client)
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    db.barns.update_one({"id": BARN}, {"$set": {"dunning_read_only": True}})
    return db


def _read_only_refusal(response):
    return response.status_code == 403 and "read-only" in str(response.json().get("detail"))


def test_a_guardian_still_sells_their_wards_horse(client, read_only):
    sale = _transfer(client, "guardian", "h_minor")
    assert sale.status_code in (200, 201), sale.text


def test_the_source_barn_still_approves_a_sale_to_another_barn(client, read_only):
    read_only.users.update_one({"id": "buyer"}, {"$set": {"barn_id": "barn_c103_b"}})
    sale = client.post("/api/horse-transfers", headers=_headers("adult"),
                       json={"horse_id": "h_adult", "new_owner_user_id": "buyer", "destination_barn_id": "barn_c103_b"})
    assert sale.status_code in (200, 201), sale.text
    approved = client.post(f"/api/horse-transfers/{sale.json()['id']}/barn-approve", headers=_headers("manager", "barn_manager"),
                           json={"reason": "Leaving"})
    assert approved.status_code == 200, approved.text


def test_each_step_still_checks_who_may_act(client, read_only):
    refused = _transfer(client, "stranger", "h_adult")
    assert refused.status_code in (403, 404) and not _read_only_refusal(refused)


def test_the_barns_other_writes_stay_read_only(client, read_only):
    for uid, role in (("manager", "barn_manager"), ("guardian", "parent")):
        edit = client.patch("/api/horses/h_minor", headers=_headers(uid, role), json={"breed": "Arab"})
        assert _read_only_refusal(edit), (uid, edit.text)
    assert read_only.horses.find_one({"id": "h_minor"}).get("breed") != "Arab"


def test_a_barn_thats_paid_up_is_unchanged(client, isolated_app_database, monkeypatch):
    _seed(isolated_app_database, client)
    monkeypatch.setenv("FINANCE_FEATURES", "nonpayment_read_only")
    assert client.patch("/api/horses/h_minor", headers=_headers("guardian", "parent"), json={"breed": "Arab"}).status_code == 200
