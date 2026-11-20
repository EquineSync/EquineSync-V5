"""A trainer's current, barn-scoped roster for one actual group date."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest

import test_lesson_group_openings as gt

db = gt.db
_dates_now = gt._dates_now


def roster(client, opening, *, day=None, user="trainer_g"):
    return client.get(f"/api/lesson-openings/{opening['id']}/roster", params={"date": day or gt.DAY3.isoformat()},
                      headers=gt.h(user))


def waiting(db, opening, entry_id, rider_id, sequence, **extra):
    db.lesson_group_waitlist.insert_one({"id": entry_id, "barn_id": gt.BARN, "opening_id": opening["id"],
        "date": gt.DAY3.isoformat(), "status": "waiting", "rider_id": rider_id, "sequence": sequence, **extra})


def test_editor_available_even_before_first_group_and_private_rows_survive_off_limit(client, db, monkeypatch):
    assert gt.ok(client.get("/api/lesson-openings", headers=gt.h("trainer_g")))["group_lessons_enabled"] is True
    template = gt.ok(gt.make_group(client))
    source = db.lesson_openings.find_one({"id": template["id"]}, {"_id": 0})
    db.lesson_openings.insert_many([{**source, "id": f"hidden-{i}", "create_request_id": f"hidden-{i}"}
                                    for i in range(500)])
    private = gt.ok(client.post("/api/lesson-openings", headers=gt.h("trainer_g"), json={
        "request_id": "private-editor-01", "weekday": 6, "start": "23:30", "duration_min": 30,
        "valid_from": gt.TODAY.isoformat(), "audience": {"kind": "all_riders"}}))
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    view = gt.ok(client.get("/api/lesson-openings", headers=gt.h("trainer_g")))
    assert "group_lessons_enabled" not in view
    assert [row["id"] for row in view["openings"]] == [private["id"]]


def test_roster_one_occurrence_effective_riders_fifo_and_minimum_disclosure(client, db):
    opening = gt.ok(gt.make_group(client))
    scope = {"group_opening_id": opening["id"], "group_date": gt.DAY3.isoformat()}
    gt.lesson(db, "sensitive-booking", "r_a", substitute_rider_id="r_b", rider_name="Unsafe stored name", **scope)
    gt.lesson(db, "wrong-week", "r_a", **{**scope, "group_date": (gt.DAY3 + timedelta(days=7)).isoformat()})
    gt.lesson(db, "other-opening", "r_a", **{**scope, "group_opening_id": "unrelated"})
    gt.lesson(db, "other-barn", "r_a", barn="different", **scope)
    gt.lesson(db, "cancelled", "r_a", cancelled=True, **scope)
    gt.lesson(db, "deleted", "r_a", deleted_at="then", **scope)
    waiting(db, opening, "later", "r_c", 22)
    waiting(db, opening, "first", "r_m", 2, enrolled_by_user_id="sensitive-guardian")
    waiting(db, opening, "withdrawn", "r_a", 1, status="withdrawn")
    waiting(db, opening, "settled", "r_a", 1, status="booked")
    waiting(db, opening, "different-tenant", "r_a", 1, barn_id="another")
    waiting(db, opening, "different-occurrence", "r_a", 1, date=(gt.DAY3 + timedelta(days=7)).isoformat())
    response = roster(client, opening)
    assert "no-store" in response.headers.get("cache-control", "")
    assert gt.ok(response) == {"opening_id": opening["id"], "date": gt.DAY3.isoformat(), "capacity": 2,
        "show_names": True, "booked_count": 1, "waitlist_count": 2, "booked": ["Bea B."], "waitlist": ["Tia T.", "Cal C."]}
    assert gt.ok(roster(client, opening, user="manager_g")) == response.json()


@pytest.mark.parametrize("user", ["trainer_x", "guardian_g", "minor_g", "rider_a"])
def test_roster_cannot_be_read_by_another_trainer_or_family(client, db, user):
    opening = gt.ok(gt.make_group(client))
    assert roster(client, opening, user=user).status_code == 403


@pytest.mark.parametrize("flags", ["lessons", "group_lessons", ""])
def test_roster_refuses_when_either_feature_is_off(client, db, monkeypatch, flags):
    opening = gt.ok(gt.make_group(client))
    monkeypatch.setenv("TRAINING_FEATURES", flags)
    assert roster(client, opening).status_code == 404


def test_roster_date_and_opening_must_match_but_booking_window_does_not_limit_staff(client, db):
    opening = gt.ok(gt.make_group(client, valid_to=gt.DAY3.isoformat(), notice_hours=24 * 20))
    assert gt.ok(roster(client, opening))["booked_count"] == 0
    for bad in ("bad", (gt.DAY3 + timedelta(days=1)).isoformat(), (gt.DAY3 + timedelta(days=7)).isoformat()):
        assert roster(client, opening, day=bad).status_code == 422
    for changes in ({"group": False}, {"status": "archived"}, {"barn_id": "another"}):
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": changes})
        assert roster(client, opening).status_code == 404
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": {"group": True, "status": "active", "barn_id": gt.BARN}})


def test_hiding_names_through_the_editor_returns_only_counts(client, db):
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    waiting(db, opening, "first", "r_m", 1)
    assert gt.ok(roster(client, opening))["booked"] == ["Ada A."]
    hidden = gt.ok(gt.patch(client, opening, show_names=False))
    for field in (False, None, "true"):
        db.lesson_openings.update_one({"id": opening["id"]}, {"$set": {"show_names": field}})
        view = gt.ok(roster(client, hidden))
        assert view == {"opening_id": opening["id"], "date": gt.DAY3.isoformat(), "show_names": False, "capacity": 2,
                        "booked_count": 1, "waitlist_count": 1, "booked": [], "waitlist": []}
    gt.ok(gt.patch(client, hidden, rid="show-roster-again", show_names=True))
    assert gt.ok(roster(client, hidden))["waitlist"] == ["Tia T."]


def test_visible_roster_uses_only_abbreviated_current_barn_rider_names(client, db):
    opening = gt.ok(gt.make_group(client))
    names = [("r_a", "  Zoë  Marie  O’Neill  "), ("r_b", "Morgan"), ("r_c", "McFarland, Frances"),
             ("r_m", "address@example.test")]
    for index, (rider, name) in enumerate(names):
        db.riders.update_one({"id": rider}, {"$set": {"full_name": name}})
        waiting(db, opening, f"wait-{index}", rider, index + 1)
    db.riders.insert_one({"id": "orphan", "barn_id": "different", "full_name": "Wrong Account"})
    waiting(db, opening, "removed", "orphan", 6)
    assert gt.ok(roster(client, opening))["waitlist"] == ["Zoë O.", "Morgan", "Rider", "Rider", "Rider"]


def test_hide_committed_while_roster_loads_suppresses_names_and_then_skips_name_reads(client, db, monkeypatch):
    from core import lesson_group_roster
    opening = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, opening))
    prepared, resume = Event(), Event()
    names = lesson_group_roster._roster_names

    async def after_fetch(*args):
        result = await names(*args)
        prepared.set()
        assert await asyncio.to_thread(resume.wait, 10)
        return result

    monkeypatch.setattr(lesson_group_roster, "_roster_names", after_fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(roster, client, opening)
        try:
            assert prepared.wait(10)
            gt.ok(gt.patch(client, opening, user="manager_g", show_names=False))
        finally:
            resume.set()
        result = gt.ok(pending.result(timeout=15))
    assert result["show_names"] is False and result["booked"] == [] and result["booked_count"] == 1

    async def forbidden(*args):
        pytest.fail("A hidden roster should only count bookings and waiting entries")

    monkeypatch.setattr(lesson_group_roster, "_roster_names", forbidden)
    assert gt.ok(roster(client, opening)) == result


@pytest.mark.parametrize("name,expected", [
    ("Jean-Luc L. D’Ambrose V", "Jean-Luc D."), ("Ada Amberly Jr.", "Ada A."),
    ("Aster Aman Jr..", "Rider"), ("contact@example.test", "Rider"), ("123-456-7890", "Rider"),
    ("   ", "Rider"), (None, "Rider"), ("Oona ßommer", "Oona S."),
])
def test_roster_name_never_falls_back_to_unsafe_text(name, expected):
    from core.lesson_group_roster import _short_name
    assert _short_name(name) == expected
