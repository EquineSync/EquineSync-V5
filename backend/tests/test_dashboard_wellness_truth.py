"""Actual normal-JWT/Mongo reads; absence is not a recorded clinical score."""
import pytest

from core.auth import create_token
from routes import dashboard as dashboard_module

BARN = "wellness-truth-barn"


def seed(db, scores):
    db.barns.insert_one({"id": BARN, "status": "active"})
    for uid, role in [("manager", "barn_manager"), ("owner", "horse_owner")]:
        db.users.insert_one({"id": uid, "role": role, "barn_id": BARN,
                             "account_status": "active", "role_status": "active", "minor_status": "adult"})
        db.account_memberships.insert_one({"id": "member-" + uid, "user_id": uid,
            "account_type": "facility", "account_id": BARN, "barn_id": BARN,
            "role": role, "membership_status": "active", "role_status": "active"})
    if scores:
        db.horses.insert_many([{"id": "horse-" + str(i), "barn_id": BARN,
            "owner_id": "owner", "status": "active", **score} for i, score in enumerate(scores)])


def read(client, uid="manager", role="barn_manager", **kwargs):
    return client.get("/api/dashboard/summary", headers={
        "Authorization": "Bearer " + create_token(uid, role, BARN), "X-Active-Barn": BARN}, **kwargs)


@pytest.mark.parametrize("scores,status,value", [
    ([], "empty", None), ([{}], "not_recorded", None),
    ([{"wellness_score": None}], "not_recorded", None),
    ([{"wellness_score": 0}], "ready", 0), ([{"wellness_score": 85}], "ready", 85),
    ([{"wellness_score": 92.5}], "ready", 92),
    ([{"wellness_score": 0}, {"wellness_score": 100}], "ready", 50),
    ([{}, {"wellness_score": 85}], "partial", None),
])
def test_full_roster_score_truth_uses_existing_average_rounding(client, isolated_app_database, scores, status, value):
    seed(isolated_app_database, scores)
    response = read(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["avg_wellness"] == value
    assert body["wellness_summary"]["status"] == status
    assert body["wellness_summary"]["total_horses"] == len(scores)
    assert body["wellness_summary"]["observed_horses"] == len(scores)
    assert body["wellness_summary"]["roster_complete"] is True


@pytest.mark.parametrize("value", [True, "85", -1, 101, float("inf"), float("nan")])
def test_invalid_score_never_becomes_a_credible_average_or_500(client, isolated_app_database, value):
    seed(isolated_app_database, [{"wellness_score": value}])
    response = read(client)
    assert response.status_code == 200
    assert response.json()["avg_wellness"] is None
    assert response.json()["wellness_summary"]["status"] == "review_required"
    assert response.json()["wellness_summary"]["invalid_scores"] == 1


def test_bounded_roster_does_not_publish_first_thousand_as_whole_facility(client, isolated_app_database):
    seed(isolated_app_database, [{"wellness_score": 80}] * 1001)
    body = read(client).json()
    assert body["total_horses"] == 1001
    assert body["avg_wellness"] is None
    assert body["wellness_summary"]["status"] == "review_required"
    assert body["wellness_summary"]["roster_complete"] is False


def test_count_read_mismatch_is_held_instead_of_guessed_snapshot():
    for rows, total in [([{"wellness_score": 80}], 2), ([{"wellness_score": 80}] * 2, 1)]:
        value, projection = dashboard_module._wellness_summary(rows, total)
        assert value is None and projection["status"] == "review_required"
        assert projection["roster_complete"] is False


def test_other_facility_scores_do_not_fill_missing_data_or_change_existing_owner_read(client, isolated_app_database):
    db = isolated_app_database
    seed(db, [{}])
    db.horses.insert_one({"id": "foreign", "barn_id": "foreign-barn", "wellness_score": 100})
    manager = read(client).json()
    owner = read(client, "owner", "horse_owner").json()
    assert manager["total_horses"] == 1 and manager["avg_wellness"] is None
    # The lead's ruling (14 Nov 2026): an owner reads the barn's figures only as its visibility policy allows; with no
    # policy (siloed) that is none of them (tests/test_dashboard_summary_follows_visibility_policy.py).
    assert owner["total_horses"] is None and owner["avg_wellness"] is None and owner["wellness_summary"] is None
    assert owner["billing_summary"]["status"] == "not_authorized"
    assert client.get("/api/dashboard/summary").status_code == 401
    db.users.update_one({"id": "manager"}, {"$set": {"account_status": "suspended"}})
    assert read(client).status_code == 401
