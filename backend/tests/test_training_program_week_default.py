"""A horse-week request without a query date uses the authorized barn's clock."""
from datetime import datetime, timezone

import pytest

from core import training_programs as tp
from core.auth import create_token
from tests.test_training_program_week_readers import (
    BARN, FRI, MON, OTHER_BARN, SUN, clock, db, enrollment, h, log, ok, on, person,
)

PATH = "/api/horses/h1/training-week"
LOCAL_SUNDAY = datetime(2026, 11, 9, 5, 59, tzinfo=timezone.utc)
LOCAL_MONDAY = datetime(2026, 11, 9, 6, 0, tzinfo=timezone.utc)


def test_omitted_week_uses_one_barn_instant_for_monday_and_guest_assignment(client, db, clock, person, monkeypatch):
    db.barns.update_one({"id": OTHER_BARN}, {"$set": {"timezone": "UTC"}})
    person("guest", "trainer", barn_id=OTHER_BARN)
    db.account_memberships.insert_one({
        "id": "guest-membership", "user_id": "guest", "barn_id": BARN, "account_type": "facility",
        "role": "trainer", "role_status": "active", "membership_status": "active",
    })
    enrollment(client, trainer="guest", start=FRI, end=SUN)
    db.training.insert_many([
        log("outside-assignment", day=MON, trainer="guest"),
        log("sunday-training", day=SUN, trainer="guest"),
    ])
    # A second read would cross midnight and expire the enrollment.
    clock(LOCAL_SUNDAY)
    reads = []

    def now():
        reads.append(None)
        return LOCAL_SUNDAY if len(reads) == 1 else LOCAL_MONDAY

    monkeypatch.setattr(tp, "_utc_now", now)
    home = {"Authorization": f"Bearer {create_token('guest', 'trainer', OTHER_BARN)}"}
    headers = {**home, "X-Active-Barn": BARN}
    data = ok(client.get(PATH, headers=headers))
    assert len(reads) == 1
    assert data["week_of"] == MON
    assert data["barn_timezone"] == "America/Chicago"
    assert [day["date"] for day in data["days"]] == [FRI, "2026-11-07", SUN]
    assert data["days"][0]["sessions"] == []
    assert [row["id"] for row in data["days"][-1]["sessions"]] == ["sunday-training"]
    assert client.get(PATH, headers=home).status_code == 404


def test_omitted_week_returns_owners_barn_week_without_training_write(client, db, clock):
    clock(LOCAL_SUNDAY)
    db.training.insert_many([
        log("owner-shared", day=SUN, owner_visible=True),
        log("private-log", day=SUN, owner_visible=False),
    ])
    headers = h("owner_tp")
    data = ok(client.get(PATH, headers=headers))
    assert data["week_of"] == MON
    assert data["barn_timezone"] == "America/Chicago"
    assert len(data["days"]) == 7
    assert data["days"][-1]["date"] == SUN
    assert [row["id"] for row in data["days"][-1]["sessions"]] == ["owner-shared"]
    assert client.get("/api/training-work/queue", params={"date": SUN}, headers=headers).status_code == 403


def test_omitted_week_is_neutrally_refused_for_unassigned_trainer(client, db, clock):
    headers = h("trainer_tp")
    denied = client.get(PATH, headers=headers)
    missing = client.get("/api/horses/absent-horse/training-week", headers=headers)
    assert denied.status_code == missing.status_code == 404
    assert denied.json() == missing.json() == {"detail": "Horse not found"}


def test_omitted_week_keeps_programs_off_for_eligible_readers(client, db, clock, monkeypatch):
    enrollment(client)
    monkeypatch.delenv("TRAINING_FEATURES")
    for actor in ("owner_tp", "trainer_tp"):
        response = client.get(PATH, headers=h(actor))
        assert response.status_code == 404
        assert response.json() == {"detail": "Not found"}


def test_explicit_monday_still_selects_that_week_for_an_owner(client, db, clock):
    clock(LOCAL_SUNDAY)
    selected = "2026-10-26"
    data = ok(client.get(PATH, headers=h("owner_tp"), params={"week_of": selected}))
    assert data["week_of"] == selected
    assert data["days"][0]["date"] == selected
    assert data["days"][-1]["date"] == "2026-11-01"


@pytest.mark.parametrize(
    "value", ["", "null", "2026-11-03", "2026-02-30"], ids=["empty", "literal-null", "not-monday", "invalid-date"],
)
def test_explicit_bad_week_does_not_default(client, db, clock, value):
    response = client.get(PATH, headers=h("owner_tp"), params={"week_of": value})
    assert response.status_code == 422
    assert response.json() == {"detail": "week_of must be a Monday (YYYY-MM-DD)."}
