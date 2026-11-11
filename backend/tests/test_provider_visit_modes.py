"""Lead ruling, 9 Nov 2026 (for founder 20f: a provider's next visit "may be virtual or in person"). A provider visit is in
person or virtual: ``visit_mode`` (named so because ``timing`` already has a ``mode``). Every visit stores one, in person
unless the provider says virtual; marking one virtual, and reading the mode, need PROVIDER_FEATURES=visit_modes. Real
application and test DB; the screen contract's world."""
import pytest

from test_provider_visits_screen_contract import OWNER, VET, h, later, seed

OFF = "provider_visits"
ON = "provider_visits,visit_modes"


def plan(client, **over):
    return client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["pvs-h1"], "category": "vet", "service": "Check-in",
        "timing": {"mode": "day", "day": later(days=2)[:10]}, **over})


def owner_row(client, visit_id):
    [row] = [v for v in client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER)).json()["items"]
             if v["id"] == visit_id]
    return row


def test_with_the_switch_off_every_visit_is_in_person_and_nothing_new_is_shown(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", OFF)
    db = isolated_app_database
    seed(db)
    made = plan(client)
    assert made.status_code == 201, made.text
    assert "visit_mode" not in made.json()
    assert db.provider_visits.find_one({"id": made.json()["id"]})["visit_mode"] == "in_person"   # stored all the same
    listed = client.get("/api/service-provider/visits", headers=h(VET)).json()
    assert "visit_modes" not in listed and all("visit_mode" not in v for v in listed["items"])
    assert "visit_mode" not in owner_row(client, made.json()["id"])
    refused = plan(client, visit_mode="virtual")
    assert refused.status_code == 422 and refused.json()["detail"] == "A visit can't be marked virtual right now."
    assert plan(client, visit_mode="in_person").status_code == 201


def test_with_the_switch_on_a_provider_plans_a_virtual_visit_and_the_owner_reads_it(client, isolated_app_database,
                                                                                 monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    assert client.get("/api/service-provider/visits", headers=h(VET)).json()["visit_modes"] is True
    made = plan(client, visit_mode="virtual")
    assert made.status_code == 201, made.text
    assert made.json()["visit_mode"] == "virtual"
    assert db.provider_visits.find_one({"id": made.json()["id"]})["visit_mode"] == "virtual"
    assert owner_row(client, made.json()["id"])["visit_mode"] == "virtual"
    assert plan(client)                                                              # unsaid: in person
    assert {v["visit_mode"] for v in client.get("/api/service-provider/visits", headers=h(VET)).json()["items"]} == \
        {"virtual", "in_person"}


@pytest.mark.parametrize("value", ["video", "", "VIRTUAL"])
def test_only_in_person_or_virtual(client, isolated_app_database, monkeypatch, value):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    seed(isolated_app_database)
    refused = plan(client, visit_mode=value)
    assert refused.status_code == 422 and "visit_mode must be one of" in refused.json()["detail"]


def test_a_visit_from_before_reads_as_in_person(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    made = plan(client).json()
    db.provider_visits.update_one({"id": made["id"]}, {"$unset": {"visit_mode": ""}})   # as written before visit_mode
    assert owner_row(client, made["id"])["visit_mode"] == "in_person"
