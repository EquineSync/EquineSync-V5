"""Founder 14a, Providers Phase 1b (9 Nov 2026). A provider's visit notes record who made them and their practice, as
visits do (#1289). A shared ledger (FD-27 granted view) never returns that snapshot whole. With
PROVIDER_FEATURES=visit_attribution on, each note says who made it and their practice, and a "provider visits" section
lists the visits completed on the horse, by horse_id (agreed with HLC), with structured facts and who made each, never
the provider's words. Off, the granted view is as it was. Real application and test DB; the screen contract's world."""
import asyncio
import os

import pytest

from motor.motor_asyncio import AsyncIOMotorClient

from core import horse_ledger_grants as hlg
from core.authorship import AUTHOR_FIELDS
from test_provider_visits_screen_contract import OWNER, VET, h, later, seed

ON = "provider_visits,service_closure,word_sharing,visit_attribution"
OFF = "provider_visits,service_closure,word_sharing"
# Issued by the horse's owner: only an owner-issued share carries provider visit notes (the lead, 15 Nov 2026).
GRANT = {"id": "g-buyer", "category": "buyer", "redactions": [], "granted_by_user_id": OWNER}


def _brand(db, name):
    db.provider_branding.update_one({"provider_user_id": VET}, {"$set": {"provider_user_id": VET, "business_name": name}},
                                    upsert=True)


def _note(client):
    r = client.post("/api/service-provider/visit-notes", headers=h(VET), json={
        "horse_id": "pvs-h1", "category": "vet", "title": "Lameness check", "notes": "Sound at the walk.",
        "visit_date": later(days=-1)[:10]})
    assert r.status_code in (200, 201), r.text
    return r.json()


def _completed_visit(client):
    planned = client.post("/api/service-provider/visits", headers=h(VET), json={
        "horse_ids": ["pvs-h1"], "category": "vet", "service": "Typed by the vet",
        "timing": {"mode": "day", "day": later(days=-1)[:10]}})
    assert planned.status_code == 201, planned.text
    done = client.post(f"/api/service-provider/visits/{planned.json()['id']}/results", headers=h(VET), json={
        "horse_id": "pvs-h1", "outcome": "completed", "notes": "Private words", "service_performed": "Also typed",
        "follow_up_due": later(days=30)[:10], "expected_revision": planned.json()["revision"]})
    assert done.status_code == 200, done.text
    return planned.json()["id"]


def _view(db, **kw):
    horse = db.horses.find_one({"id": "pvs-h1"}, {"_id": 0})

    async def compose():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await hlg.compose_granted_view(motor[os.environ["DB_NAME"]], horse, GRANT, **kw)
        finally:
            motor.close()
    return asyncio.run(compose())


def test_a_visit_note_records_who_made_it_and_their_practice_and_the_provider_reads_no_more(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", OFF)                                    # written whether or not it's on
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    made = _note(client)
    stored = db.provider_visit_notes.find_one({"id": made["id"]})
    assert (stored["created_by_name"], stored["created_by_org"]) == ("Pvs-Vet", "Cedar Equine Vets")
    assert not set(AUTHOR_FIELDS) & set(made)                                       # the provider's own reply


def test_with_the_switch_off_the_granted_view_is_as_it_was(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", OFF)
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    _note(client)
    _completed_visit(client)
    view = _view(db)
    assert "provider_visits" not in view and "provider_visits" not in view["sections"]
    [note] = view["provider_visit_notes"]
    assert "attribution" not in note and not set(AUTHOR_FIELDS) & set(note)         # the snapshot never whole
    stored = db.provider_visit_notes.find_one({}, {"_id": 0})
    # Everything else as before, except what a share never hands its recipient: the account id, and a stored name that
    # is an email or phone number (lead, 9 Nov 2026). This one is a real name, so it stays.
    assert note == {k: v for k, v in stored.items() if k not in {*AUTHOR_FIELDS, "provider_user_id"}}
    assert note["provider_name"] == "Pvs-Vet"


def test_with_the_switch_on_a_grantee_reads_who_made_each_visit_and_note_and_not_their_words(
        client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    _brand(db, "Cedar Equine Vets")
    _note(client)
    visit_id = _completed_visit(client)
    view = _view(db)
    said = {"name": "Pvs-Vet", "practice": "Cedar Equine Vets"}
    [note] = view["provider_visit_notes"]
    assert note["attribution"] == said and not set(AUTHOR_FIELDS) & set(note)
    assert "provider_name" not in note and "provider_user_id" not in note          # never the stored name (maybe an email)
    [visit] = view["provider_visits"]
    assert set(visit) == {"id", "completed_at", "category", "follow_up_due", "attribution"}
    assert visit["attribution"] == said and visit["category"] == "vet" and visit["follow_up_due"]
    assert "Typed by the vet" not in str(visit) and "Private words" not in str(visit) and "Also typed" not in str(visit)
    assert view["sections"]["provider_visits"] == {"shown": 1, "truncated": False, "cap": 100}
    entry = db.horse_provider_visit_entries.find_one({"visit_id": visit_id})
    assert visit["id"] == entry["id"]


def test_a_visit_from_another_barn_follows_the_horse_and_a_retracted_one_does_not(client, isolated_app_database,
                                                                                    monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    visit_id = _completed_visit(client)
    db.horse_provider_visit_entries.update_one({"visit_id": visit_id}, {"$set": {"barn_id": "pvs-old-barn"}})
    assert [v["id"] for v in _view(db)["provider_visits"]] == [db.horse_provider_visit_entries.find_one()["id"]]
    db.horse_provider_visit_entries.update_one({"visit_id": visit_id}, {"$set": {"retracted": True}})
    assert _view(db)["provider_visits"] == []


def test_a_visit_shows_only_a_known_category_and_a_well_formed_follow_up_date(client, isolated_app_database, monkeypatch):
    # As every ledger reader sees an entry (care_provider_visits.public_facts): free text an older entry holds never shows.
    monkeypatch.setenv("PROVIDER_FEATURES", ON)
    db = isolated_app_database
    seed(db)
    visit_id = _completed_visit(client)
    db.horse_provider_visit_entries.update_one({"visit_id": visit_id}, {"$set": {
        "category": "Hoof abscess drained, owner Jane", "follow_up": {"due_date": "ring Jane next week"}}})
    [visit] = _view(db)["provider_visits"]
    assert visit["category"] == "other" and visit["follow_up_due"] is None


@pytest.mark.parametrize("switches", [OFF, ON])
def test_a_share_never_hands_its_recipient_a_providers_email_or_account_id(client, isolated_app_database, monkeypatch,
                                                                          switches):
    # Lead ruling, 9 Nov 2026 (no switch): the stored name passes through safe_name and the account id is left out.
    # Changing what a share shows asks a share reviewed before to be reviewed again (projection_version).
    monkeypatch.setenv("PROVIDER_FEATURES", switches)
    db = isolated_app_database
    seed(db)
    _note(client)
    db.provider_visit_notes.update_one({}, {"$set": {"provider_name": "pvs-vet@example.invalid"},   # as written by an
                                            "$unset": {k: "" for k in AUTHOR_FIELDS}})        # account with no full name
    [note] = _view(db)["provider_visit_notes"]
    assert "provider_user_id" not in note and "example.invalid" not in str(note)


@pytest.mark.parametrize("switches", [OFF, ON])
def test_support_keeps_the_providers_account_id_for_case_work(client, isolated_app_database, monkeypatch, switches):
    # Lead, 9 Nov 2026: EquineSync support's horse view (every_barn, platform_assist alone) needs the id, switch on or off.
    monkeypatch.setenv("PROVIDER_FEATURES", switches)
    db = isolated_app_database
    seed(db)
    _note(client)
    [note] = _view(db, every_barn=True)["provider_visit_notes"]
    assert note["provider_user_id"] == VET


@pytest.mark.parametrize("support", [False, True])
def test_the_barns_provider_assignments_never_carry_the_providers_account_id_to_a_recipient(
        client, isolated_app_database, monkeypatch, support):
    # The same rule for the "service providers" section: the barn's assignment rows, read whole, held the account id.
    monkeypatch.setenv("PROVIDER_FEATURES", OFF)
    db = isolated_app_database
    seed(db)
    view = _view(db, every_barn=True) if support else _view(db)
    rows = [r for r in view["service_providers"] if r.get("horse_id") == "pvs-h1"]
    assert rows and all(r.get("category") for r in rows)                           # the rows themselves still show
    if support:
        assert {r.get("provider_user_id") for r in rows} >= {VET}                   # support keeps it for case work
    else:
        assert all("provider_user_id" not in r and "provider_user_ids" not in r for r in rows)
