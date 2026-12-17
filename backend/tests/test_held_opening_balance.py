"""A trainer-wide blackout changes discovery while an existing family's bill and credits stay visible."""
from datetime import datetime, timedelta, timezone

from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
from .test_held_opening_edits import edit, hold, offers, publish, records
from .test_lesson_booking_requests import BARN, ask, db, decide, h, ok  # noqa: F401 (db fixture)


def test_blackout_on_another_weekday_preserves_the_booked_lesson_balance_and_credits(client, db):
    first_day = datetime.now(timezone.utc).date() + timedelta(days=4)
    booked_day = first_day + timedelta(days=1)
    payer = h("guardian_br")
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_br",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1,
    })
    # Established family obligations and entitlements, independent of the opening and booking.
    db.invoices.insert_one({"id": "family-bill", "barn_id": BARN, "owner_id": "guardian_br", "status": "open",
                            "total": 100, "due_date": booked_day.isoformat()})
    db.trainer_package_purchases.insert_one({
        "id": "family-package", "barn_id": BARN, "rider_id": "r_m", "trainer_user_id": "trainer_br",
        "purchased_by_user_id": "guardian_br", "package_name": "Ten lessons", "status": "active",
        "lesson_credits_total": 10, "lesson_credits_remaining": 7,
    })
    edited = publish(client, first_day, "publish-bounded", valid_to=(first_day + timedelta(weeks=4)).isoformat())
    edited = hold(client, edited, "r_a", first_day)
    other = publish(client, booked_day, "publish-next-weekday", audience={"kind": "riders", "rider_ids": ["r_m"]})
    request = ok(ask(client, other, booked_day, user="guardian_br", rider="r_m"))
    hold(client, other, "r_m", booked_day)
    receipt = ok(decide(client, request, decision="approve"))
    assert receipt["status"] == "approved" and receipt["lesson_id"]
    before = records(db)
    visible = offers(client, other, "guardian_br")
    assert [(row["date"], row["standing_for_rider_id"]) for row in visible[:1]] == [(booked_day.isoformat(), "r_m")]

    for stage, dates in [("before", []), ("add-blackout", [booked_day.isoformat()]), ("remove-blackout", [])]:
        if stage != "before":
            edited = ok(edit(client, edited, stage, blackout_dates=dates))
            assert edited["blackout_dates"] == dates
        assert offers(client, other, "guardian_br") == [row for row in visible if row["date"] not in dates]
        workspace = ok(client.get("/api/my-lessons", headers=payer))
        assert [(row["id"], row["rider_id"], row["status"]) for row in workspace["lessons"]] == [
            (receipt["lesson_id"], "r_m", "scheduled")]
        assert [(row["id"], row["rider_id"], row["total"], row["remaining"]) for row in workspace["allowances"]] == [
            ("package:family-package", "r_m", 10, 7)]
        bills = ok(client.get("/api/billing/my-invoices", headers=payer))
        assert [row["id"] for row in bills] == ["family-bill"]
        balance = bills[0]["financial_projection"]
        assert balance["state"] == "payable" and balance["remaining_service_amount_cents"] == 10_000
        assert balance["quote"]["buyer_price_cents"] == 10_500
        assert records(db) == before
