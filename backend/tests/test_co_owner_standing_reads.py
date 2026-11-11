"""Co-owners read what a single owner reads, and nothing more (founder C91).

Every field a horse can name an owner in, through the real routes: the upcoming list, the pulse horse count and pairing a
horse with a training event. What a co-owner must not get is tested beside what they must.

Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token
from test_training_events_core import BARN, ROOT, db as te_db, div, h as te_h, make_open, ok, on  # noqa: F401

FIELDS = ("owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")
LIST_FIELDS = ("secondary_owner_ids", "owner_user_ids")


def named(field, uid):
    return {field: [uid] if field in LIST_FIELDS else uid}


def co_owned(horse_id, field, uid, barn=BARN, **extra):
    """A horse with another recorded owner, naming ``uid`` only in ``field``."""
    first = {} if field == "owner_id" else {"owner_id": "owner_first"}
    return {"id": horse_id, "barn_id": barn, "name": horse_id, "status": "active", **first, **named(field, uid), **extra}


def bearer(uid, role, barn=BARN):
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


def person(uid, role, barn=BARN):
    return {"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": barn,
            "email_verified": True, "account_status": "active", "role_status": "active", "minor_status": "adult"}


def task(tid, horse_id, category="vet", **extra):
    when = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    return {"id": tid, "barn_id": BARN, "linked_horse_ids": [horse_id], "category": category, "status": "scheduled",
            "scheduled_at": when, "title": f"{tid} title", **extra}


@pytest.mark.parametrize("no_id", [None, ""])
def test_no_id_owns_nothing_even_a_horse_with_no_owner_fields(isolated_app_database, no_id):
    from core.leasee_grants import owner_clause

    isolated_app_database.horses.insert_many([{"id": "h_unowned", "barn_id": BARN}, co_owned("h_owned", "owner_id", "member")])
    assert isolated_app_database.horses.count_documents(owner_clause(no_id)) == 0
    assert isolated_app_database.horses.count_documents({"id": "h_unowned", **owner_clause(no_id)}) == 0
    assert isolated_app_database.horses.count_documents(owner_clause("member")) == 1


@pytest.fixture
def upcoming_db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_one({"id": BARN, "name": "Co-owners", "status": "active"})
    d.users.insert_many([person("member", "horse_owner"), person("stranger", "horse_owner"), person("groom_co", "groom")])
    d.tasks.insert_many([task("t_mine", "h_mine", staff_notes="Staff only wording", assigned_to="groom_co"),
                         task("t_meds", "h_mine", category="medication"), task("t_other", "h_other")])
    return d


@pytest.mark.parametrize("field", FIELDS)
def test_upcoming_reaches_every_owner_field_and_only_their_horse(client, upcoming_db, field):
    upcoming_db.horses.insert_many([co_owned("h_mine", field, "member"), {"id": "h_other", "barn_id": BARN, "owner_id": "owner_first"}])
    r = client.get("/api/owner/upcoming", headers=bearer("member", "horse_owner"))
    assert [row["id"] for row in ok(r)] == ["t_mine"]   # not the other horse, not a non-appointment category
    assert "Staff only wording" not in r.text and "assigned_to" not in r.text


@pytest.mark.parametrize("named_as", ["trainer_id", "trainer_user_id", "rider_id"])
def test_upcoming_gives_nothing_to_someone_the_horse_names_but_not_as_owner(client, upcoming_db, named_as):
    upcoming_db.horses.insert_one({"id": "h_mine", "barn_id": BARN, "owner_id": "owner_first", named_as: "stranger"})
    assert ok(client.get("/api/owner/upcoming", headers=bearer("stranger", "horse_owner"))) == []


def test_upcoming_stays_in_the_readers_barn_and_for_owners(client, upcoming_db):
    upcoming_db.horses.insert_one(co_owned("h_mine", "secondary_owner_ids", "member", barn="barn_elsewhere"))
    assert ok(client.get("/api/owner/upcoming", headers=bearer("member", "horse_owner"))) == []
    assert client.get("/api/owner/upcoming", headers=bearer("groom_co", "groom")).status_code == 403


@pytest.mark.parametrize("field", FIELDS)
def test_pulse_counts_a_horse_held_through_any_owner_field(client, isolated_app_database, field):
    d = isolated_app_database
    d.users.insert_one(person("solo", "horse_owner", barn="acct_solo"))
    d.account_memberships.insert_one({"user_id": "solo", "account_id": "acct_solo", "account_type": "individual_owner",
                                      "role": "horse_owner", "membership_status": "active"})
    d.horses.insert_many([co_owned("h_mine", field, "solo", barn="acct_solo"),
                          {"id": "h_other", "barn_id": "acct_solo", "owner_id": "owner_first", "trainer_id": "solo"}])
    body = ok(client.get("/api/pulse/today", headers=bearer("solo", "horse_owner", "acct_solo")))
    assert body["scope"]["kind"] == "individual_owner" and body["cards"]["horse_care"]["horses"] == 1


def entry_request(event, rid, horse, rider="r1"):
    return {"request_id": f"entry-request-{rid}", "rider_id": rider, "horse_id": horse, "division_id": div(event, 0)}


@pytest.mark.parametrize("field", FIELDS)
def test_a_co_owner_pairs_their_horse_and_no_other(client, te_db, on, field):  # noqa: F811
    te_db.horses.insert_one(co_owned("h_co", field, "owner_te"))
    event = make_open(client)
    refused = client.post(f"{ROOT}/{event['id']}/entry-requests", json=entry_request(event, "a", "h1"), headers=te_h("owner_te"))
    assert refused.status_code == 422 and "your own horses" in refused.text
    ok(client.post(f"{ROOT}/{event['id']}/entry-requests", json=entry_request(event, "b", "h_co"), headers=te_h("owner_te")))
    assert te_db.training_event_entries.find_one({"horse_id": "h_co"})["rider_id"] == "r1"


def test_a_horse_naming_someone_as_its_trainer_is_not_theirs_to_pair(client, te_db, on):  # noqa: F811
    te_db.horses.insert_one({"id": "h_tr", "barn_id": BARN, "name": "Tr", "owner_id": "owner_first", "trainer_id": "owner_te"})
    event = make_open(client)
    r = client.post(f"{ROOT}/{event['id']}/entry-requests", json=entry_request(event, "c", "h_tr"), headers=te_h("owner_te"))
    assert r.status_code == 422 and "your own horses" in r.text
