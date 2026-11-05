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


def test_a_lessee_reads_the_work_but_not_identity_events(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    _task_event(db, "fed", "2026-10-23T15:00:00+00:00")
    db.horses.update_one({"id": "h_comet"}, {"$set": {"lessee_user_ids": [RIDER]}})
    db.horse_access_grants.insert_one({"id": "g1", "horse_id": "h_comet", "barn_id": BARN, "grant_type": "lessee",
                                       "grantee_user_id": RIDER, "status": "active"})
    response = client.get(URL, headers=_headers(RIDER, "rider"))
    assert response.status_code == 200, response.text
    assert [e["id"] for e in response.json()["items"]] == ["fed"]   # the lease was read: the work is there


def test_staff_on_the_owner_view_get_titles_alone(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    items = client.get(f"{URL}?owner_view=true", headers=_headers(ADMIN, "admin")).json()["items"]
    assert len(items) == 3
    assert "Registry paper" not in str(items) and "actor_user_id" not in items[0]


def test_another_barns_admin_gets_none_of_this_horses_events(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _seed_identity(db)
    db.horse_life_facts.insert_one({"id": "f-birth", "horse_id": "h_comet", "barn_id": BARN, "event": "birth",
                                    "asserted_date": "2015-04-02", "recorded_at": "2026-10-01T15:00:00+00:00"})
    monkeypatch.setenv(hlc_features.ENV_VAR, "lifecycle_facts")
    db.barns.insert_one({"id": "barn_other", "name": "Other", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({"id": "other_admin", "email": "other_admin@example.test", "full_name": "Other", "role": "admin",
                         "barn_id": "barn_other", "email_verified": True, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    headers = {"Authorization": f"Bearer {create_token('other_admin', 'admin', 'barn_other')}"}
    for query in ("", "?owner_view=true"):
        response = client.get(f"{URL}{query}", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
    # And a row recorded while the horse was at another barn stays with that barn.
    db.horse_lifecycle_events.insert_one({"id": "elsewhere", "horse_id": "h_comet", "barn_id": "barn_other",
                                          "event_type": "horse.correction_recorded", "payload": {"reason": "Theirs"},
                                          "created_at": "2026-10-24T15:00:00+00:00"})
    assert "Theirs" not in client.get(URL, headers=_headers(ADMIN, "admin")).text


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


def test_the_clock_change_day_is_the_barns_whole_day(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)   # Denver went back an hour on 1 Nov 2026: that barn day runs 06:00Z to 07:00Z the next day, 25 hours
    for event_id, at in (("before", "2026-11-01T05:30:00+00:00"), ("first", "2026-11-01T06:30:00+00:00"),
                         ("last", "2026-11-02T06:30:00+00:00"), ("after", "2026-11-02T07:30:00+00:00")):
        _task_event(db, event_id, at)
    items = client.get(f"{URL}?from=2026-11-01&to=2026-11-01", headers=_headers(ADMIN, "admin")).json()["items"]
    assert [e["id"] for e in items] == ["last", "first"]


def test_the_response_names_the_barns_zone_for_staff_and_the_owner_side(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    for headers in (_headers(ADMIN, "admin"), _headers(OWNER, "horse_owner")):
        assert client.get(URL, headers=headers).json()["barn_timezone"] == "America/Denver"


def test_a_date_at_the_calendars_edge_is_refused(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    assert client.get(f"{URL}?to=9999-12-31", headers=_headers(ADMIN, "admin")).status_code == 422


def test_a_filter_on_a_busy_horse_finds_the_days_asked_for_and_says_when_there_are_more(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    # Sixty a day for three weeks after the day asked for: far more than the page's limit, inside the entry window.
    db.task_events.insert_many([
        {"id": f"busy-{day}-{n}", "tenant_id": "default", "barn_id": BARN, "event_type": "task.completed", "category": "feed",
         "subject_horse_ids": ["h_comet"], "occurred_at": f"2026-10-{day:02d}T{n % 24:02d}:{n % 60:02d}:00+00:00",
         "actor_user_id": ADMIN, "payload_snapshot": {"title": "AM feed", "outcome": "done"}}
        for day in range(3, 24) for n in range(60)])
    _task_event(db, "asked-for", "2026-10-01T15:00:00+00:00")
    admin = _headers(ADMIN, "admin")
    body = client.get(f"{URL}?limit=60&from=2026-10-01&to=2026-10-01", headers=admin).json()
    assert [e["id"] for e in body["items"]] == ["asked-for"]
    assert "more" not in body
    wide = client.get(f"{URL}?limit=60&from=2026-10-01&to=2026-10-23", headers=admin).json()
    assert len(wide["items"]) == 500 and wide["more"] is True
    assert "more" not in client.get(f"{URL}?limit=60", headers=admin).json()


def test_a_read_that_stopped_short_says_there_is_more(client, isolated_app_database, monkeypatch):
    import task_engine
    db = isolated_app_database
    _seed(db)
    for n in range(3):
        _task_event(db, f"e{n}", f"2026-10-0{n + 2}T18:00:00+00:00")
    monkeypatch.setattr(task_engine, "FILTERED_READ_LIMIT", 3)
    # The read filled up, so what lies past it is unknown, even though every row read fits the page.
    body = client.get(f"{URL}?from=2026-10-02&to=2026-10-04", headers=_headers(ADMIN, "admin")).json()
    assert len(body["items"]) == 3 and body["more"] is True
    monkeypatch.setattr(task_engine, "FILTERED_READ_LIMIT", 4)
    assert "more" not in client.get(f"{URL}?from=2026-10-02&to=2026-10-04", headers=_headers(ADMIN, "admin")).json()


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
        {"id": "f-birth", "request_id": "f-birth", "horse_id": "h_comet", "barn_id": BARN, "event": "birth", "source": "reported", "asserted_date": "2015-04-02",
         "recorded_at": "2026-10-01T15:00:00+00:00", "superseded_by": None, "note": "Breeder's word"},
        {"id": "f-ret", "request_id": "f-ret", "horse_id": "h_comet", "barn_id": BARN, "event": "retirement", "source": "observed", "asserted_date": "2024",
         "recorded_at": "2026-10-02T15:00:00+00:00", "superseded_by": None}])
    admin = _headers(ADMIN, "admin")
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get(URL, headers=admin).json()["items"] == []
    monkeypatch.setenv(hlc_features.ENV_VAR, "lifecycle_facts")
    items = {e["id"]: e for e in client.get(URL, headers=admin).json()["items"]}
    birth, retired = items["identity-f-birth"], items["identity-f-ret"]
    assert birth["payload_snapshot"] == {"title": "Birth recorded, reported", "notes": "Breeder's word"}
    assert birth["happened_at"].startswith("2015-04-02") and birth["asserted_date"] == "2015-04-02"
    assert retired["payload_snapshot"]["title"] == "Retirement recorded (2024)"
    assert retired["happened_at"].startswith("2026-10-02")   # a year is said, never placed on a guessed day
    only = client.get(f"{URL}?from=2015-04-02&to=2015-04-02", headers=admin).json()["items"]
    assert [e["id"] for e in only] == ["identity-f-birth"]
    # A life fact follows the horse: one recorded at its last barn still shows here.
    db.horse_life_facts.insert_one({"id": "f-found", "horse_id": "h_comet", "barn_id": "barn_before", "event": "found",
                                    "source": "observed", "asserted_date": "2025-06-01",
                                    "recorded_at": "2026-10-03T15:00:00+00:00", "superseded_by": None})
    assert "identity-f-found" in {e["id"] for e in client.get(URL, headers=admin).json()["items"]}
