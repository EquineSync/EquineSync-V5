"""The native week route uses actual ownership for parent and rider accounts."""
import pytest

from tests.test_training_program_week_readers import BARN, MON, db, h, log, ok, on, person, week


@pytest.mark.parametrize("role", ["parent", "rider"])
def test_direct_co_owner_reads_shared_week_without_work_access(client, db, person, role):
    actor = "week-co-owner"
    person(actor, role)
    horse = {"id": "h1", "barn_id": BARN}
    db.training.insert_many([log("owner-shared", owner_visible=True), log("staff-only", owner_visible=False)])

    denied = week(client, actor)
    assert (denied.status_code, denied.json()) == (404, {"detail": "Horse not found"})
    db.horses.update_one(horse, {"$set": {"secondary_owner_ids": [actor]}})

    projection = ok(week(client, actor))
    assert projection["horse"]["id"] == "h1"
    assert [row["id"] for row in projection["days"][0]["sessions"]] == ["owner-shared"]
    assert projection["days"][0]["review"] is None
    assert client.get("/api/training-work/queue", headers=h(actor), params={"date": MON}).status_code == 403
