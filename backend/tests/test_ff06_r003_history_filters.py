"""FF-06-R003 (founder C82, 4 Nov 2026): date filters read in the barn's time zone, and identity, passport and
lifecycle events join the horse's Activity & History.

- Inclusive from/to dates are the barn's days, as instants; a bad date is refused, not ignored.
- Staff see these events with the reason; the owner side sees the title alone; a merge never names the other horse; a
  rider on the curated view does not get them.
- A life fact sits on the day it asserts; a year or a month is said, never placed on a guessed day.
In-process, on the real app and its database."""
from __future__ import annotations

from core import hlc_features
from core.auth import create_token

BARN = "barn_r003"
OWNER, ADMIN, RIDER = "r003_owner", "r003_admin", "r003_rider"
URL = "/api/horses/h_comet/timeline"


def _headers(user_id: str, role: str):
    return {"Authorization": f"Bearer {create_token(user_id, role, BARN)}"}


def _seed(db, timezone_name="America/Denver"):
    db.barns.insert_one({"id": BARN, "name": "R003 Barn", "status": "active", "timezone": timezone_name})
    for uid, role in ((OWNER, "horse_owner"), (ADMIN, "admin"), (RIDER, "rider")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": OWNER,
                          "primary_owner_id": OWNER})


def _task_event(db, event_id, occurred_at):
    db.task_events.insert_one({"id": event_id, "tenant_id": "default", "barn_id": BARN, "event_type": "task.completed",
                               "category": "feed", "subject_horse_ids": ["h_comet"], "occurred_at": occurred_at,
                               "actor_user_id": ADMIN, "payload_snapshot": {"title": "AM feed", "outcome": "done"}})


def _lifecycle(db, event_type, created_at, payload):
    db.horse_lifecycle_events.insert_one({"id": f"e-{event_type}", "horse_id": "h_comet", "barn_id": BARN,
                                          "event_type": event_type, "payload": payload, "actor_user_id": ADMIN,
                                          "created_at": created_at})


def _seed_identity(db):
    _lifecycle(db, "horse.correction_applied", "2026-10-20T15:00:00+00:00",
               {"updates": {"microchip_number": "985"}, "reason": "Registry paper checked", "previous": {"microchip_number": "123"}})
    _lifecycle(db, "horse.passport_recorded", "2026-10-21T15:00:00+00:00", {"passport_number": "P-123"})
    _lifecycle(db, "horse.merge_applied", "2026-10-22T15:00:00+00:00",
               {"source_horse_name": "Secret Twin", "reason": "Entered twice"})


def test_staff_and_the_owner_side_see_identity_events_at_their_own_level(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    staff = client.get(URL, headers=_headers(ADMIN, "admin"))
    assert staff.status_code == 200, staff.text
    by_type = {e["event_type"]: e for e in staff.json()["items"]}
    assert by_type["horse.correction_applied"]["payload_snapshot"] == {
        "title": "Identity corrected: microchip number", "notes": "Registry paper checked"}
    assert by_type["horse.correction_applied"]["actor_user_id"] == ADMIN
    assert by_type["horse.passport_recorded"]["payload_snapshot"]["title"] == "Passport recorded"
    assert by_type["horse.merge_applied"]["payload_snapshot"]["title"] == "A duplicate profile was merged into this horse"
    # Newest first, in the same list as task events.
    assert [e["event_type"] for e in staff.json()["items"]] == [
        "horse.merge_applied", "horse.passport_recorded", "horse.correction_applied"]

    owner = client.get(URL, headers=_headers(OWNER, "horse_owner")).json()["items"]
    assert [e["payload_snapshot"] for e in owner] == [
        {"title": "A duplicate profile was merged into this horse"}, {"title": "Passport recorded"},
        {"title": "Identity corrected: microchip number"}]
    text = str(owner)
    assert "Registry paper" not in text and "Secret Twin" not in text and "985" not in text and "P-123" not in text
    assert "actor_user_id" not in owner[0]


def test_a_rider_on_the_curated_view_does_not_get_identity_events(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    db.horses.update_one({"id": "h_comet"}, {"$set": {"lessee_user_ids": [RIDER]}})
    response = client.get(URL, headers=_headers(RIDER, "rider"))
    if response.status_code == 200:
        assert [e for e in response.json()["items"] if e["category"] == "identity"] == []
    else:
        assert response.status_code == 404


def test_date_filters_are_the_barns_days_inclusive(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)   # Denver: UTC-7 on 2 Nov 2026
    _task_event(db, "late-1st", "2026-11-02T06:30:00+00:00")     # 23:30 on the 1st at the barn
    _task_event(db, "early-2nd", "2026-11-02T07:30:00+00:00")    # 00:30 on the 2nd
    _task_event(db, "late-2nd", "2026-11-03T06:30:00+00:00")     # 23:30 on the 2nd
    _task_event(db, "early-3rd", "2026-11-03T07:30:00+00:00")    # 00:30 on the 3rd
    admin = _headers(ADMIN, "admin")

    def ids(query):
        response = client.get(f"{URL}?{query}", headers=admin)
        assert response.status_code == 200, response.text
        return [e["id"] for e in response.json()["items"]]

    assert ids("from=2026-11-02&to=2026-11-02") == ["late-2nd", "early-2nd"]
    assert ids("from=2026-11-03") == ["early-3rd"]
    assert ids("to=2026-11-01") == ["late-1st"]
    assert client.get(f"{URL}?from=soon", headers=admin).status_code == 422
    assert client.get(f"{URL}?from=2026-11-03&to=2026-11-02", headers=admin).status_code == 422


def test_a_filter_finds_identity_events_and_work_reported_before_its_entry(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    db.task_events.insert_one({"id": "late", "tenant_id": "default", "barn_id": BARN, "event_type": "task.completed",
                               "category": "feed", "subject_horse_ids": ["h_comet"], "occurred_at": "2026-10-25T15:00:00+00:00",
                               "actor_user_id": ADMIN, "payload_snapshot": {"title": "AM feed", "completed_at": "2026-10-20T14:00:00+00:00"}})
    items = client.get(f"{URL}?from=2026-10-20&to=2026-10-20", headers=_headers(ADMIN, "admin")).json()["items"]
    assert {e["id"] for e in items} == {"late", "identity-e-horse.correction_applied"}


def test_life_facts_join_on_the_day_they_assert_behind_their_switch(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.horse_life_facts.insert_many([
        {"id": "f-birth", "horse_id": "h_comet", "event": "birth", "source": "reported", "asserted_date": "2015-04-02",
         "recorded_at": "2026-10-01T15:00:00+00:00", "superseded_by": None, "note": "Breeder's word"},
        {"id": "f-ret", "horse_id": "h_comet", "event": "retirement", "source": "observed", "asserted_date": "2024",
         "recorded_at": "2026-10-02T15:00:00+00:00", "superseded_by": None}])
    admin = _headers(ADMIN, "admin")
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get(URL, headers=admin).json()["items"] == []
    monkeypatch.setenv(hlc_features.ENV_VAR, "lifecycle_facts")
    items = {e["id"]: e for e in client.get(URL, headers=admin).json()["items"]}
    birth, retired = items["identity-f-birth"], items["identity-f-ret"]
    assert birth["payload_snapshot"] == {"title": "Birth recorded, reported", "notes": "Breeder's word"}
    assert birth["happened_at"].startswith("2015-04-02")
    assert retired["payload_snapshot"]["title"] == "Retirement recorded (2024)"
    assert retired["happened_at"].startswith("2026-10-02")   # a year is said, never placed on a guessed day
    only = client.get(f"{URL}?from=2015-04-02&to=2015-04-02", headers=admin).json()["items"]
    assert [e["id"] for e in only] == ["identity-f-birth"]
