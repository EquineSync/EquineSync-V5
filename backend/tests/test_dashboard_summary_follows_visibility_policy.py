"""The lead's ruling (14 Nov 2026, checklist line 18): /dashboard/summary follows the barn's visibility policy.

For the pulse's owner-safe roles (routes/pulse.py OWNER_SAFE_ROLES: horse_owner, parent, rider) the summary returns
only what the barn's policy allows, decided by the pulse's own function: the horse count when the policy shares it,
and no barn-wide medication, injury, incident, feed, lesson, request or wellness figure. Staff (the pulse's manager
and staff roles) read it as before. Real app, normal JWTs, real MongoDB.
"""
import pytest

from core.auth import create_token
from core.barn_clock import DEFAULT_TIMEZONE
from routes import dashboard

BARN = "summary-policy-barn"
STAFF = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"]
OWNER_SAFE = ["horse_owner", "parent", "rider"]
OTHERS = ["service_provider", "veterinarian", "farrier"]   # roles the pulse doesn't name
WITHHELD = ["feed_pending", "feed_today_total", "meds_due", "meds_missed", "stall_rest", "active_injuries",
            "pending_service_requests", "open_incidents", "lessons_today", "avg_wellness"]


@pytest.fixture(autouse=True)
def one_instant(monkeypatch):
    """The seed and the route read the same instant, so the barn's midnight can never fall between the two reads."""
    now = dashboard._now_utc()
    monkeypatch.setattr(dashboard, "_now_utc", lambda: now)


def _seed(db, *, policy=None):
    # FF-01-R003: the summary counts the barn's own day. This instant, read from the summary's own clock (held at
    # one instant by the fixture above), is on that day whatever the barn's zone and whatever the hour. A feed seeded
    # by the UTC date (noon UTC) fell outside the day of this barn, which stores no zone (core.barn_clock's default),
    # in the hours after 00:00Z.
    at = dashboard._now_utc().isoformat()
    db.barns.insert_one({"id": BARN, "status": "active"})
    for role in STAFF + OWNER_SAFE + OTHERS:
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
    db.lessons.insert_one({"id": "l-1", "barn_id": BARN, "start_time": at})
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
    assert body["wellness_summary"] is None and body["billing_summary"]["status"] == "not_authorized"
    assert body["visibility"] == {"scope": "owner_safe", "policy": policy["mode"], "total_horses": True}


@pytest.mark.parametrize("role", OWNER_SAFE)
def test_a_custom_policy_that_keeps_the_horse_count_shares_nothing(client, isolated_app_database, role):
    _seed(isolated_app_database, policy={"mode": "custom", "owner_safe_summary_counts": {"total_horses": False}})
    body = _read(client, role).json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, (role, key, body[key])
    assert body["visibility"] == {"scope": "owner_safe", "policy": "custom", "total_horses": False}


@pytest.mark.parametrize("role", STAFF)
def test_staff_read_the_summary_as_before(client, isolated_app_database, role):
    _seed(isolated_app_database)
    body = _read(client, role).json()
    assert (body["total_horses"], body["stall_rest"], body["active_injuries"], body["open_incidents"]) == (2, 1, 1, 1)
    assert (body["feed_pending"], body["feed_today_total"], body["meds_due"], body["lessons_today"]) == (1, 1, 1, 1)
    assert body["pending_service_requests"] == 1 and body["avg_wellness"] == 70
    assert body["visibility"] == {"scope": "staff"}


@pytest.mark.parametrize("role", OTHERS)
def test_a_role_outside_the_pulses_sets_reads_nothing_barn_wide_even_when_the_policy_shares(client, isolated_app_database,
                                                                                         role):
    """The pulse shows a role it doesn't name (a service provider, vet or farrier) no horse count, whatever the policy."""
    _seed(isolated_app_database, policy={"mode": "community"})
    body = _read(client, role).json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, key
    assert body["visibility"] == {"scope": "none", "policy": "community", "total_horses": False}


OTHER_BARN = "summary-policy-home-barn"


def _two_barns(db, *, home_role, other_role):
    """A person at home in OTHER_BARN (three horses) with an active membership in BARN (two horses) under other_role."""
    _seed(db)
    db.barns.insert_one({"id": OTHER_BARN, "status": "active"})
    db.horses.insert_many([{"id": f"home-{i}", "barn_id": OTHER_BARN, "status": "active"} for i in range(3)])
    db.users.insert_one({"id": "u-two", "role": home_role, "barn_id": OTHER_BARN, "account_status": "active",
                         "role_status": "active", "minor_status": "adult"})
    db.account_memberships.insert_many([
        {"id": "m-two-home", "user_id": "u-two", "account_type": "facility", "account_id": OTHER_BARN,
         "barn_id": OTHER_BARN, "role": home_role, "membership_status": "active", "role_status": "active"},
        {"id": "m-two-other", "user_id": "u-two", "account_type": "facility", "account_id": BARN, "barn_id": BARN,
         "role": other_role, "membership_status": "active", "role_status": "active"}])
    return {"Authorization": "Bearer " + create_token("u-two", home_role, OTHER_BARN), "X-Active-Barn": BARN}


def test_a_home_trainer_switched_to_a_barn_where_they_are_an_owner_reads_as_an_owner(client, isolated_app_database):
    """The lead's reviewer on #1540: the role that decides is the person's role in the active barn (core/active_barn)."""
    headers = _two_barns(isolated_app_database, home_role="trainer", other_role="horse_owner")
    body = client.get("/api/dashboard/summary", headers=headers).json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, key
    assert body["visibility"] == {"scope": "owner_safe", "policy": "siloed", "total_horses": False}


def test_a_home_owner_switched_to_a_barn_where_they_train_reads_that_barns_figures(client, isolated_app_database):
    headers = _two_barns(isolated_app_database, home_role="horse_owner", other_role="trainer")
    body = client.get("/api/dashboard/summary", headers=headers).json()
    assert body["visibility"] == {"scope": "staff"}
    assert (body["total_horses"], body["active_injuries"], body["meds_due"]) == (2, 1, 1)   # BARN's, not the home barn's 3



# (A row active in membership with a rejected role is still a selectable context to core/account_context, so the pulse
# reads that barn too; the summary mirrors the pulse and does the same.)
@pytest.mark.parametrize("status", [{"membership_status": "ended"}, {"membership_status": "suspended"}])
def test_a_person_whose_place_in_the_barn_ended_reads_nothing_barn_wide(client, isolated_app_database, status):
    """The lead's after-78 list (#1540): the pulse shows nothing to someone whose only row for the barn says their place
    there ended, was suspended or was rejected (routes/pulse.py _left_this_barn). The summary now does the same, even
    for a staff role still on the account."""
    _seed(isolated_app_database)
    isolated_app_database.account_memberships.update_one({"id": "m-trainer"}, {"$set": status})
    body = _read(client, "trainer").json()
    for key in WITHHELD + ["total_horses"]:
        assert body[key] is None, key
    assert body["visibility"] == {"scope": "left"}


def test_a_staff_member_with_an_ended_row_and_a_current_one_still_reads_the_summary(client, isolated_app_database):
    """A row can only narrow when no current row exists (the pulse's rule): a current row for the barn still counts."""
    _seed(isolated_app_database)
    isolated_app_database.account_memberships.insert_one({
        "id": "m-trainer-old", "user_id": "u-trainer", "account_type": "facility", "account_id": BARN, "barn_id": BARN,
        "role": "trainer", "membership_status": "ended", "role_status": "active"})
    body = _read(client, "trainer").json()
    assert body["visibility"] == {"scope": "staff"} and body["total_horses"] == 2


def test_a_shared_horse_count_leaves_out_a_horse_whose_owner_removed_the_reader(client, isolated_app_database):
    """FD-27 (lead, #1700, 28 Nov 22:37Z): where the policy shares the horse count, a reader whom a horse's owner
    removed doesn't count that horse; another reader of the same barn counts it as before."""
    _seed(isolated_app_database, policy={"mode": "community"})
    isolated_app_database.horses.update_one({"id": "h-2"}, {"$set": {"removed_custodian_user_ids": ["u-rider"]}})
    assert _read(client, "rider").json()["total_horses"] == 1
    assert _read(client, "horse_owner").json()["total_horses"] == 2
    assert _read(client, "parent").json()["total_horses"] == 2


# FF-01-R006 (R006-1c-3): the summary names the zone its figures are counted on. The lead's ruling on the overview's
# zone (#1770, choice A): "A badge must name the clock of the data it dates, and the overview's data is the summary's, so
# it should not borrow from another read that can fail on its own"; and "the field is the same for every reader the
# summary serves, owner-safe roles included (a zone name says nothing about a horse)."
@pytest.mark.parametrize("role", STAFF + OWNER_SAFE + OTHERS)
def test_every_reader_is_told_the_zone_the_summary_is_counted_on(client, isolated_app_database, role):
    _seed(isolated_app_database)
    isolated_app_database.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Denver"}})
    assert _read(client, role).json()["timezone"] == "America/Denver"


@pytest.mark.parametrize("role", ["barn_manager", "horse_owner", "farrier"])
def test_a_barn_with_no_zone_set_is_counted_on_the_default_zone_and_says_so(client, isolated_app_database, role):
    _seed(isolated_app_database)
    assert _read(client, role).json()["timezone"] == DEFAULT_TIMEZONE


def test_a_person_whose_place_in_the_barn_ended_is_told_the_same_zone(client, isolated_app_database):
    _seed(isolated_app_database)
    isolated_app_database.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/Denver"}})
    isolated_app_database.account_memberships.update_one({"id": "m-trainer"}, {"$set": {"membership_status": "ended"}})
    body = _read(client, "trainer").json()
    assert body["visibility"] == {"scope": "left"}
    assert body["timezone"] == "America/Denver"
