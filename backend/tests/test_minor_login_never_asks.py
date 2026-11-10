"""C103: a minor never acts alone. Whoever a rider is, a minor's own login doesn't ask for a lesson for them.

The person decides, not only the rider's record, and the person is more than the login: every live record naming them
counts, and any of them can say minor when the others don't. An ended record or one that doesn't know says nothing, so
it can't take an adult's lessons from them. Real app and MongoDB.
"""
from __future__ import annotations

from datetime import date

import pytest

from test_lesson_booking_requests import BARN, ROLES, _dates_now, ask, db, decide, h, ok, opening  # noqa: F401 (shared fixtures)

LOGIN = "minor_login"


@pytest.fixture
def minor(db):
    ROLES[LOGIN] = "rider"
    db.users.insert_one({"id": LOGIN, "email": f"{LOGIN}@example.test", "full_name": "Minor Login", "role": "rider", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "minor_13_to_17"})
    yield db
    ROLES.pop(LOGIN, None)


def account_holder(db):
    """An adult rider linked to the minor's login: the first way through."""
    db.student_profiles.insert_one({"id": "s_link", "barn_id": BARN, "minor_status": "adult"})
    db.riders.insert_one({"id": "r_link", "barn_id": BARN, "full_name": "Adult Rider", "student_profile_id": "s_link", "minor_status": "adult", "account_user_id": LOGIN})
    return "r_link"


def own_profile(db):
    """Their own profile, whose record says adult while the login says minor: the second."""
    db.student_profiles.insert_one({"id": "s_own", "barn_id": BARN, "minor_status": "adult", "linked_user_id": LOGIN})
    db.riders.insert_one({"id": "r_own", "barn_id": BARN, "full_name": "Own Rider", "student_profile_id": "s_own", "minor_status": "adult"})
    return "r_own"


ROUTES = [account_holder, own_profile]


def age_is(db, value):
    db.users.update_one({"id": LOGIN}, {"$set": {"minor_status": value}})


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_a_minors_login_cannot_ask_by_either_route(client, minor, opening, route):
    rider = route(minor)
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-ask").status_code == 403
    assert minor.lesson_booking_requests.count_documents({}) == 0


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_the_same_person_as_an_adult_could_ask(client, minor, opening, route):
    rider = route(minor)
    age_is(minor, "adult")
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-adult"))


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_an_unknown_age_fails_closed(client, minor, opening, route):
    rider = route(minor)
    age_is(minor, "unknown")
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-unknown").status_code == 403


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_a_login_with_no_age_whose_records_say_adult_keeps_the_access_it_had(client, minor, opening, route):
    rider = route(minor)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}})
    if route is account_holder:
        minor.student_profiles.insert_one({"id": "s_adult", "barn_id": BARN, "minor_status": "adult", "linked_user_id": LOGIN})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-legacy"))


def test_a_rider_login_with_no_age_anywhere_is_unknown_so_doesn_t_ask(client, minor, opening):
    rider = account_holder(minor)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-no-age").status_code == 403


def test_a_parent_login_with_no_age_anywhere_still_asks_for_their_child(client, db, opening):
    db.users.update_one({"id": "guardian_br"}, {"$unset": {"minor_status": ""}})
    ok(ask(client, opening, rider="r_m", user="guardian_br", rid="c103-parent"))


def on_their_profile(db, link):
    """A minor's age kept on their student profile, not on the login."""
    db.student_profiles.insert_one({"id": "s_real", "barn_id": BARN, "minor_status": "minor_13_to_17", "birthdate": f"{date.today().year - 14}-01-01",
                                    **({"linked_user_id": LOGIN} if link == "linked_user_id" else {})})
    if link == "student_profile_id":
        db.users.update_one({"id": LOGIN}, {"$set": {"student_profile_id": "s_real"}})


@pytest.mark.parametrize("label", ["absent", "adult"])
@pytest.mark.parametrize("link", ["linked_user_id", "student_profile_id"])
def test_a_minor_by_their_profile_is_a_minor_whatever_the_login_says(client, minor, opening, link, label):
    rider = account_holder(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-before"))
    on_their_profile(minor, link)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}} if label == "absent" else {"$set": {"minor_status": "adult"}})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-profile").status_code == 403
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is False
    assert ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"] == []
    gone = client.post(f"/api/my-lessons/booking-requests/{made['id']}/withdraw", headers=h(LOGIN), json={"request_id": "c103-gone-1", "version": made["version"]})
    assert gone.status_code == 403


def test_a_replay_doesn_t_hand_a_minor_the_trainers_reason_or_the_note(client, minor, opening):
    rider = account_holder(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-replay", note="GUARDIAN NOTE"))
    ok(decide(client, made, decision="decline", reason="TRAINER REASON"))
    age_is(minor, "minor_13_to_17")
    replay = ask(client, opening, rider=rider, user=LOGIN, rid="c103-replay", note="GUARDIAN NOTE")
    assert replay.status_code == 403 and "GUARDIAN NOTE" not in replay.text and "TRAINER REASON" not in replay.text


@pytest.mark.parametrize("record", [{"minor_status": "minor_13_to_17"}, {"minor_status": None, "age": 15}], ids=["status", "age"])
def test_a_rider_record_saying_minor_counts_on_a_persons_own_rider(client, minor, opening, record):
    rider = own_profile(minor)
    minor.users.update_one({"id": LOGIN}, {"$set": {"minor_status": "adult"}})
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-rider-made"))
    minor.riders.update_one({"id": rider}, {"$set": record})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-rider-row").status_code == 403
    replay = ask(client, opening, rider=rider, user=LOGIN, rid="c103-rider-made")
    assert replay.status_code == 403
    listed = ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"]
    assert made["id"] not in [r["id"] for r in listed]


@pytest.mark.parametrize("fields", [{"minor_status": "not a status"}, {"minor_status": "adult", "birthdate": "not a date"}, {"minor_status": 7}], ids=["status", "birthdate", "type"])
def test_an_age_that_can_t_be_read_fails_closed(client, minor, opening, fields):
    rider = own_profile(minor)
    minor.users.update_one({"id": LOGIN}, {"$set": fields})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-unread").status_code == 403


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_an_adult_status_with_a_childs_birthdate_fails_closed(client, minor, opening, route):
    rider = route(minor)
    minor.users.update_one({"id": LOGIN}, {"$set": {"minor_status": "adult", "birthdate": f"{date.today().year - 12}-01-01"}})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-conflict").status_code == 403


@pytest.mark.parametrize("row", [{"minor_status": "unknown"}, {"minor_status": None}, {}], ids=["unknown", "none", "absent"])
def test_an_adult_whose_rider_row_holds_no_age_keeps_their_requests(client, minor, opening, row):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.riders.update_one({"id": rider}, {"$unset": {"minor_status": ""}})
    if row:
        minor.riders.update_one({"id": rider}, {"$set": row})
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-legacy-row"))
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is True
    assert made["id"] in [r["id"] for r in ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"]]
    ok(client.post(f"/api/my-lessons/booking-requests/{made['id']}/withdraw", headers=h(LOGIN), json={"request_id": "c103-legacy-out", "version": made["version"]}))


ENDED = [{"status": "archived"}, {"status": "inactive"}, {"status": "deleted"}, {"deleted_at": "2026-01-01T00:00:00+00:00"}, {"archived_at": "2026-01-01T00:00:00+00:00"}]


@pytest.mark.parametrize("ended", ENDED, ids=["archived", "inactive", "deleted", "deleted_at", "archived_at"])
def test_an_ended_record_elsewhere_doesn_t_take_a_parents_access(client, db, opening, ended):
    db.users.update_one({"id": "guardian_br"}, {"$unset": {"minor_status": ""}})
    db.student_profiles.insert_one({"id": "s_old", "barn_id": "barn_other", "minor_status": "minor_13_to_17", "linked_user_id": "guardian_br", **ended})
    ok(ask(client, opening, rider="r_m", user="guardian_br", rid="c103-ended"))


@pytest.mark.parametrize("ended", ENDED, ids=["archived", "inactive", "deleted", "deleted_at", "archived_at"])
def test_an_ended_rider_row_doesn_t_take_an_adults_access(client, minor, opening, ended):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.riders.insert_one({"id": "r_old", "barn_id": "barn_other", "user_id": LOGIN, "age": 15, **ended})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-old-rider"))


def test_a_record_elsewhere_that_doesn_t_know_doesn_t_take_an_adults_access(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.student_profiles.insert_one({"id": "s_blank", "barn_id": "barn_other", "linked_user_id": LOGIN, "minor_status": "unknown"})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-blank"))


def test_a_live_record_in_another_barn_says_minor_here(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.student_profiles.insert_one({"id": "s_there", "barn_id": "barn_other", "linked_user_id": LOGIN, "minor_status": "minor_13_to_17"})
    refused = ask(client, opening, rider=rider, user=LOGIN, rid="c103-there")
    assert refused.status_code == 403 and "ask your barn to correct it" in refused.json()["detail"]


@pytest.mark.parametrize("first", ["adult_first", "minor_first"])
def test_an_adult_record_doesn_t_hide_a_minor_one_whichever_comes_first(client, minor, opening, first):
    rider = account_holder(minor)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}})
    rows = [{"id": "s_1", "barn_id": BARN, "minor_status": "adult", "linked_user_id": LOGIN}, {"id": "s_2", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": LOGIN}]
    minor.student_profiles.insert_many(rows if first == "adult_first" else rows[::-1])
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-order").status_code == 403


def test_a_login_linked_to_an_adult_profile_with_a_minor_one_naming_it(client, minor, opening):
    rider = account_holder(minor)
    minor.student_profiles.insert_many([{"id": "s_said", "barn_id": BARN, "minor_status": "adult"}, {"id": "s_true", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": LOGIN}])
    minor.users.update_one({"id": LOGIN}, {"$set": {"student_profile_id": "s_said"}, "$unset": {"minor_status": ""}})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-two-links").status_code == 403


def test_a_rider_row_naming_the_login_with_a_childs_age_counts(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.riders.insert_one({"id": "r_named", "barn_id": BARN, "user_id": LOGIN, "age": 15})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-named").status_code == 403


def test_the_profile_a_rider_row_links_counts(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.student_profiles.insert_one({"id": "s_behind", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    minor.riders.insert_one({"id": "r_behind", "barn_id": BARN, "user_id": LOGIN, "student_profile_id": "s_behind"})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-behind").status_code == 403


@pytest.mark.parametrize("collection", ["student_profiles", "riders"])
def test_a_status_that_can_t_be_read_on_a_record_fails_closed_and_doesn_t_crash(client, minor, opening, collection):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor[collection].insert_one({"id": "bad_row", "barn_id": BARN, "linked_user_id": LOGIN, "user_id": LOGIN, "minor_status": 7})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-bad-row").status_code == 403
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is False
    assert ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"] == []


@pytest.mark.parametrize("link", ["linked_user_id", "student_profile_id"])
def test_a_profile_that_doesn_t_know_reads_the_same_by_either_link(client, minor, opening, link):
    rider = account_holder(minor)
    age_is(minor, "adult")
    minor.student_profiles.insert_one({"id": "s_blank", "barn_id": BARN, "minor_status": "unknown", **({"linked_user_id": LOGIN} if link == "linked_user_id" else {})})
    if link == "student_profile_id":
        minor.users.update_one({"id": LOGIN}, {"$set": {"student_profile_id": "s_blank"}})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-link-same"))


def test_a_guardian_whose_link_ended_doesn_t_read_the_request_by_replay(client, db, opening):
    ok(ask(client, opening, rider="r_m", user="guardian_br", rid="c103-link-ended"))
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    assert ask(client, opening, rider="r_m", user="guardian_br", rid="c103-link-ended").status_code == 404


def test_a_lost_reply_is_still_a_replay_for_someone_who_may_ask(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-retry"))
    ok(decide(client, made, decision="decline", reason="Away that week"))
    # A fresh ask for this date would now be refused, so only the replay can answer.
    minor.lesson_openings.update_one({"id": opening["id"]}, {"$addToSet": {"blackout_dates": made["start_time"][:10]}})
    again = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-retry"))
    assert (again["id"], again["status"]) == (made["id"], "declined")
    assert minor.lesson_booking_requests.count_documents({}) == 1


MARKS = [("student_profiles", "s_own", {"archived_at": "2026-01-01T00:00:00+00:00"}), ("student_profiles", "s_own", {"status": "Archived"}),
         ("riders", "r_own", {"archived_at": "2026-01-01T00:00:00+00:00"}), ("riders", "r_own", {"status": "Archived"})]


@pytest.mark.parametrize("collection, row, mark", MARKS, ids=["profile-archived-at", "profile-status", "rider-archived-at", "rider-status"])
def test_a_persons_own_rider_says_minor_though_a_mark_keeps_it_from_the_person_read(client, minor, opening, collection, row, mark):
    rider = own_profile(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-marked"))
    minor.riders.update_one({"id": rider}, {"$set": {"age": 15, "minor_status": "minor_13_to_17"}})
    minor[collection].update_one({"id": row}, {"$set": mark})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-marked-2").status_code == 403
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is False
    assert made["id"] not in [r["id"] for r in ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"]]


def test_a_persons_own_rider_is_out_of_reach_once_their_profile_has_ended(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-ended-own"))
    minor.student_profiles.update_one({"id": "s_own"}, {"$set": {"status": "archived"}})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-ended-own-2").status_code == 404
    assert made["id"] not in [r["id"] for r in ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"]]


def test_a_persons_own_rider_whose_profile_doesn_t_know_stays_out_of_their_list(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-blank-own"))
    minor.student_profiles.update_one({"id": "s_own"}, {"$set": {"minor_status": "unknown"}})
    assert made["id"] not in [r["id"] for r in ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"]]


def own_profile_with_rider_behind(db, user_id, **row):
    """The usual shape: the profile names the login, and the rider row names only the profile."""
    db.student_profiles.insert_one({"id": f"s_{user_id}", "barn_id": BARN, "minor_status": "adult", "linked_user_id": user_id})
    db.riders.insert_one({"id": f"r_{user_id}", "barn_id": BARN, "student_profile_id": f"s_{user_id}", **row})


def test_the_rider_row_behind_a_persons_own_profile_counts_on_an_account_link(client, minor, opening):
    rider = account_holder(minor)
    age_is(minor, "adult")
    own_profile_with_rider_behind(minor, LOGIN, age=15, minor_status="minor_13_to_17")
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-behind-row").status_code == 403
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is False


def test_the_rider_row_behind_a_parents_own_profile_counts_for_their_child(client, db, opening):
    own_profile_with_rider_behind(db, "guardian_br", age=16)
    assert ask(client, opening, rider="r_m", user="guardian_br", rid="c103-teen-parent").status_code == 403


def test_a_rider_login_whose_age_is_on_the_row_behind_a_blank_profile_is_known(client, minor, opening):
    rider = account_holder(minor)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}})
    own_profile_with_rider_behind(minor, LOGIN, minor_status="adult")
    minor.student_profiles.update_one({"id": f"s_{LOGIN}"}, {"$set": {"minor_status": "unknown"}})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-known"))


def test_the_row_behind_an_ended_profile_says_nothing(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    own_profile_with_rider_behind(minor, LOGIN, age=15)
    minor.student_profiles.update_one({"id": f"s_{LOGIN}"}, {"$set": {"status": "archived"}})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-old-profile"))


def test_an_ended_rider_row_doesn_t_hide_a_live_profile_behind_it(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.student_profiles.insert_one({"id": "s_live", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    minor.riders.insert_one({"id": "r_old", "barn_id": BARN, "user_id": LOGIN, "student_profile_id": "s_live", "status": "archived"})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-hidden").status_code == 403


@pytest.mark.parametrize("age, allowed", [(30, True), ("30", True), ("abc", False), (-1, False), (200, False), ("", False)])
def test_a_rider_login_with_no_age_is_known_only_by_an_age_that_reads_adult(client, minor, opening, age, allowed):
    rider = account_holder(minor)
    minor.users.update_one({"id": LOGIN}, {"$unset": {"minor_status": ""}})
    minor.riders.insert_one({"id": "r_typed", "barn_id": BARN, "user_id": LOGIN, "age": age})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-typed").status_code == (200 if allowed else 403)


@pytest.mark.parametrize("collection", ["student_profiles", "riders"])
def test_a_status_that_isn_t_ours_counts_as_minor_on_a_record(client, minor, opening, collection):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor[collection].insert_one({"id": "odd_row", "barn_id": BARN, "linked_user_id": LOGIN, "user_id": LOGIN, "minor_status": "child"})
    assert ask(client, opening, rider=rider, user=LOGIN, rid="c103-odd").status_code == 403


def test_an_age_of_infinity_doesn_t_crash_the_page(client, minor, opening):
    rider = own_profile(minor)
    age_is(minor, "adult")
    minor.riders.insert_one({"id": "r_inf", "barn_id": BARN, "user_id": LOGIN, "age": float("inf")})
    ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-inf"))
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is True


def test_the_control_a_minors_own_login_on_their_own_rider(client, db, opening):
    assert ask(client, opening, rider="r_m", user="minor_br", rid="c103-control").status_code == 403


def test_a_list_refused_to_someone_outside_the_family_stays_refused_when_they_are_a_minor(client, db, opening):
    db.users.update_one({"id": "trainer_br"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert client.get("/api/my-lessons/booking-requests", headers=h("trainer_br")).status_code == 403


def test_a_guardian_still_asks_for_their_child(client, db, opening):
    ok(ask(client, opening, rider="r_m", user="guardian_br", rid="c103-guardian"))


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_a_minor_cannot_withdraw_a_request_and_does_not_read_them(client, minor, opening, route):
    rider = route(minor)
    age_is(minor, "adult")
    made = ok(ask(client, opening, rider=rider, user=LOGIN, rid="c103-made"))
    age_is(minor, "minor_13_to_17")
    response = client.post(f"/api/my-lessons/booking-requests/{made['id']}/withdraw", headers=h(LOGIN), json={"request_id": "c103-withdraw", "version": made["version"]})
    assert response.status_code == 403
    assert minor.lesson_booking_requests.find_one({"id": made["id"]})["status"] == "pending"
    assert ok(client.get("/api/my-lessons/booking-requests", headers=h(LOGIN)))["requests"] == []


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_a_minor_is_not_shown_a_riders_lesson_horses(client, minor, opening, route, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_horse_choice")
    rider = route(minor)
    response = client.get(f"/api/my-lessons/horse-choices?rider_id={rider}&trainer_user_id=trainer_br", headers=h(LOGIN))
    assert response.status_code == 403


@pytest.mark.parametrize("route", ROUTES, ids=lambda r: r.__name__)
def test_a_minor_is_not_offered_the_panel_or_a_time(client, minor, opening, route):
    rider = route(minor)
    offered = lambda: [t for t in ok(client.get("/api/my-lessons/find-a-time", headers=h(LOGIN)))["times"] if rider in t["for_rider_ids"]]  # noqa: E731
    assert offered() == []
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is False
    age_is(minor, "adult")
    assert offered()
    assert ok(client.get("/api/my-lessons", headers=h(LOGIN)))["lesson_requests_available"] is True
