"""C68 (FF-07-R002): a lesson on a leased horse goes ahead only when the lease allows it (core/lesson_leases.py).

The lessee is answered from their own lease's lessons right; another rider must be allowed by the lease. The lease
asked is the one in effect at the lesson's start. Checked when a lesson is booked (POST /lessons and an approved
request, both through _prepare_lesson), when its rider or horse is substituted, and when it moves to a future time.
Real app and MongoDB.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import leasee_grants as grants
from test_lesson_booking_requests import BARN, ask, db, decide, h, ok, opening  # noqa: F401 (shared fixtures)


def _day(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=10, minute=0, second=0, microsecond=0)


START = _day(5).isoformat()


@pytest.fixture(autouse=True)
def _horses(request):
    if "db" not in request.fixturenames:   # the AI-apply test runs on its own synthetic database
        return
    request.getfixturevalue("db").horses.insert_many([{"id": "h_lease", "barn_id": BARN, "name": "Leased"},
                                                      {"id": "h_free", "barn_id": BARN, "name": "Free"}])


def _lease(db, *, lessons=False, others=None, terms=True, status=grants.STATUS_ACTIVE, ends_at=None, lessee="rider_br"):
    row = {"id": "lease_1", "barn_id": BARN, "horse_id": "h_lease", "grant_type": grants.GRANT_TYPE, "status": status,
           "grantee_user_id": lessee, "ends_at": ends_at}
    if terms:
        row["lease_terms_v2"] = {"rights": {"riding": {"mode": "unlimited"}, "lessons": lessons,
                                            "other_riders": others or {}}}
    db[grants.COLLECTION].insert_one(row)


def _book(client, rider="r_a", horse="h_lease", start=START):
    return client.post("/api/lessons", headers=h("trainer_br"), json={
        "rider_id": rider, "horse_id": horse, "start_time": start, "duration_min": 45, "trainer_id": "trainer_br"})


def _refused(response, code):
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code and detail["message"]
    return detail


def test_a_lessee_without_the_lessons_right_is_refused_and_nothing_is_written(client, db):
    _lease(db, lessons=False)
    assert _refused(_book(client), "lease_lessons_not_granted")["reason"] == "lessons_not_granted"
    assert db.lessons.count_documents({}) == 0
    ok(_book(client, horse="h_free"))                                  # another horse is not this lease's


def test_a_lessee_with_the_lessons_right_books(client, db):
    _lease(db, lessons=True)
    assert ok(_book(client))["horse_id"] == "h_lease"


def test_an_approved_request_naming_the_horse_is_asked_too(client, db, opening):
    _lease(db, lessons=False)
    req = ok(ask(client, opening))                                     # r_a, the lessee, asks for an opening date
    _refused(decide(client, req, decision="approve", lesson={"horse_id": "h_lease"}), "lease_lessons_not_granted")
    assert db.lessons.count_documents({}) == 0
    assert ok(decide(client, req, rid="br-dec-2", decision="approve", lesson={"horse_id": "h_free"}))


def test_a_lesson_already_past_is_a_record_and_is_not_asked(client, db):
    """A lease is in effect from its signing; a lesson recorded or substituted after the fact is not asked of it."""
    _lease(db)
    past = ok(_book(client, rider="r_b", start=_day(-2).isoformat()))
    ok(_substitute(client, past["id"], substitute_rider_id="r_a"))
    _refused(_book(client, rider="r_b"), "rider_not_allowed_by_lease")   # the same rider and horse, still to come


@pytest.mark.parametrize("others, allowed", [({}, False), ({"lesson_students": True}, True),
                                             ({"named_user_ids": ["rider_b"]}, True), ({"owner": True}, False)])
def test_another_rider_needs_the_lease_to_allow_them(client, db, others, allowed):
    _lease(db, lessons=True, others=others)
    if allowed:
        ok(_book(client, rider="r_b"))
    else:
        assert _refused(_book(client, rider="r_b"), "rider_not_allowed_by_lease")["reason"] == "rider_not_allowed_by_lease"


def test_a_rider_with_no_login_is_another_rider(client, db):
    db.riders.insert_one({"id": "r_x", "barn_id": BARN, "full_name": "Xan", "minor_status": "adult"})
    _lease(db, lessons=True)
    _refused(_book(client, rider="r_x"), "rider_not_allowed_by_lease")
    db[grants.COLLECTION].update_one({"id": "lease_1"}, {"$set": {"lease_terms_v2.rights.other_riders": {"lesson_students": True}}})
    ok(_book(client, rider="r_x"))


def test_the_lessee_answer_decides_when_one_of_the_riders_logins_is_the_lessee(client, db):
    """A lessee is not let in as a lesson student under a second login the rider record names."""
    db.riders.update_one({"id": "r_b"}, {"$set": {"user_id": "rider_br"}})   # r_b's record also names the lessee's login
    _lease(db, lessons=False, others={"lesson_students": True})
    _refused(_book(client, rider="r_b"), "lease_lessons_not_granted")


@pytest.mark.parametrize("case", ["no_lease", "no_terms", "awaiting", "ends_first"])
def test_a_lease_not_in_effect_with_terms_at_the_lesson_limits_nothing(client, db, case):
    if case == "no_terms":
        _lease(db, terms=False)                                        # a lease made before its own terms
    elif case == "awaiting":
        _lease(db, status=grants.STATUS_PENDING)                       # not yet signed
    elif case == "ends_first":
        _lease(db, ends_at=_day(3).isoformat())                        # in effect now, ended by the lesson
    ok(_book(client, rider="r_b"))


def test_a_lesson_before_the_lease_ends_is_limited_by_it(client, db):
    _lease(db, ends_at=_day(10).isoformat())
    _refused(_book(client, rider="r_b"), "rider_not_allowed_by_lease")


def test_a_wall_clock_start_is_read_at_the_barn(client, db):
    """The barn's own clock places a start with no offset either side of the lease's end."""
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    ends = _day(5)                                                     # 10:00 UTC = 05:00 or 06:00 in New York
    _lease(db, ends_at=ends.isoformat())
    wall = ends.replace(tzinfo=None)
    _refused(_book(client, rider="r_b", start=(wall - timedelta(hours=7)).isoformat()), "rider_not_allowed_by_lease")
    # 08:00 in New York is after the lease ended at 10:00 UTC; read as UTC it would be before.
    ok(_book(client, rider="r_b", start=(wall - timedelta(hours=2)).isoformat()))


def _substitute(client, lesson_id, **body):
    return client.post(f"/api/lessons/{lesson_id}/substitute", headers=h("trainer_br"), json={"reason": "Swap", **body})


def test_a_substitution_is_asked_of_the_rider_and_horse_who_ride(client, db):
    _lease(db, lessons=True)
    on_free = ok(_book(client, rider="r_b", horse="h_free"))
    _refused(_substitute(client, on_free["id"], substitute_horse_id="h_lease"), "rider_not_allowed_by_lease")
    assert db.lessons.find_one({"id": on_free["id"]}).get("substitute_horse_id") is None
    on_lease = ok(_book(client, start=_day(6).isoformat()))   # another day: the horse is not busy at on_free's time
    _refused(_substitute(client, on_lease["id"], substitute_rider_id="r_b"), "rider_not_allowed_by_lease")
    assert db.lessons.find_one({"id": on_lease["id"]}).get("substitute_rider_id") is None
    ok(_substitute(client, on_free["id"], substitute_horse_id="h_lease", substitute_rider_id="r_a"))   # the lessee may


def test_a_cover_trainer_alone_is_not_asked_of_the_lease(client, db):
    """A lesson booked before the lease keeps its rider; changing only the trainer does not reopen the lease."""
    _lease(db)
    db.lessons.insert_one({"id": "l_before", "barn_id": BARN, "rider_id": "r_b", "horse_id": "h_lease",
                           "trainer_id": "trainer_br", "start_time": START, "duration_min": 45, "status": "scheduled"})
    ok(_substitute(client, "l_before", substitute_trainer_id="trainer_2"))
    # The Lessons screen sends the current rider and horse with every substitution: those are not changes.
    ok(_substitute(client, "l_before", substitute_trainer_id="trainer_br", substitute_rider_id="r_b",
                   substitute_horse_id="h_lease"))
    db.lessons.insert_one({"id": "l_free", "barn_id": BARN, "rider_id": "r_b", "horse_id": "h_free",
                           "trainer_id": "trainer_br", "start_time": _day(7).isoformat(), "duration_min": 45,
                           "status": "scheduled"})
    _refused(_substitute(client, "l_free", substitute_horse_id="h_lease"), "rider_not_allowed_by_lease")


def _move(client, lesson_id, start):
    return client.post(f"/api/lessons/{lesson_id}/reschedule", headers=h("trainer_br"),
                       json={"start_time": start, "reason": "Moved"})


def test_a_move_into_the_lease_is_refused_and_a_move_after_it_is_not(client, db):
    _lease(db, ends_at=_day(10).isoformat())
    day12 = _day(12).isoformat()
    later = ok(_book(client, rider="r_b", start=day12))                 # after the lease: not limited
    _refused(_move(client, later["id"], _day(6).isoformat()), "rider_not_allowed_by_lease")
    assert db.lessons.find_one({"id": later["id"]})["start_time"] == day12
    ok(_move(client, later["id"], _day(14).isoformat()))


def test_a_move_whose_rider_record_cannot_be_read_is_asked_as_another_rider(client, db):
    _lease(db, ends_at=_day(10).isoformat(), lessons=True)
    db.lessons.insert_one({"id": "l_gone", "barn_id": BARN, "rider_id": "r_gone", "horse_id": "h_lease",
                           "trainer_id": "trainer_br", "start_time": _day(12).isoformat(), "duration_min": 45,
                           "status": "scheduled"})
    _refused(_move(client, "l_gone", _day(6).isoformat()), "rider_not_allowed_by_lease")


def _command(client, lesson_id, request_id, start):
    params = {"subject_id": lesson_id + ":reschedule", "record_id": lesson_id}
    source = ok(client.get("/api/editor-sources/lesson_action", headers=h("trainer_br"), params=params))
    return client.post("/api/editor-commands/lesson_action/reschedule", headers=h("trainer_br"), json={
        "request_id": request_id, "base_version": source["source_version"],
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": lesson_id, "payload": {"start_time": start, "duration_min": 45, "reason": None}}})


def test_the_lessons_screen_move_is_rejected_not_left_pending(client, db):
    from core.editor_commands import COLLECTION
    _lease(db, ends_at=_day(10).isoformat())
    day6, day12 = _day(6).isoformat(), _day(12).isoformat()
    later = ok(_book(client, rider="r_b", start=day12))
    _refused(_move(client, later["id"], day6), "rider_not_allowed_by_lease")   # the lease is what refuses day 6
    refused = _command(client, later["id"], "lc-cmd-0001", day6)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected", refused.text
    assert db[COLLECTION].find_one({"request_id": "lc-cmd-0001"}) is None      # rejected before a receipt is held
    assert db.lessons.find_one({"id": later["id"]})["start_time"] == day12
    assert ok(_command(client, later["id"], "lc-cmd-0002", _day(14).isoformat()))


def test_a_move_follows_the_substituted_rider(client, db):
    _lease(db, ends_at=_day(10).isoformat(), lessons=True)
    later = ok(_book(client, rider="r_a", horse="h_free", start=_day(12).isoformat()))
    ok(_substitute(client, later["id"], substitute_horse_id="h_lease", substitute_rider_id="r_b"))   # after the lease
    _refused(_move(client, later["id"], _day(6).isoformat()), "rider_not_allowed_by_lease")


def test_a_move_to_a_time_already_past_is_a_correction_and_is_not_asked(client, db):
    _lease(db, ends_at=_day(10).isoformat())
    later = ok(_book(client, rider="r_b", start=_day(12).isoformat()))
    ok(_move(client, later["id"], _day(-1).isoformat()))               # the lease was in effect then; not asked


FAKE_LEASE = {"id": "lease_1", "barn_id": "barn", "horse_id": "horse", "grant_type": grants.GRANT_TYPE,
              "status": grants.STATUS_ACTIVE, "grantee_user_id": "lessee_x",
              "lease_terms_v2": {"rights": {"riding": {"mode": "unlimited"}, "lessons": True}}}


def test_an_ai_proposed_move_the_lease_refuses_is_shown_blocked_and_never_applied(monkeypatch):
    """The proposal's view lists the lease as a blocker (never ready to apply), and apply refuses it (FF-38-R007)."""
    import test_lesson_schedule_apply as apply_tests
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")
    fake, _, client = apply_tests.setup()
    fake[grants.COLLECTION].rows = [dict(FAKE_LEASE)]
    context = client.post(apply_tests.ROOT + "/context", json=apply_tests.SELECTION).json()
    assert "rider_not_allowed_by_lease" in context["blockers"]
    pid = apply_tests.held(client)
    view = client.get(f"{apply_tests.ROOT}/{pid}/apply").json()
    assert view["can_apply"] is False and "rider_not_allowed_by_lease" in view["blockers"]
    applied = client.post(f"{apply_tests.ROOT}/{pid}/apply", json={"context_version": view["context_version"], "confirm_apply": True})
    assert applied.status_code == 409 and "rider_not_allowed_by_lease" in applied.json()["detail"]["blockers"], applied.text
    assert "reschedule_history" not in fake.lessons.rows[0]


def test_the_proposal_is_asked_of_the_lease_at_its_proposed_time(monkeypatch):
    """The lesson is at 10:00 and the proposal moves it to 11:15 (UTC barn); a lease ending at 11:00 limits only 10:00."""
    import test_lesson_schedule_apply as apply_tests
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")
    fake, _, client = apply_tests.setup()
    fake[grants.COLLECTION].rows = [{**FAKE_LEASE, "ends_at": f"{apply_tests.DAY}T11:00:00+00:00"}]
    context = client.post(apply_tests.ROOT + "/context", json=apply_tests.SELECTION).json()
    assert "rider_not_allowed_by_lease" not in context["blockers"], context["blockers"]


def test_a_lease_signed_after_the_proposal_was_reviewed_blocks_it_and_changes_its_version(monkeypatch):
    import test_lesson_schedule_apply as apply_tests
    monkeypatch.setenv("AI_FEATURES", "assistant_lesson_schedule")
    fake, _, client = apply_tests.setup()
    pid = apply_tests.held(client)
    before = client.get(f"{apply_tests.ROOT}/{pid}/apply").json()
    assert before["can_apply"] is True
    fake[grants.COLLECTION].rows = [dict(FAKE_LEASE)]
    after = client.get(f"{apply_tests.ROOT}/{pid}/apply").json()
    assert after["can_apply"] is False and "rider_not_allowed_by_lease" in after["blockers"]
    assert after["context_version"] != before["context_version"]
    stale = client.post(f"{apply_tests.ROOT}/{pid}/apply", json={"context_version": before["context_version"], "confirm_apply": True})
    assert stale.status_code == 409 and "reschedule_history" not in fake.lessons.rows[0], stale.text


def _minor_consent(db):
    """The guardian's lesson consent the minor r_m's booking needs (as test_lesson_notices sets up)."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": "guardian_br",
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})


def test_c80_a_guardians_lease_with_lessons_covers_their_minor(client, db):
    """Founder C80 (3 Nov): a guardian's lease covers the minors they are a verified guardian of, lessons included."""
    _minor_consent(db)
    _lease(db, lessons=True, lessee="guardian_br")
    assert ok(_book(client, rider="r_m"))["horse_id"] == "h_lease"


def test_c80_a_guardians_lease_without_lessons_refuses_their_minor_as_its_lessee(client, db):
    """The covered minor is answered from the lease's own rights (lessons_not_granted), not as another rider."""
    _minor_consent(db)
    _lease(db, lessons=False, lessee="guardian_br")
    assert _refused(_book(client, rider="r_m"), "lease_lessons_not_granted")["reason"] == "lessons_not_granted"


def test_c80_what_the_minor_may_do_as_a_lesson_student_still_stands(client, db):
    """HLC (C80): the guardian's lease only adds; a lease allowing lesson students allows the minor too."""
    _minor_consent(db)
    _lease(db, lessons=False, others={"lesson_students": True}, lessee="guardian_br")
    ok(_book(client, rider="r_m"))


@pytest.mark.parametrize("named", ["minor_br", "r_m"])
def test_c80_any_identity_of_the_minor_the_lease_names_as_a_rider_stands(client, db, named):
    """The guardian's lease only adds (permits answers each identity that way): one identity of the minor the lease
    names as a rider lets them in although another is answered from the lease, which has no lessons."""
    _minor_consent(db)
    _lease(db, lessons=False, others={"named_user_ids": [named]}, lessee="guardian_br")
    ok(_book(client, rider="r_m"))
