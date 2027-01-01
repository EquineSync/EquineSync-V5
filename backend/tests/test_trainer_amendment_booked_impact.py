from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .test_lesson_booking_requests import BARN, book, db, h, ok
from .test_trainer_billing_authority import terms
from .test_trainer_proposal_withdrawal import ROOT, TRAINER, workspace


def test_guardian_reads_only_eligible_bookings_and_loses_count_with_lesson_access(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,agreement_changes,allowance_counting")
    guardian = "guardian_br"
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Chicago"}})
    link = {"id": "gl", "barn_id": BARN, "guardian_user_id": guardian, "student_profile_id": "s_m"}
    assert db.guardian_links.update_one(link, {"$addToSet": {"authority_scopes": "BILLING_PAYMENT"}}).matched_count == 1

    today = date.today()
    start = date(today.year + 1, 7, 1)
    end = start + timedelta(days=30)
    common = {"payer_user_id": guardian, "beneficiary": {"kind": "rider", "id": "r_m"}, "allowance_period": "monthly"}
    first = ok(client.post(ROOT, headers=h(TRAINER), json=terms(
        **common, effective_from=today.isoformat(), effective_through=(start - timedelta(days=1)).isoformat())))
    ok(client.post(f"{ROOT}/agreements/{first['agreement_id']}/respond", headers=h(guardian),
                   json={"version": 1, "accept": True, "confirmed": True}))
    ok(client.post(ROOT, headers=h(TRAINER), json=terms(
        **common, request_id="booked-impact-amendment", agreement_id=first["agreement_id"],
        program_id=first["program_id"], effective_from=start.isoformat(), effective_through=end.isoformat(),
        allowance_count=4)))

    midnight = datetime.combine(start, time.min, ZoneInfo("America/Chicago")).astimezone(timezone.utc)
    before = (midnight - timedelta(minutes=1)).isoformat()
    eligible = midnight.isoformat()
    after = (midnight + timedelta(days=31)).isoformat()
    for key, when in (("eligible", eligible), ("too-early", before), ("past-end", after), ("cancelled", eligible)):
        book(db, key, rider="r_m", start=when)
    db.lessons.update_one({"id": "cancelled"}, {"$set": {"cancelled": True}})
    book(db, "other-trainer", rider="r_m", trainer="trainer_2", start=eligible)
    book(db, "other-rider", rider="r_b", start=eligible)

    def review():
        row, = workspace(client, guardian)
        assert row["id"] == first["agreement_id"]
        comparison = row["amendment_comparison"]
        assert (comparison["current"]["version"], comparison["proposed"]["version"]) == (1, 2)
        return comparison

    def visible_lesson_ids():
        return {row["id"] for row in ok(client.get("/api/my-lessons", headers=h(guardian)))["lessons"]}

    assert "eligible" in visible_lesson_ids()
    initial = review()
    assert initial["booked_lesson_count"] == 1
    lesson = {"id": "eligible", "barn_id": BARN}
    db.lessons.update_one(lesson, {"$set": {"start_time": after}})
    assert review()["booked_lesson_count"] == 0
    db.lessons.update_one(lesson, {"$set": {"start_time": eligible}})
    assert db.guardian_links.update_one(link, {"$pull": {"authority_scopes": "LESSON_PARTICIPATION"}}).modified_count == 1
    assert "eligible" not in visible_lesson_ids()
    restricted = review()
    assert "booked_lesson_count" not in restricted
    for side in ("current", "proposed"):
        assert restricted[side] == initial[side]
