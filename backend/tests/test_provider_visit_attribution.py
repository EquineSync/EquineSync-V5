"""Founder 14a (9 Nov 2026): every provider visit row an authorized reader sees names the provider and their practice,
as they were when the visit was made, behind PROVIDER_FEATURES=visit_attribution. The snapshot is HLC's shared author
shape (core/authorship.author_snapshot, with the practice as ``org_name``). It is written whether or not the switch is
on; only the owner/lessee rows and the barn's Care Ledger history show it, and only with the switch on. Real
application, normal JWT, test DB; the world is the screen contract's."""
import pytest

from core import provider_visits as pv
from test_provider_visits_screen_contract import MANAGER, OWNER, VET, h, later, seed

ON = "provider_visits,service_closure,word_sharing,visit_attribution"
OFF = "provider_visits,service_closure,word_sharing"


def _brand(db, name, uid=VET):
    db.provider_branding.update_one({"provider_user_id": uid}, {"$set": {"provider_user_id": uid, "business_name": name}},
                                    upsert=True)


def _completed_visit(client, service="Spring check"):
    planned = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["pvs-h1"], "category": "vet", "service": service,
        "timing": {"mode": "day", "day": later(days=-1)[:10]}})
    assert planned.status_code == 201, planned.text
    done = client.post(f"/api/service-provider/visits/{planned.json()['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "expected_revision": planned.json()["revision"]})
    assert done.status_code == 200, done.text
    return planned.json()["id"]


def _owner_row(client, visit_id):
    r = client.get("/api/horses/pvs-h1/provider-visits", headers=h(OWNER))
    assert r.status_code == 200, r.text
    [row] = [v for v in r.json()["items"] if v["id"] == visit_id]
    return row


def _ledger_row(client, visit_id):
    r = client.get("/api/horse-ledger/pvs-h1/history", headers=h(MANAGER), params={"limit": 50})
    assert r.status_code == 200, r.text
    [row] = [e for e in r.json()["items"] if e.get("entry_type") == "provider_visit" and e.get("visit_id") == visit_id]
    return row


def test_the_owner_and_the_barn_see_who_and_which_practice_as_it_was_then(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    visit_id = _completed_visit(client)
    said = {"name": "Pvs-Vet", "practice": "Cedar Equine Vets"}
    assert _owner_row(client, visit_id)["attribution"] == said
    assert _ledger_row(client, visit_id)["attribution"] == said
    # Later the vet renames themself and their practice: the visit keeps what it was made under.
    db.users.update_one({"id": VET}, {"$set": {"full_name": "Dr Someone Else"}})
    _brand(db, "Other Practice")
    assert _owner_row(client, visit_id)["attribution"] == said
    assert _ledger_row(client, visit_id)["attribution"] == said


def test_with_the_switch_off_nothing_new_is_shown_but_the_visit_still_records_it(client, isolated_app_database,
                                                                               monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", OFF)
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    visit_id = _completed_visit(client)
    assert "attribution" not in _owner_row(client, visit_id)
    assert "attribution" not in _ledger_row(client, visit_id)
    stored = db.provider_visits.find_one({"id": visit_id})
    assert (stored["created_by_name"], stored["created_by_org"]) == ("Pvs-Vet", "Cedar Equine Vets")
    entry = db.horse_provider_visit_entries.find_one({"visit_id": visit_id})
    assert (entry["created_by_name"], entry["created_by_org"]) == ("Pvs-Vet", "Cedar Equine Vets")   # the visit's own
    monkeypatch.setenv("PROVIDER_FEATURES", ON)                                     # turned on later: shown as recorded
    assert _owner_row(client, visit_id)["attribution"] == {"name": "Pvs-Vet", "practice": "Cedar Equine Vets"}


@pytest.mark.parametrize("memberships,expected", [(1, "Hill Vets Ltd"), (2, "Cedar Equine Vets"), (0, "Cedar Equine Vets")])
def test_the_practice_is_their_one_practice_else_their_business_name(client, isolated_app_database, monkeypatch,
                                                                     memberships, expected):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "true")
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    for i in range(memberships):
        db.provider_practices.insert_one({"id": f"pp-{i}", "name": ["Hill Vets Ltd", "Valley Vets"][i]})
        db.provider_practice_memberships.insert_one({"id": f"ppm-{i}", "practice_id": f"pp-{i}", "user_id": VET,
                                                     "status": "active", "role": "practitioner"})
    visit_id = _completed_visit(client)
    assert _owner_row(client, visit_id)["attribution"]["practice"] == expected


@pytest.mark.parametrize("business_name", [None, "", "billing@cedarvets.example", "Call 555 010 9999"])
def test_an_unknown_practice_or_contact_details_record_no_practice(client, isolated_app_database, monkeypatch,
                                                                    business_name):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    if business_name is not None:
        _brand(db, business_name)
    visit_id = _completed_visit(client)
    assert _owner_row(client, visit_id)["attribution"] == {"name": "Pvs-Vet", "practice": None}   # "Practice not recorded"
    assert db.provider_visits.find_one({"id": visit_id})["created_by_org"] is None   # never stored, for any later reader


@pytest.mark.parametrize("stored,expected", [("Dr Old Name", "Dr Old Name"), ("vet@example.com", None), (None, None)])
def test_a_visit_from_before_14a_keeps_its_name_and_never_gains_todays_practice(client, isolated_app_database,
                                                                                monkeypatch, stored, expected):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")                                                 # today's practice
    visit_id = _completed_visit(client)
    for coll, key in (("provider_visits", "id"), ("horse_provider_visit_entries", "visit_id")):   # as written before 14a
        db[coll].update_one({key: visit_id}, {"$set": {"provider_name": stored},
                                              "$unset": {k: "" for k in ("created_by_user_id", "created_by_name",
                                                                         "created_by_role", "created_by_org")}})
    assert _owner_row(client, visit_id)["attribution"] == {"name": expected, "practice": None}
    assert _ledger_row(client, visit_id)["attribution"] == {"name": expected, "practice": None}


def test_a_name_that_is_an_email_is_never_shown():
    assert pv.attribution({"created_by_name": "vet@example.com", "created_by_org": "Cedar"}) == \
        {"name": None, "practice": "Cedar"}
    assert pv.attribution({"created_by_name": None, "created_by_org": None}) == {"name": None, "practice": None}
