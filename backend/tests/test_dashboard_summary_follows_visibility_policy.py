"""The lead's ruling (14 Nov 2026, checklist line 18): /dashboard/summary follows the barn's visibility policy.

For the pulse's owner-safe roles (routes/pulse.py OWNER_SAFE_ROLES: horse_owner, parent, rider) the summary returns
only what the barn's policy allows, decided by the pulse's own function: the horse count when the policy shares it,
and no barn-wide medication, injury, incident, feed, lesson, request or wellness figure. Staff (the pulse's manager
and staff roles) read it as before. Real app, normal JWTs, real MongoDB.
"""
from datetime import datetime, timezone

import pytest

from core.auth import create_token

BARN = "summary-policy-barn"
STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]
OWNER_SAFE = ["horse_owner", "parent", "rider"]
WITHHELD = ["feed_pending", "feed_today_total", "meds_due", "meds_missed", "stall_rest", "active_injuries",
            "pending_service_requests", "open_incidents", "lessons_today", "avg_wellness"]


def _seed(db, *, policy=None):
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    at = now.replace(hour=12, minute=0, second=0, microsecond=0).isoformat()
    db.barns.insert_one({"id": BARN, "status": "active"})
    for role in STAFF + OWNER_SAFE + ["service_provider"]:
        db.users.insert_one({"id": "u-" + role, "role": role, "barn_id": BARN, "account_status": "active",
                             "role_status": "active", "minor_status": "adult"})
        db.account_memberships.insert_one({"id": "m-" + role, "user_id": "u-" + role, "account_type": "facility",
                                           "account_id": BARN, "barn_id": BARN, "role": role,
                                           "membership_status": "active", "role_status": "active"})
    db.horses.insert_many([
        {"id": "h-1", "barn_id": BARN, "owner_id": "u-horse_owner", "status": "stall_rest", "wellness_score": 80},
        {"id": "h-2", "barn_id": BARN, "owner_id": "someone-else", "status": "active", "wellness_score": 60}])
    db.injuries.insert_one({"id": "inj-1", "barn_id": BARN, "horse_id": "h-2", "status": "active"})
    db.incidents.insert_one({"id": "inc-1", "barn_id": BARN, "horse_id": "h-2", "status": "open"})
    db.service_requests.insert_one({"id": "sr-1", "barn_id": BARN, "status": "pending"})
    db.lessons.insert_one({"id": "l-1", "barn_id": BARN, "start_time": today + "T15:00:00+00:00"})
    db.tasks.insert_many([
        {"id": "t-feed", "tenant_id": "default", "barn_id": BARN, "category": "feed", "status": "pending", "scheduled_at": at},
        {"id": "t-med", "tenant_id": "default", "barn_id": BARN, "category": "medication", "status": "pending",
         "scheduled_at": at}])
    if policy is not None:
        db.barn_visibility_policies.insert_one({"barn_id": BARN, **policy})


def _read(client, role):
    return client.get("/api/dashboard/summary", headers={
        "Authorization": "Bearer " + create_token("u-" + role, role, BARN), "X-Active-Barn": BARN})


@pytest.mark.parametrize("role", OWNER_SAFE)
def test_an_owner_safe_role_reads_no_barn_wide_figure_under_the_default_policy(client, isolated_app_database, role):
    _seed(isolated_app_database)   # no policy row: siloed, the pulse's default
    body = _read(client, role).json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, (role, key, body[key])
    assert body["wellness_summary"] is None
    assert body["billing_summary"]["status"] == "not_authorized"
    assert body["visibility"] == {"scope": "owner_safe", "policy": "siloed", "total_horses": False}


@pytest.mark.parametrize("role", OWNER_SAFE)
@pytest.mark.parametrize("policy", [{"mode": "community"},
                                    {"mode": "custom", "owner_safe_summary_counts": {"total_horses": True}}])
def test_a_policy_that_shares_the_horse_count_shares_that_alone(client, isolated_app_database, role, policy):
    _seed(isolated_app_database, policy=policy)
    body = _read(client, role).json()
    assert body["total_horses"] == 2
    for key in WITHHELD:
        assert body[key] is None, (role, key, body[key])
    assert body["visibility"] == {"scope": "owner_safe", "policy": policy["mode"], "total_horses": True}


@pytest.mark.parametrize("role", STAFF)
def test_staff_read_the_summary_as_before(client, isolated_app_database, role):
    _seed(isolated_app_database)
    body = _read(client, role).json()
    assert (body["total_horses"], body["stall_rest"], body["active_injuries"], body["open_incidents"]) == (2, 1, 1, 1)
    assert (body["feed_pending"], body["feed_today_total"], body["meds_due"], body["lessons_today"]) == (1, 1, 1, 1)
    assert body["pending_service_requests"] == 1 and body["avg_wellness"] == 70
    assert body["visibility"] == {"scope": "staff"}


def test_a_role_outside_the_pulses_sets_reads_nothing_barn_wide_even_when_the_policy_shares(client, isolated_app_database):
    """The pulse shows a role it doesn't name (a service provider) no horse count at all, whatever the policy."""
    _seed(isolated_app_database, policy={"mode": "community"})
    body = _read(client, "service_provider").json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, key
    assert body["visibility"] == {"scope": "none", "policy": "community", "total_horses": False}
