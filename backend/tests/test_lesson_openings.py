"""FF-15-R001: trainer-published lesson openings, standing commitments and Find a lesson time.

Real app and MongoDB. Dates are derived from today so the suite never goes stale.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_lo"
ROLES = {"trainer_lo": "trainer", "trainer_2": "trainer", "manager_lo": "barn_manager", "groom_lo": "groom",
         "rider_lo": "rider", "rider_b": "rider", "other_bm": "barn_manager"}
TODAY = datetime.now(timezone.utc).date()
DAY3 = TODAY + timedelta(days=3)          # the opening's weekday: three days out, well past 24h notice
WEEKDAY = DAY3.weekday()


@pytest.fixture(autouse=True)
def _dates_now():
    """Dates are read when each test starts, not at import: a long run can cross midnight (UTC)."""
    global TODAY, DAY3, WEEKDAY
    TODAY = datetime.now(timezone.utc).date()
    DAY3 = TODAY + timedelta(days=3)
    WEEKDAY = DAY3.weekday()


def h(user="trainer_lo"):
    barn = "barn_lo_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "LO", "status": "active", "timezone": "UTC"}, {"id": "barn_lo_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": f"Name {uid}", "role": role,
                            "barn_id": "barn_lo_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.student_profiles.insert_many([{"id": "s_a", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_lo"},
                                    {"id": "s_b", "barn_id": BARN, "minor_status": "adult", "linked_user_id": "rider_b"}])
    d.riders.insert_many([{"id": "r_a", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_a", "minor_status": "adult"},
                          {"id": "r_b", "barn_id": BARN, "full_name": "Bea", "student_profile_id": "s_b", "minor_status": "adult"},
                          {"id": "r_far", "barn_id": "barn_lo_other", "full_name": "Far", "minor_status": "adult"}])
    return d


def opening(client, rid="lo-open-1", user="trainer_lo", **extra):
    body = {"request_id": rid, "weekday": WEEKDAY, "start": "10:00", "duration_min": 45, "valid_from": TODAY.isoformat(),
            "audience": {"kind": "all_riders"}, "notice_hours": 24, "horizon_days": 28, **extra}
    return client.post("/api/lesson-openings", headers=h(user), json=body)


def find(client, user="rider_lo", days=21):
    return ok(client.get(f"/api/my-lessons/find-a-time?days={days}", headers=h(user)))


def dates(view, opening_id=None):
    return [t["date"] for t in view["times"] if opening_id in (None, t["opening_id"])]


def change(client, row, rid, user="trainer_lo", **body):
    return client.patch(f"/api/lesson-openings/{row['id']}", headers=h(user), json={"request_id": rid, "version": row["version"], **body})


def commit(client, row, rider="r_a", rid="lo-commit-1", starts=None, user="trainer_lo"):
    return client.post(f"/api/lesson-openings/{row['id']}/commitments", headers=h(user),
                       json={"request_id": rid, "rider_id": rider, "starts_on": (starts or TODAY).isoformat()})


def test_a_trainer_publishes_an_opening_once(client, db):
    made = ok(opening(client))
    assert made["trainer_user_id"] == "trainer_lo" and made["trainer_name"] == "Name trainer_lo" and made["commitments"] == []
    assert ok(opening(client))["id"] == made["id"]
    assert code(opening(client, start="11:00")) == "request_id_reused"


@pytest.mark.parametrize("bad", [{"start": "25:00"}, {"weekday": 7}, {"duration_min": 5}, {"valid_from": "soon"},
                                 {"audience": {"kind": "riders", "rider_ids": ["r_far"]}}, {"audience": {"kind": "everyone"}},
                                 {"valid_to": (TODAY - timedelta(days=1)).isoformat()}, {"notice_hours": -1}])
def test_bad_openings_are_refused(client, db, bad):
    assert opening(client, rid="lo-bad-1", **bad).status_code == 422


@pytest.mark.parametrize("user,extra,status", [("trainer_lo", {"trainer_user_id": "trainer_2"}, 403), ("groom_lo", {}, 403),
                                               ("rider_lo", {}, 403), ("manager_lo", {"trainer_user_id": "groom_lo"}, 422)])
def test_only_management_or_the_trainer_publish(client, db, user, extra, status):
    assert opening(client, rid="lo-who-1", user=user, **extra).status_code == status


def test_management_publishes_for_a_trainer(client, db):
    assert ok(opening(client, user="manager_lo", trainer_user_id="trainer_2"))["trainer_user_id"] == "trainer_2"


def test_a_family_finds_the_coming_times_for_their_riders(client, db):
    made = ok(opening(client))
    view = find(client)
    assert view["label"] == "Find a lesson time" and view["booking"] == "not_available"
    assert dates(view) == [(DAY3 + timedelta(weeks=n)).isoformat() for n in range(3)]
    assert view["times"][0]["for_rider_ids"] == ["r_a"] and view["times"][0]["standing_for_rider_id"] is None
    assert view["times"][0]["start_time"] == f"{DAY3.isoformat()}T10:00:00+00:00" and made["id"] == view["times"][0]["opening_id"]


def test_named_riders_only_see_openings_meant_for_them(client, db):
    ok(opening(client, audience={"kind": "riders", "rider_ids": ["r_b"]}))
    assert find(client)["times"] == [] and len(find(client, "rider_b")["times"]) == 3


def test_notice_and_horizon_bound_what_a_family_sees(client, db):
    ok(opening(client, notice_hours=24 * 4, horizon_days=11))
    # At any time of day: DAY3 (under 3.5 days out) is inside four days' notice; the week after (under 10.5 days)
    # is inside eleven days; the third week (over 16.5 days) is beyond the horizon.
    assert dates(find(client)) == [(DAY3 + timedelta(weeks=1)).isoformat()]


def test_a_lesson_already_on_the_trainers_schedule_takes_the_time(client, db):
    ok(opening(client))
    db.lessons.insert_many([
        {"id": "l_busy", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo", "start_time": f"{DAY3.isoformat()}T10:30:00+00:00",
         "duration_min": 30},
        {"id": "l_cancelled", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo",
         "start_time": f"{(DAY3 + timedelta(weeks=1)).isoformat()}T10:00:00+00:00", "cancelled": True},
        {"id": "l_other_trainer", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_2",
         "start_time": f"{(DAY3 + timedelta(weeks=2)).isoformat()}T10:00:00+00:00"}])
    assert dates(find(client)) == [(DAY3 + timedelta(weeks=n)).isoformat() for n in (1, 2)]
    assert "l_busy" not in str(find(client)) and "r_b" not in str(find(client))


def test_a_standing_commitment_holds_the_time_for_its_rider_only(client, db):
    made = ok(opening(client))
    held = ok(commit(client, made))
    assert [c["rider_id"] for c in held["commitments"]] == ["r_a"]
    mine = find(client)
    assert {t["standing_for_rider_id"] for t in mine["times"]} == {"r_a"} and len(mine["times"]) == 3
    assert find(client, "rider_b")["times"] == []  # another family never sees a held time, nor whose it is
    assert code(commit(client, made, rider="r_b", rid="lo-commit-2")) == "opening_taken"


def test_changing_notice_or_horizon_never_cancels_a_standing_time(client, db):
    made = ok(commit(client, ok(opening(client))))
    changed = ok(change(client, made, "lo-chg-1", notice_hours=24 * 30, horizon_days=1))
    assert changed["notice_hours"] == 720 and [c["rider_id"] for c in changed["commitments"]] == ["r_a"]
    assert len(find(client)["times"]) == 3  # still held weekly, though new families would see nothing


@pytest.mark.parametrize("edit,end_on_last_day", [
    ({"horizon_days": 21}, False),
    ({"notice_hours": 36}, False),
    ({"horizon_days": 21, "notice_hours": 36}, False),
    ({"horizon_days": 21, "notice_hours": 36}, True),
], ids=["horizon", "notice", "both", "hold-ended-on-last-day"])
def test_offer_window_can_change_on_a_held_opening_with_a_last_day(client, db, edit, end_on_last_day):
    last_day = DAY3 + timedelta(weeks=4)
    held = ok(commit(client, ok(opening(client, valid_to=last_day.isoformat()))))
    if end_on_last_day:
        held = ok(end(client, held["commitments"][0], last_day))
    commitment = db.lesson_standing_commitments.find_one({"opening_id": held["id"]})
    assert commitment["ends_on"] == (last_day.isoformat() if end_on_last_day else None)

    ok(change(client, held, "lo-offer-window", **edit))

    saved, = ok(client.get("/api/lesson-openings", headers=h()))["openings"]
    assert saved["horizon_days"] == edit.get("horizon_days", 28)
    assert saved["notice_hours"] == edit.get("notice_hours", 24)
    assert saved["valid_to"] == last_day.isoformat()
    assert saved["commitments"] == held["commitments"]
    assert db.lesson_standing_commitments.find_one({"opening_id": held["id"]}) == commitment


# Built when the test runs (not at collection), so a run that crosses midnight still asks for a real change.
@pytest.mark.parametrize("body", [lambda: {"weekday": (WEEKDAY + 1) % 7}, lambda: {"start": "11:00"}, lambda: {"duration_min": 60},
                                  lambda: {"status": "archived"}, lambda: {"audience": {"kind": "riders", "rider_ids": ["r_b"]}},
                                  lambda: {"valid_to": (TODAY + timedelta(weeks=8)).isoformat()},
                                  lambda: {"valid_from": (TODAY + timedelta(days=2)).isoformat()},
                                  lambda: {"valid_to": (DAY3 + timedelta(weeks=1)).isoformat(), "horizon_days": 21}],
                         ids=["day", "time", "length", "archive", "audience", "last-day", "first-day", "last-day-and-horizon"])
@pytest.mark.parametrize("has_last_day", [False, True], ids=["no-last-day", "with-last-day"])
def test_what_a_commitment_relies_on_cannot_change_under_it(client, db, body, has_last_day):
    last_day = (DAY3 + timedelta(weeks=4)).isoformat() if has_last_day else None
    made = ok(commit(client, ok(opening(client, valid_to=last_day)), starts=TODAY + timedelta(days=1)))
    response = change(client, made, "lo-chg-2", **body())
    assert response.status_code == 409 and code(response) == "opening_has_commitments"


def test_moving_the_start_date_earlier_is_harmless_and_allowed(client, db):
    made = ok(commit(client, ok(opening(client, valid_from=(TODAY + timedelta(days=1)).isoformat())), starts=TODAY + timedelta(days=1)))
    assert ok(change(client, made, "lo-chg-early", valid_from=TODAY.isoformat()))["valid_from"] == TODAY.isoformat()


def test_a_commitment_moves_the_openings_version_so_a_stale_edit_is_refused(client, db):
    made = ok(opening(client))
    ok(commit(client, made))
    assert code(change(client, made, "lo-chg-stale", notice_hours=6)) == "opening_changed"


def end(client, commitment, ends_on, rid="lo-end-1", user="trainer_lo"):
    return client.post(f"/api/lesson-standing-commitments/{commitment['id']}/end", headers=h(user),
                       json={"request_id": rid, "version": commitment["version"], "ends_on": ends_on.isoformat()})


def test_ending_a_commitment_frees_only_the_weeks_after_its_end(client, db):
    made = ok(commit(client, ok(opening(client))))
    ended = ok(end(client, made["commitments"][0], DAY3))
    assert [(c["status"], c["ends_on"]) for c in ended["commitments"]] == [("ended", DAY3.isoformat())]  # it still holds DAY3
    assert dates(find(client, "rider_b")) == [(DAY3 + timedelta(weeks=n)).isoformat() for n in (1, 2)]
    assert [t["standing_for_rider_id"] for t in find(client)["times"]][0] == "r_a"
    # While a held week remains, nobody else takes it and the day, time and length stay put.
    assert code(commit(client, ended, rider="r_b", rid="lo-commit-b1", starts=DAY3)) == "opening_taken"
    assert code(change(client, ended, "lo-chg-3", duration_min=60)) == "opening_has_commitments"
    later = ok(commit(client, ended, rider="r_b", rid="lo-commit-b2", starts=DAY3 + timedelta(days=1)))
    assert [c["rider_id"] for c in later["commitments"]] == ["r_a", "r_b"]


def test_a_future_end_never_lets_a_second_rider_double_hold(client, db):
    made = ok(commit(client, ok(opening(client))))
    ended = ok(end(client, made["commitments"][0], DAY3 + timedelta(weeks=2)))
    assert code(commit(client, ended, rider="r_b", rid="lo-commit-b3", starts=TODAY)) == "opening_taken"


def test_stale_versions_and_other_keepers_are_refused(client, db):
    made = ok(opening(client))
    ok(change(client, made, "lo-chg-4", notice_hours=12))
    assert code(change(client, made, "lo-chg-5", notice_hours=6)) == "opening_changed"
    current = {**made, "version": 2}
    assert change(client, current, "lo-chg-6", user="trainer_2", notice_hours=6).status_code == 403
    assert change(client, current, "lo-chg-7", user="other_bm", notice_hours=6).status_code == 404
    assert ok(change(client, current, "lo-chg-8", user="manager_lo", notice_hours=6))["notice_hours"] == 6


def test_valid_dates_bound_the_occurrences(client, db):
    ok(opening(client, valid_from=(DAY3 + timedelta(days=1)).isoformat(), valid_to=(DAY3 + timedelta(weeks=1)).isoformat()))
    assert dates(find(client)) == [(DAY3 + timedelta(weeks=1)).isoformat()]


def test_staff_list_their_openings_and_the_switch_hides_everything(client, db, monkeypatch):
    mine = ok(opening(client))
    ok(opening(client, rid="lo-open-2", user="manager_lo", trainer_user_id="trainer_2"))
    assert [o["id"] for o in ok(client.get("/api/lesson-openings", headers=h()))["openings"]] == [mine["id"]]
    assert len(ok(client.get("/api/lesson-openings", headers=h("manager_lo")))["openings"]) == 2
    monkeypatch.delenv("TRAINING_FEATURES")
    assert client.get("/api/my-lessons/find-a-time", headers=h("rider_lo")).status_code == 404
    assert opening(client, rid="lo-open-3").status_code == 404


def test_a_barn_local_start_uses_the_barns_zone(client, db):
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    ok(opening(client))
    first = find(client)["times"][0]
    assert first["start_time"].startswith(f"{DAY3.isoformat()}T10:00:00-0") and find(client)["barn_timezone"] == "America/Chicago"


def test_a_commitment_needs_a_rider_in_the_audience_and_the_opening_dates(client, db):
    made = ok(opening(client, audience={"kind": "riders", "rider_ids": ["r_b"]}, valid_to=(TODAY + timedelta(weeks=4)).isoformat()))
    assert commit(client, made, rider="r_a").status_code == 422
    assert commit(client, made, rider="r_b", rid="lo-c-far", starts=TODAY + timedelta(weeks=5)).status_code == 422
    assert commit(client, made, rider="r_far", rid="lo-c-foreign").status_code == 422



@pytest.mark.parametrize("user,status", [("trainer_2", 403), ("groom_lo", 403), ("rider_lo", 403), ("other_bm", 404)])
def test_only_the_keepers_commit_or_end(client, db, user, status):
    made = ok(opening(client))
    assert commit(client, made, rid="lo-c-who", user=user).status_code == status
    held = ok(commit(client, made))
    assert end(client, held["commitments"][0], DAY3, rid="lo-end-who", user=user).status_code == status


def test_replays_with_a_different_body_are_refused(client, db):
    made = ok(opening(client))
    ok(commit(client, made))
    assert code(commit(client, made, rider="r_b")) == "request_id_reused"
    assert commit(client, made).status_code == 200  # the exact replay


def test_lesson_times_in_every_stored_form_take_the_trainers_time(client, db):
    ok(opening(client))
    weeks = [(DAY3 + timedelta(weeks=n)).isoformat() for n in range(3)]
    db.lessons.insert_many([
        {"id": "l_naive", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo", "start_time": f"{weeks[0]}T10:15"},
        {"id": "l_z", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_2", "substitute_trainer_id": "trainer_lo",
         "start_time": f"{weeks[1]}T10:00:00.000Z", "duration_min": 30},
        {"id": "l_bad", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo", "start_time": f"{weeks[2]}Tlater"}])
    assert find(client)["times"] == []


def test_a_lesson_cancelled_by_status_leaves_the_time_free(client, db):
    ok(opening(client))
    db.lessons.insert_one({"id": "l_st", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo",
                           "start_time": f"{DAY3.isoformat()}T10:00:00+00:00", "status": "cancelled"})
    assert DAY3.isoformat() in dates(find(client))


def test_archived_openings_and_departed_trainers_leave_find(client, db):
    made = ok(opening(client))
    ok(opening(client, rid="lo-open-2", user="manager_lo", trainer_user_id="trainer_2"))
    db.users.update_one({"id": "trainer_2"}, {"$set": {"account_status": "disabled"}})
    assert {t["opening_id"] for t in find(client)["times"]} == {made["id"]}
    ok(change(client, made, "lo-arch", status="archived"))
    assert find(client)["times"] == []


def test_unknown_fields_and_past_starts_are_refused(client, db):
    made = ok(opening(client, valid_from=(TODAY - timedelta(weeks=2)).isoformat()))  # so only "in the past" can refuse
    assert change(client, made, "lo-chg-x", trainer_user_id="trainer_2").status_code == 422
    assert commit(client, made, rid="lo-c-past", starts=TODAY - timedelta(days=1)).status_code == 422


def test_a_dst_change_moves_the_instant_not_the_wall_time(client, db, monkeypatch):
    from core import lesson_openings
    monkeypatch.setattr(lesson_openings, "_now", lambda: datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc))
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    ok(opening(client, weekday=5, valid_from="2026-10-27"))  # Saturdays: 31 Oct is CDT, 7 Nov is CST
    times = {t["date"]: t["start_time"] for t in find(client)["times"]}
    assert times["2026-10-31"] == "2026-10-31T10:00:00-05:00" and times["2026-11-07"] == "2026-11-07T10:00:00-06:00"



def test_an_overlap_across_midnight_is_still_seen(client, db):
    ok(opening(client, start="23:30", duration_min=60))
    nxt = (DAY3 + timedelta(days=1)).isoformat()
    db.lessons.insert_one({"id": "l_midnight", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo",
                           "start_time": f"{nxt}T00:15:00+00:00", "duration_min": 30})
    assert DAY3.isoformat() not in dates(find(client))


def test_a_lesson_from_the_evening_before_still_blocks_an_early_opening(client, db):
    ok(opening(client, start="00:30", duration_min=45))
    before = (DAY3 - timedelta(days=1)).isoformat()
    db.lessons.insert_one({"id": "l_late", "barn_id": BARN, "rider_id": "r_b", "trainer_id": "trainer_lo",
                           "start_time": f"{before}T23:45:00+00:00", "duration_min": 60})
    assert DAY3.isoformat() not in dates(find(client))
