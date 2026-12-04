"""Ordinary trainer edits with real standing commitments, approval and family discovery."""
from datetime import datetime, timedelta, timezone

import pytest

from .test_lesson_booking_requests import BARN, ask, code, db, decide, h, ok  # noqa: F401 (db fixture)


def publish(client, day, request_id, **terms):
    return ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
        "request_id": request_id, "weekday": day.weekday(), "start": "10:00", "duration_min": 45,
        "valid_from": (day - timedelta(days=1)).isoformat(), "horizon_days": 28,
        "notice_hours": 24, "audience": {"kind": "riders", "rider_ids": ["r_a", "r_b"]}, **terms,
    }))


def hold(client, opening, rider, day):
    return ok(client.post(f"/api/lesson-openings/{opening['id']}/commitments", headers=h("trainer_br"),
                          json={"request_id": f"hold-{opening['id']}-{rider}", "rider_id": rider,
                                "starts_on": day.isoformat()}))


def edit(client, opening, request_id, **terms):
    return client.patch(f"/api/lesson-openings/{opening['id']}", headers=h("trainer_br"),
                        json={"version": opening["version"], "request_id": request_id, **terms})


def saved(client, opening):
    rows = ok(client.get("/api/lesson-openings", headers=h("trainer_br")))["openings"]
    return next(row for row in rows if row["id"] == opening["id"])


def offers(client, opening, user):
    rows = ok(client.get("/api/my-lessons/find-a-time?days=24", headers=h(user)))["times"]
    return [row for row in rows if row["opening_id"] == opening["id"]]


def records(db):
    # Full persisted rows include the booking decision receipt, lesson and any financial effects.
    collections = ("lesson_standing_commitments", "lesson_booking_requests", "lessons",
                   "invoices", "trainer_package_purchases", "lesson_group_join_receipts")
    return {name: list(db[name].find({"barn_id": BARN}).sort("_id", 1)) for name in collections}


@pytest.mark.parametrize("bounded", [False, True], ids=["no-last-day", "with-last-day"])
@pytest.mark.parametrize("change", ["earlier-start", "wider-audience", "same-end-and-earlier-start",
                                    "blackout-round-trip", "blackout-removal"])
def test_edit_preserves_both_holders_the_booked_week_and_its_receipt(client, db, bounded, change):
    day = datetime.now(timezone.utc).date() + timedelta(days=4)
    second = day + timedelta(weeks=1)
    safe = (day + timedelta(days=1)).isoformat()  # neither an occurrence nor another trainer engagement
    retained = (day + timedelta(weeks=2)).isoformat()
    # In the blackout cases a date already excluded from discovery stays excluded. Only the delta matters.
    blackouts = [retained] if change.startswith("blackout") else []
    if change == "blackout-removal":
        blackouts = sorted([safe, retained])
    last = (day + timedelta(weeks=4)).isoformat() if bounded else None
    opening = publish(client, day, "publish-held-edit", valid_to=last, blackout_dates=blackouts)
    requested = ok(ask(client, opening, day))
    first, = hold(client, opening, "r_a", day)["commitments"]
    ok(client.post(f"/api/lesson-standing-commitments/{first['id']}/end", headers=h("trainer_br"),
                   json={"request_id": "end-first-hold", "version": first["version"], "ends_on": day.isoformat()}))
    held = hold(client, opening, "r_b", second)
    assert {(c["rider_id"], c["ends_on"]) for c in held["commitments"]} == {("r_a", day.isoformat()), ("r_b", None)}
    approval = {"decision": "approve", "lesson": {"focus": "Synthetic flatwork"}}
    receipt = ok(decide(client, requested, **approval))
    assert receipt["status"] == "approved" and receipt["lesson_id"]
    before = records(db)
    lesson, = before["lessons"]
    assert (lesson["id"], lesson["rider_id"], lesson["start_time"]) == (receipt["lesson_id"], "r_a", requested["start_time"])
    assert not before["invoices"] and not before["trainer_package_purchases"]
    users = ("rider_br", "rider_b", "guardian_br")
    visible = {user: offers(client, opening, user) for user in users}
    assert [(row["date"], row["for_rider_ids"]) for row in visible["rider_br"]] == [(day.isoformat(), ["r_a"])]
    assert visible["rider_b"][0]["date"] == second.isoformat()
    assert all(row["standing_for_rider_id"] == "r_b" and row["for_rider_ids"] == ["r_b"] for row in visible["rider_b"])
    assert visible["guardian_br"] == []

    earlier = (day - timedelta(days=2)).isoformat()
    edits = {
        "earlier-start": [{"valid_from": earlier}],
        "wider-audience": [{"audience": {"kind": "all_riders"}}],
        "same-end-and-earlier-start": [{"valid_to": last, "valid_from": earlier}],
        "blackout-round-trip": [{"blackout_dates": sorted([safe, retained])}, {"blackout_dates": [retained]}],
        "blackout-removal": [{"blackout_dates": [retained]}],
    }
    current = saved(client, opening)
    for index, terms in enumerate(edits[change]):
        response = edit(client, current, f"held-edit-{index}", **terms)
        assert response.status_code == 200, response.text
        stored = saved(client, opening)
        assert stored == response.json() and stored["version"] == current["version"] + 1
        assert all(stored[key] == value for key, value in terms.items())
        assert stored["valid_to"] == last and stored["commitments"] == held["commitments"]
        assert {user: offers(client, opening, user) for user in users} == visible
        assert records(db) == before
        current = stored
    assert ok(decide(client, requested, **approval))["lesson_id"] == receipt["lesson_id"]
    assert records(db) == before


@pytest.mark.parametrize("bounded", [False, True], ids=["no-last-day", "with-last-day"])
def test_resubmitting_only_the_same_last_day_is_no_change(client, db, bounded):
    day = datetime.now(timezone.utc).date() + timedelta(days=4)
    last = (day + timedelta(weeks=4)).isoformat() if bounded else None
    held = hold(client, publish(client, day, "publish-same-end", valid_to=last), "r_a", day)
    response = edit(client, held, "same-end-only", valid_to=last)
    assert response.status_code == 409 and code(response) == "no_change", response.text
    assert saved(client, held) == held


@pytest.mark.parametrize("bounded", [False, True], ids=["no-last-day", "with-last-day"])
def test_blackout_hides_and_restores_held_times_across_the_trainers_openings(client, db, bounded):
    day = datetime.now(timezone.utc).date() + timedelta(days=4)
    date_key = day.isoformat()
    last = (day + timedelta(weeks=4)).isoformat() if bounded else None
    opening = publish(client, day, "publish-booked-opening", valid_to=last)
    other = publish(client, day, "publish-afternoon-opening", start="14:00")
    requested = ok(ask(client, opening, day))
    pending = ok(ask(client, other, day, rider="r_b", user="rider_b", rid="request-afternoon"))
    held = hold(client, opening, "r_a", day)
    hold(client, other, "r_b", day)
    approval = {"decision": "approve", "lesson": {"focus": "Synthetic flatwork"}}
    receipt = ok(decide(client, requested, **approval))
    booked_id = receipt["lesson_id"]
    assert receipt["status"] == "approved" and booked_id
    booked = ok(client.get("/api/my-lessons", headers=h()))["lessons"]
    assert [(row["id"], row["rider_id"]) for row in booked] == [(booked_id, "r_a")]
    before = records(db)
    assert {(row["id"], row["status"]) for row in before["lesson_booking_requests"]} == {
        (requested["id"], "approved"), (pending["id"], "pending")}
    assert not before["invoices"] and not before["trainer_package_purchases"]
    families = [(opening, "rider_br", "r_a"), (other, "rider_b", "r_b")]
    visible = {user: offers(client, target, user) for target, user, _ in families}
    for _, user, rider in families:
        assert [(row["standing_for_rider_id"], row["for_rider_ids"]) for row in visible[user]
                if row["date"] == date_key] == [(rider, [rider])]
        assert (day + timedelta(weeks=1)).isoformat() in [row["date"] for row in visible[user]]

    # A genuinely different finite end remains protected, alone and together with the blackout.
    shorter = (day + timedelta(weeks=2)).isoformat()
    for request_id, extra in [("change-last-day", {}), ("change-last-day-and-blackout", {"blackout_dates": [date_key]})]:
        refused = edit(client, held, request_id, valid_to=shorter, **extra)
        assert refused.status_code == 409 and code(refused) == "opening_has_commitments", refused.text
        assert saved(client, opening) == held

    current = held
    for request_id, dates in [("blackout-held-date", [date_key]), ("restore-held-date", [])]:
        response = edit(client, current, request_id, blackout_dates=dates)
        assert response.status_code == 200, response.text
        current = saved(client, opening)
        assert current["blackout_dates"] == dates and current["valid_to"] == last
        assert saved(client, other)["blackout_dates"] == []
        for target, user, _ in families:
            expected = [row for row in visible[user] if row["date"] not in dates]
            assert offers(client, target, user) == expected
        if dates:
            refused = decide(client, pending, rid="try-pending-during-blackout", **approval)
            assert refused.status_code == 409 and code(refused) == "blackout", refused.text
        assert ok(client.get("/api/my-lessons", headers=h()))["lessons"] == booked
        assert ok(decide(client, requested, **approval))["lesson_id"] == booked_id
        assert records(db) == before
