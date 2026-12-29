"""FF-15-R010 slice 5: in-app lesson notices (founder C52; lead rulings D1-D6, 3 Nov). Real app and MongoDB.

Booked, cancelled, completed and stopped tell the rider (by the one minors policy: an adult's own login; a 13-17
rider and their guardians; under 13, the guardians only) and the trainer; a stop also tells barn management. Never
the person who acted, never the paying account, never a withheld guardian (skipped with a reason, never held).
An undone completion sends one correction to whoever was told it was completed."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
from test_lesson_booking_requests import BARN, db, forget_ada_age, guards_tia, h, ok  # noqa: F401 (db is the shared fixture)

START = (datetime.now(timezone.utc) + timedelta(days=5)).replace(hour=10, minute=0, second=0, microsecond=0).isoformat()


@pytest.fixture(autouse=True)
def _notices_on(db, monkeypatch):
    """Lesson notices are dormant until TRAINING_FEATURES names lesson_notices (lead, 3 Nov); after the db fixture's own
    switch, so both are named."""
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices")


NOTICE_FIELDS = {"notice_outbox", "notice_deliveries", "completion_notice_ref"}


def test_with_notices_off_nothing_is_owed_written_or_sent(client, db, monkeypatch):
    """The switch off (the production default): every lesson write is as it was, and no notice exists anywhere."""
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    db.horses.insert_one({"id": "h_off", "barn_id": BARN, "name": "Comet", "status": "active"})
    lesson = _book(client, user="manager_br", horse_id="h_off")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    other = _book(client, user="manager_br")
    held = _book(client, user="manager_br")
    db.lessons.update_one({"id": held["id"]}, {"$set": {"notice_outbox": [  # owed while notices were on, then switched off
        {"op": "booked", "ref": held["id"], "by": "manager_br", "at": START}]}})
    ok(client.post(f"/api/lessons/{held['id']}/cancel", headers=h("manager_br"), json={"reason": "Weather"}))
    ok(client.post(f"/api/lessons/{other['id']}/cancel", headers=h("manager_br"), json={"reason": "Weather"}))
    stop = ok(client.post(f"/api/lessons/{lesson['id']}/safety-stop", headers=h("trainer_br"),
                          json={"subject": "horse", "reason": "Lame"}))
    for lid in (lesson["id"], other["id"]):
        assert not NOTICE_FIELDS & set(db.lessons.find_one({"id": lid}))
    # what was owed before the switch went off is neither sent nor changed, and nothing new joins it
    assert [o["op"] for o in db.lessons.find_one({"id": held["id"]})["notice_outbox"]] == ["booked"]
    assert "management_notice_owed" not in db.safety_stops.find_one({"id": stop["id"]})
    assert db.notifications.count_documents({}) == 0 and db.lesson_notice_deliveries.count_documents({}) == 0
    assert _staff(client, lesson["id"])["outcome"]["notice"] == "not_sent"


def _consent(db, guardian="guardian_br"):
    db.guardian_workflow_consents.insert_one({
        "id": "consent_m", "barn_id": BARN, "student_profile_id": "s_m", "guardian_user_id": guardian,
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope("s_m", WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})


def _book(client, rider="r_a", user="trainer_br", **extra):
    return ok(client.post("/api/lessons", headers=h(user), json={"rider_id": rider, "start_time": START, "duration_min": 45,
                                                                "trainer_id": "trainer_br", **extra}))


def _told(db, lesson_id, op):
    return sorted(n["user_id"] for n in db.notifications.find({"event_id": lesson_id, "event_type": f"lesson.{op}"}))


def _record(db, lesson_id, op, ref=None):
    return db.lesson_notice_deliveries.find_one({"_id": f"{lesson_id}:{op}:{ref or lesson_id}"}) or {}


def _staff(client, lesson_id):
    return next(row for row in ok(client.get("/api/lessons", headers=h("manager_br"))) if row["id"] == lesson_id)


def test_an_adult_riders_booking_tells_the_rider_and_never_the_actor(client, db):
    lesson = _book(client)
    assert _told(db, lesson["id"], "booked") == ["rider_br"]  # the trainer booked it: not told of their own action
    row = db.lessons.find_one({"id": lesson["id"]})
    assert row["notice_outbox"] == [] and row["notice_deliveries"] == 1 and "notices" not in row
    record = _record(db, lesson["id"], "booked")
    assert record["sent"] == {"rider_br": "rider"} and record["skipped"] == 1 and record["done"] is True
    assert _staff(client, lesson["id"])["outcome"]["notice"] == "sent"
    notice = db.notifications.find_one({"event_id": lesson["id"]})
    assert notice["_id"] == f"lesson-{lesson['id']}-booked-{lesson['id']}-rider_br" and notice["link"] == "/my-lessons"


def _past_18(db, *guardians):
    """Ada is an adult, and these guardians are still linked to her from before she turned 18."""
    db.guardian_links.insert_many([{
        "id": f"gl_ada_{uid}", "barn_id": BARN, "guardian_user_id": uid, "student_profile_id": "s_a", "status": "active",
        "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]} for uid in guardians])


def _ada_pays(db, payer):
    """This person has accepted paying for Ada, by a billing responsibility that is current today."""
    db.billing_responsibilities.insert_one({
        "id": f"br_{payer}", "barn_id": BARN, "payer_user_id": payer, "rider_id": "r_a", "student_profile_id": None,
        "horse_id": None, "status": "active", "version": 1, "accepted_version": 1, "effective_from": "2026-01-01",
        "effective_through": None})


def _who_pays_unreadable(monkeypatch):
    """Who pays can't be read until the returned restore() puts the real read back."""
    from pymongo.errors import AutoReconnect
    from core import rider_billing
    real = rider_billing.accepted_payers

    async def down(*args, **kwargs):
        raise AutoReconnect("synthetic outage")
    monkeypatch.setattr(rider_billing, "accepted_payers", down)
    return lambda: monkeypatch.setattr(rider_billing, "accepted_payers", real)


@pytest.fixture(params=["policy-off", "policy-on"])
def minors_policy(request, monkeypatch):
    """COMMS_FEATURES=minor_sender_policy routes a minor's inbox row through their guardians. An adult rider and the
    guardians who still act for them are each told once, in their own words, off or on, and so are a minor and theirs."""
    if request.param == "policy-on":
        monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")
    return request.param


def _routed(db):
    """Rows the policy copied to a guardian, and its own audit rows. None of either for an adult."""
    return (db.notifications.count_documents({"guardian_copy_for": {"$exists": True}}),
            db.audit_log.count_documents({"action": "minor_communication.in_app_notice_routed"}))


def _outbox(db, lesson_id):
    return [owed["op"] for owed in db.lessons.find_one({"id": lesson_id})["notice_outbox"]]


def test_an_adult_riders_guardians_are_told_until_the_rider_takes_over_and_the_riders_own_notice_is_unchanged(
        client, db, minors_policy):
    """Turning 18 changes only the messages between a rider and their trainer (core/rider_billing)."""
    def own(lesson):
        row = db.notifications.find_one({"event_id": lesson["id"], "user_id": "rider_br"})
        return {k: v for k, v in row.items() if k not in ("_id", "id", "event_id", "occurred_at", "created_at")}
    alone = _book(client)
    assert _told(db, alone["id"], "booked") == ["rider_br"]
    _past_18(db, "guardian_br", "stranger_br")
    linked = _book(client)
    assert _told(db, linked["id"], "booked") == ["guardian_br", "rider_br", "stranger_br"]
    notice = db.notifications.find_one({"event_id": linked["id"], "user_id": "guardian_br"})
    assert notice["summary"].startswith("Ada's lesson on ") and notice["link"] == "/my-lessons"
    _ada_pays(db, "guardian_br")  # one guardian still pays part
    _ada_pays(db, "rider_br")     # and the rider takes over the billing
    after = _book(client)
    assert _told(db, after["id"], "booked") == ["guardian_br", "rider_br"]
    assert own(alone) == own(linked) == own(after)
    # A guardian who stopped is left out as someone whose link ended is: no skip is recorded about them.
    assert _record(db, after["id"], "booked")["skipped"] == 1  # the trainer, who booked it
    assert db.audit_log.count_documents({"action": "lesson.guardian_notice_skipped"}) == 0
    assert _routed(db) == (0, 0)


OPS = ("booked", "completed", "updated", "cancelled", "stopped")


def _told_of_every_event(client, db, rider):
    """The trainer books, completes, undoes, cancels and stops this rider's lessons: who was told, by event."""
    done, off, stopped = _book(client, rider=rider), _book(client, rider=rider), _book(client, rider=rider)
    ok(client.post(f"/api/lessons/{done['id']}/complete", headers=h("trainer_br"), json={}))
    ok(client.post(f"/api/lessons/{done['id']}/reopen", headers=h("trainer_br"), json={}))
    ok(client.post(f"/api/lessons/{off['id']}/cancel", headers=h("trainer_br"), json={"reason": "Weather"}))
    ok(client.post(f"/api/lessons/{stopped['id']}/safety-stop", headers=h("trainer_br"),
                   json={"subject": "rider", "reason": "Dizzy"}))
    lessons = {"booked": done, "completed": done, "updated": done, "cancelled": off, "stopped": stopped}
    return {op: _told(db, lessons[op]["id"], op) for op in OPS}


def _whose_lesson(db):
    """How the notices name the lesson, by reader. A manager's safety follow-up of a stop is not one of them."""
    events = [f"lesson.{op}" for op in OPS]
    return sorted({(n["user_id"], n["summary"].split(" on ")[0]) for n in db.notifications.find({"event_type": {"$in": events}})})


def test_an_adult_rider_and_their_guardian_are_each_told_once_of_every_lesson_event(client, db, minors_policy):
    _past_18(db, "guardian_br")
    assert _told_of_every_event(client, db, "r_a") == dict.fromkeys(OPS, ["guardian_br", "rider_br"])
    assert _whose_lesson(db) == [("guardian_br", "Ada's lesson"), ("rider_br", "Your lesson")]
    assert _routed(db) == (0, 0)


def test_a_13_to_17_rider_and_their_guardian_are_each_told_once_of_every_lesson_event(client, db, minors_policy):
    """The guardian has their own notice, so the inbox's policy sends them no copy of the rider's as well."""
    _consent(db)
    assert _told_of_every_event(client, db, "r_m") == dict.fromkeys(OPS, ["guardian_br", "minor_br"])
    assert _whose_lesson(db) == [("guardian_br", "Tia's lesson"), ("minor_br", "Your lesson")]


def _policy_on(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "minor_sender_policy")


def _copies(db):
    """The rows the inbox's policy copied to a guardian: (guardian, whose notice it is, how it names the lesson)."""
    return sorted((n["user_id"], n["guardian_copy_for"], n["summary"].split(" on ")[0])
                  for n in db.notifications.find({"guardian_copy_for": {"$exists": True}}))


def test_a_correction_whose_record_lists_the_rider_first_tells_the_guardian_once(client, db, monkeypatch):
    _policy_on(monkeypatch)
    _consent(db)
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    # MongoDB keeps the names one update adds in name order, so the ids decide which of the two comes first.
    record = f"{lesson['id']}:completed:{db.lessons.find_one({'id': lesson['id']})['completion_notice_ref']}"
    db.lesson_notice_deliveries.update_one({"_id": record}, {"$set": {"sent": {"minor_br": "rider", "guardian_br": "guardian"}}})
    assert list(db.lesson_notice_deliveries.find_one({"_id": record})["sent"]) == ["minor_br", "guardian_br"]
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert _told(db, lesson["id"], "updated") == ["guardian_br", "minor_br"] and _copies(db) == []


def _report(db, about="guardian_br"):
    db.safeguarding_reports.insert_one({"id": "sg_ln", "barn_id": BARN, "student_profile_id": "s_m", "status": "open",
                                        "guardian_notice_exception": True, "about_user_id": about})


def _guardian_too(db, uid, *scopes):
    """Another guardian of Tia's, whose link stands for these scopes."""
    db.guardian_links.insert_one({
        "id": f"gl_{uid}", "barn_id": BARN, "guardian_user_id": uid, "student_profile_id": "s_m", "status": "active",
        "consent_status": "granted", "authority_scopes": list(scopes or ("LESSON_PARTICIPATION",))})


@pytest.mark.parametrize("why", ["link-without-lessons", "withheld"])
def test_a_second_guardian_the_lesson_rule_skips_gets_no_copy_and_the_rider_is_still_told(client, db, monkeypatch, why):
    """The lesson rule decides which guardians hear of a lesson, and the inbox's policy follows it."""
    _policy_on(monkeypatch)
    _consent(db)
    if why == "withheld":
        _guardian_too(db, "stranger_br")
        _report(db, "stranger_br")
    else:
        _guardian_too(db, "stranger_br", "COMMUNICATION")
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "minor_br"] and _copies(db) == []
    record = _record(db, lesson["id"], "booked")
    assert (record["sent"], record["skipped"]) == ({"guardian_br": "guardian", "minor_br": "rider"}, 2)  # and the trainer


def test_a_guardian_only_another_barns_record_names_gets_the_inboxs_copy_and_the_rider_is_told(client, db, monkeypatch):
    """Ada is an adult by this barn's records and 13 to 17 by another's. The lesson rule never weighed the guardian who
    is only on the other barn's record, so the inbox's policy copies them the notice, a completion and its correction
    alike. The guardian told here, who is on both, gets no copy."""
    _policy_on(monkeypatch)
    _past_18(db, "guardian_br")
    db.student_profiles.insert_one({"id": "s_away", "barn_id": "barn_away", "minor_status": "minor_13_to_17",
                                    "linked_user_id": "rider_br"})
    db.guardian_links.insert_many([{
        "id": f"gl_away_{uid}", "barn_id": "barn_away", "guardian_user_id": uid, "student_profile_id": "s_away",
        "status": "active", "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]}
        for uid in ("guardian_br", "stranger_br")])
    lesson = _book(client)
    for number, op in enumerate(("booked", "completed", "updated"), 1):
        if op != "booked":
            route = "complete" if op == "completed" else "reopen"
            ok(client.post(f"/api/lessons/{lesson['id']}/{route}", headers=h("trainer_br"), json={}))
        assert _told(db, lesson["id"], op) == ["guardian_br", "rider_br", "stranger_br"]
        assert _copies(db) == [("stranger_br", "rider_br", "Your lesson")] * number
    assert _record(db, lesson["id"], "booked")["sent"] == {"guardian_br": "guardian", "rider_br": "rider"}


@pytest.mark.parametrize("why", ["link-without-lessons", "withheld"])
def test_when_the_only_guardian_is_skipped_nobody_gets_a_copy_and_the_minor_is_not_told_alone(client, db, monkeypatch, why):
    _policy_on(monkeypatch)
    _consent(db)
    lesson = _book(client, rider="r_m")
    if why == "withheld":
        _report(db)
    else:
        db.guardian_links.update_one({"id": "gl"}, {"$set": {"authority_scopes": ["COMMUNICATION"]}})
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("trainer_br"), json={"reason": "Weather"}))
    assert _told(db, lesson["id"], "cancelled") == [] and _copies(db) == []
    assert "sent" not in _record(db, lesson["id"], "cancelled")


def test_a_guardian_who_cancels_counts_as_told_so_the_minor_hears_of_it(client, db, monkeypatch, minors_policy):
    """Their only guardian is never told of their own action, by the lesson rule or by a copy, and the rider is told."""
    monkeypatch.setenv("TRAINING_FEATURES", "lessons,lesson_notices,client_cancel")
    _consent(db)
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/my-lessons/{lesson['id']}/cancel", headers=h("guardian_br"), json={"request_id": "ln-family-1"}))
    assert db.lessons.find_one({"id": lesson["id"]})["cancelled_by_user_id"] == "guardian_br"
    assert _told(db, lesson["id"], "cancelled") == ["minor_br", "trainer_br"] and _copies(db) == []


def test_a_guardian_who_books_their_childs_lesson_is_told_nothing_and_everyone_else_once(client, db, minors_policy):
    _consent(db)
    _guardian_too(db, "manager_br")
    lesson = _book(client, rider="r_m", user="manager_br")
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "minor_br", "trainer_br"] and _copies(db) == []
    assert _record(db, lesson["id"], "booked")["sent"] == {
        "guardian_br": "guardian", "minor_br": "rider", "trainer_br": "trainer"}


def test_a_guardian_who_made_the_change_is_never_recorded_as_told_so_no_correction_reaches_them(client, db, monkeypatch):
    """They count as told only while the rider's notice is written. A correction goes to those who were told."""
    _policy_on(monkeypatch)
    _consent(db)
    _guardian_too(db, "manager_br")
    lesson = _book(client, rider="r_m", user="manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    ref = db.lessons.find_one({"id": lesson["id"]})["completion_notice_ref"]
    assert set(_record(db, lesson["id"], "completed", ref)["sent"]) == {"guardian_br", "minor_br", "trainer_br"}
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert db.notifications.count_documents({"user_id": "manager_br"}) == 0


@pytest.mark.parametrize("who", ["linked-after-it", "completed-it"])
def test_a_correction_reaches_the_rider_and_not_a_guardian_who_was_never_told_of_the_completion(client, db, minors_policy, who):
    """A guardian linked after the completion, or one who completed the lesson themselves, gets neither the correction nor
    a copy of the rider's. The guardian who was told of it gets theirs, and so does the rider."""
    _consent(db)
    completed_by = "trainer_br"
    if who == "completed-it":
        _guardian_too(db, "manager_br")
        completed_by = "manager_br"
    lesson = _book(client, rider="r_m", user=completed_by)
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h(completed_by), json={}))
    if who == "linked-after-it":
        _guardian_too(db, "stranger_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert _told(db, lesson["id"], "updated") == ["guardian_br", "minor_br"] and _copies(db) == []


@pytest.mark.parametrize("why", ["link-ended", "withheld"])
def test_a_minors_correction_isnt_sent_when_no_guardian_told_of_the_completion_can_be_told_now(client, db, minors_policy, why):
    """Their one guardian was told of the completion and can't be told of the correction. Another, linked since, was never
    told of the completion. No guardian is told of the correction, so the rider isn't either, with the policy off or on."""
    _consent(db)
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    ref = db.lessons.find_one({"id": lesson["id"]})["completion_notice_ref"]
    assert set(_record(db, lesson["id"], "completed", ref)["sent"]) == {"guardian_br", "minor_br"}
    _guardian_too(db, "stranger_br")
    if why == "withheld":
        _report(db)
    else:
        db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert _told(db, lesson["id"], "updated") == [] and _copies(db) == []
    record = _record(db, lesson["id"], "updated", ref)
    assert (record.get("sent"), record["skipped"], record["done"]) == (None, 2, True) and _outbox(db, lesson["id"]) == []


@pytest.mark.parametrize("manager_is", ["still-their-guardian", "link-ended", "withheld"])
def test_whoever_undoes_the_completion_counts_as_the_riders_guardian_only_while_they_are_one(client, db, minors_policy, manager_is):
    """The manager is a guardian too, and was told of the completion. The other guardian who was told of it is one no
    longer. When the manager undoes it, the rider is told only if the manager may still be told of the rider's lessons."""
    _consent(db)
    _guardian_too(db, "manager_br")
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    assert _told(db, lesson["id"], "completed") == ["guardian_br", "manager_br", "minor_br"]
    _guardian_too(db, "stranger_br")
    ended = ["guardian_br"] + (["manager_br"] if manager_is == "link-ended" else [])
    db.guardian_links.update_many({"guardian_user_id": {"$in": ended}}, {"$set": {"status": "revoked"}})
    if manager_is == "withheld":
        _report(db, "manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    assert _told(db, lesson["id"], "updated") == (["minor_br"] if manager_is == "still-their-guardian" else [])
    assert _copies(db) == []


def test_whoever_undoes_the_completion_gets_no_copy_when_only_another_barns_record_names_them_a_guardian(client, db, monkeypatch):
    """Ada is an adult here and a minor by another barn's record, whose guardian is this barn's manager. The manager gets
    the inbox's copy of the completion, and none of their own undo. Ada is told of both."""
    _policy_on(monkeypatch)
    db.student_profiles.insert_one({"id": "s_x", "barn_id": "barn_x", "minor_status": "minor_13_to_17", "linked_user_id": "rider_br"})
    db.guardian_links.insert_one({
        "id": "gl_x", "barn_id": "barn_x", "guardian_user_id": "manager_br", "student_profile_id": "s_x", "status": "active",
        "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    lesson = _book(client)
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    assert _told(db, lesson["id"], "completed") == ["manager_br", "rider_br"]
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    assert _told(db, lesson["id"], "updated") == ["rider_br"]


def test_a_correction_stays_owed_when_who_is_withheld_cannot_be_read_for_the_guardian_undoing_it(
        client, db, monkeypatch, minors_policy):
    """The manager, the rider's only guardian now, undoes the completion. Whether they may still be told can't be read, so
    the rider isn't told yet. The retry sends it."""
    from core import lesson_notices, safeguarding
    real_family, real_cases, reads = lesson_notices._rider_audience, safeguarding.notice_cases, []

    async def down(*args, **kwargs):
        raise RuntimeError("reports unreadable")

    async def second_read_fails(*args, **kwargs):
        reads.append(1)
        monkeypatch.setattr(safeguarding, "notice_cases", down if len(reads) == 2 else real_cases)
        return await real_family(*args, **kwargs)
    _consent(db)
    _guardian_too(db, "manager_br")
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})
    monkeypatch.setattr(lesson_notices, "_rider_audience", second_read_fails)
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    assert len(reads) == 2 and _told(db, lesson["id"], "updated") == [] and _outbox(db, lesson["id"]) == ["updated"]
    _sweep(db)
    assert _told(db, lesson["id"], "updated") == ["minor_br"] and _outbox(db, lesson["id"]) == []


def test_a_guardian_the_inbox_gives_no_notice_of_their_own_still_gets_the_riders_copy(client, db, monkeypatch):
    """Their own age isn't recorded, so the inbox holds the guardian's own notice. The lesson rule allows them, so they
    get the usual copy of the rider's notice, and the rider is told."""
    _policy_on(monkeypatch)
    _consent(db, "rider_br")
    forget_ada_age(db)
    db.users.update_one({"id": "rider_br"}, {"$unset": {"minor_status": ""}})
    guards_tia(db, "rider_br")
    db.guardian_links.update_one({"id": "gl"}, {"$set": {"status": "revoked"}})   # they are the only guardian
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == ["minor_br", "rider_br"]
    assert _copies(db) == [("rider_br", "minor_br", "Your lesson")]
    record = _record(db, lesson["id"], "booked")
    assert record["sent"] == {"minor_br": "rider"} and record["skipped"] == 2   # the trainer, and the guardian's own


def test_a_minor_trainers_notice_is_still_copied_to_a_guardian_told_of_the_rider(client, db, monkeypatch):
    """What the guardian was told about their rider says nothing of the notice their other minor gets as the trainer."""
    _policy_on(monkeypatch)
    _consent(db)
    db.users.update_one({"id": "trainer_br"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.student_profiles.insert_one({"id": "s_t", "barn_id": BARN, "minor_status": "minor_13_to_17", "linked_user_id": "trainer_br"})
    db.guardian_links.insert_one({
        "id": "gl_t", "barn_id": BARN, "guardian_user_id": "guardian_br", "student_profile_id": "s_t", "status": "active",
        "consent_status": "granted", "authority_scopes": ["LESSON_PARTICIPATION"]})
    lesson = _book(client, rider="r_m", user="manager_br")
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "guardian_br", "minor_br", "trainer_br"]
    assert _copies(db) == [("guardian_br", "trainer_br", "The lesson with Tia")]


def test_a_guardian_whose_own_notice_was_not_written_is_told_by_the_retry(client, db, monkeypatch, minors_policy):
    """With the policy on, the minor isn't told alone: they too are told only by the retry."""
    from core import lesson_notices
    _consent(db)
    real = lesson_notices._write

    async def guardians_fail(db_, notice):
        if notice["user_id"] == "guardian_br":
            raise RuntimeError("inbox down")
        return await real(db_, notice)
    monkeypatch.setattr(lesson_notices, "_write", guardians_fail)
    lesson = _book(client, rider="r_m")
    at_once = {} if minors_policy == "policy-on" else {"minor_br": "rider"}
    assert _told(db, lesson["id"], "booked") == list(at_once) and _outbox(db, lesson["id"]) == ["booked"]
    assert _record(db, lesson["id"], "booked").get("sent", {}) == at_once
    monkeypatch.setattr(lesson_notices, "_write", real)
    _sweep(db)
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "minor_br"] and _outbox(db, lesson["id"]) == []
    assert _record(db, lesson["id"], "booked")["sent"] == {"guardian_br": "guardian", "minor_br": "rider"}
    assert _copies(db) == []


def test_a_notice_the_inbox_holds_counts_as_skipped_and_is_never_corrected(client, db, monkeypatch):
    """An adult by this barn's records whom another barn's record says is a minor, with no guardian to copy: the inbox
    holds the rider's notice, so nobody was told of the completion and undoing it corrects no one."""
    _policy_on(monkeypatch)
    db.riders.insert_one({"id": "r_elsewhere", "barn_id": "barn_elsewhere", "full_name": "Ada", "user_id": "rider_br",
                          "minor_status": "minor_13_to_17"})
    lesson = _book(client)
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    ref = db.lessons.find_one({"id": lesson["id"]})["completion_notice_ref"]
    for record in (_record(db, lesson["id"], "booked"), _record(db, lesson["id"], "completed", ref)):
        assert (record.get("sent"), record["skipped"], record["done"]) == (None, 2, True)  # the rider, and the actor
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert _record(db, lesson["id"], "updated", ref) == {} and _outbox(db, lesson["id"]) == []
    assert db.notifications.count_documents({}) == 0


def test_a_rider_the_inbox_reads_as_under_13_counts_as_skipped_and_the_correction_goes_to_the_guardian(client, db, monkeypatch):
    """13 to 17 by this barn's records and under 13 by their own login: the inbox leaves the notice to the guardian, who
    has their own."""
    _policy_on(monkeypatch)
    _consent(db)
    db.users.update_one({"id": "minor_br"}, {"$set": {"minor_status": "under_13"}})
    lesson = _book(client, rider="r_m")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("trainer_br"), json={}))
    ref = db.lessons.find_one({"id": lesson["id"]})["completion_notice_ref"]
    assert _record(db, lesson["id"], "completed", ref)["sent"] == {"guardian_br": "guardian"}
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("trainer_br"), json={}))
    assert [_told(db, lesson["id"], op) for op in ("booked", "completed", "updated")] == [["guardian_br"]] * 3
    assert _copies(db) == []


def test_the_rule_for_an_adult_rider_is_still_their_own_notice_and_the_audience_adds_the_guardians(db):
    """The rule alone, then who it tells: the stricter of the two records still decides, so a rider row that says 13 to 17
    keeps the minor's rule (told only beside a guardian)."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import lesson_notices
    from core.minor_communication import RULE_DIRECT, RULE_GUARDIAN_COPY

    def read():
        async def run():
            mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                store = mongo[db.name]
                rider = await store.riders.find_one({"id": "r_a"}, {"_id": 0})
                return (await lesson_notices._rule(store, rider),
                        await lesson_notices._rider_audience(store, {"rider_id": "r_a", "barn_id": BARN}))
            finally:
                mongo.close()
        return asyncio.run(run())
    rider, guardian = {"rider_br": ("rider", None)}, {"guardian_br": ("guardian", None)}
    assert read() == (RULE_DIRECT, (rider, {}, False, "Ada"))
    _past_18(db, "guardian_br")
    assert read() == (RULE_DIRECT, ({**guardian, **rider}, {}, False, "Ada"))
    _ada_pays(db, "rider_br")
    assert read() == (RULE_DIRECT, (rider, {}, False, "Ada"))
    db.riders.update_one({"id": "r_a"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert read() == (RULE_GUARDIAN_COPY, ({"rider_br": ("rider", "no_guardian_copy")}, {}, False, "Ada"))


def test_when_who_pays_cannot_be_read_the_rider_is_told_at_once_and_the_guardian_by_the_retry(
        client, db, monkeypatch, minors_policy):
    _past_18(db, "guardian_br")
    restore = _who_pays_unreadable(monkeypatch)
    lesson = _book(client)
    assert _told(db, lesson["id"], "booked") == ["rider_br"] and _outbox(db, lesson["id"]) == ["booked"]
    _sweep(db)
    assert _told(db, lesson["id"], "booked") == ["rider_br"] and _outbox(db, lesson["id"]) == ["booked"]  # still unread
    restore()
    _sweep(db)
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "rider_br"] and _outbox(db, lesson["id"]) == []


def test_a_protected_report_withholds_an_adults_guardian_and_never_holds_up_the_rider(
        client, db, monkeypatch, minors_policy):
    from core import safeguarding
    real = safeguarding.notice_cases

    async def down(*args, **kwargs):
        raise RuntimeError("reports unreadable")
    monkeypatch.setattr(safeguarding, "notice_cases", down)
    alone = _book(client)  # an adult with no guardian: who is withheld doesn't matter, so nothing stays owed
    assert _told(db, alone["id"], "booked") == ["rider_br"] and _outbox(db, alone["id"]) == []
    monkeypatch.setattr(safeguarding, "notice_cases", real)
    _past_18(db, "guardian_br", "stranger_br")
    db.safeguarding_reports.insert_one({"id": "sg_ada", "barn_id": BARN, "student_profile_id": "s_a", "status": "open",
                                        "guardian_notice_exception": True, "about_user_id": "guardian_br"})
    lesson = _book(client)
    assert _told(db, lesson["id"], "booked") == ["rider_br", "stranger_br"] and _outbox(db, lesson["id"]) == []


def test_a_managers_booking_tells_the_trainer_and_the_rider(client, db):
    lesson = _book(client, user="manager_br")
    assert _told(db, lesson["id"], "booked") == ["rider_br", "trainer_br"]


def test_the_paying_account_is_not_told(client, db):
    db.users.insert_one({"id": "payer_br", "email": "payer@example.test", "full_name": "Payer", "role": "parent",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active"})
    db.riders.update_one({"id": "r_a"}, {"$set": {"account_user_id": "payer_br"}})
    lesson = _book(client)
    assert "payer_br" not in _told(db, lesson["id"], "booked")


def test_a_13_to_17_rider_and_their_guardian_are_told(client, db):
    _consent(db)
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == ["guardian_br", "minor_br"]
    guardian = db.notifications.find_one({"event_id": lesson["id"], "user_id": "guardian_br"})
    assert guardian["summary"].startswith("Tia's lesson")


def test_an_under_13_rider_is_not_told_and_their_guardian_is(client, db):
    _consent(db)
    db.student_profiles.update_one({"id": "s_m"}, {"$set": {"minor_status": "under_13"}})
    db.riders.update_one({"id": "r_m"}, {"$set": {"minor_status": "under_13"}})
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == ["guardian_br"]


def test_a_withheld_guardian_is_skipped_unseen_by_staff_and_the_minor_is_not_told_alone(client, db):
    """HLF-115/C48: the case guardian is skipped with a case row (counts only); canon §27: with no guardian told, the
    13-17 rider gets no copy alone. Nothing on the lesson row or in a staff read says who was skipped or why."""
    _consent(db)
    _report(db)
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == []
    assert db.audit_log.count_documents({"action": "safeguarding.guardian_notice_held", "resource_id": "sg_ln"}) == 1
    row = db.lessons.find_one({"id": lesson["id"]})
    assert row["notice_outbox"] == [] and _record(db, lesson["id"], "booked")["skipped"] == 3  # guardian, minor, the booking trainer
    staff = client.get("/api/lessons", headers=h("manager_br"))
    assert "guardian_notice_exception" not in staff.text and "no_guardian_copy" not in staff.text
    assert "guardian_br" not in str({k: v for k, v in row.items() if k != "_id"})


def test_the_stricter_record_decides_a_minors_copy(client, db):
    _consent(db)
    db.riders.update_one({"id": "r_m"}, {"$set": {"minor_status": "under_13"}})  # the profile still says 13 to 17
    lesson = _book(client, rider="r_m")
    assert _told(db, lesson["id"], "booked") == ["guardian_br"]


def test_a_trainer_whose_account_is_not_current_is_not_told(client, db):
    lesson = _book(client, user="manager_br")   # a lesson can't be booked for them, so they stop being current after it
    db.users.update_one({"id": "trainer_br"}, {"$set": {"role_status": "pending_review"}})
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json={"reason": "Rider unwell", "request_id": "ln-not-current"}))
    assert _told(db, lesson["id"], "cancelled") == ["rider_br"]


def test_a_cancellation_tells_rider_and_trainer_once_even_when_retried(client, db):
    lesson = _book(client, user="manager_br")
    body = {"reason": "Rider unwell", "request_id": "ln-cancel-1"}
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))  # a retry
    assert _told(db, lesson["id"], "cancelled") == ["rider_br", "trainer_br"]
    assert db.notifications.count_documents({"event_id": lesson["id"], "event_type": "lesson.cancelled"}) == 2


def test_a_notice_that_could_not_be_written_stays_owed_and_a_retry_sends_it(client, db, monkeypatch):
    from core import lesson_notices
    lesson = _book(client, user="manager_br")
    original = lesson_notices._rider_audience

    async def down(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(lesson_notices, "_rider_audience", down)
    body = {"reason": "Weather", "request_id": "ln-cancel-2"}
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))  # the cancel itself stands
    assert _told(db, lesson["id"], "cancelled") == []
    assert _staff(client, lesson["id"])["outcome"]["notice"] == "owed"
    monkeypatch.setattr(lesson_notices, "_rider_audience", original)
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))  # the replay delivers it
    assert _told(db, lesson["id"], "cancelled") == ["rider_br", "trainer_br"]
    assert _staff(client, lesson["id"])["outcome"]["notice"] == "sent"


def test_one_recipients_failed_write_keeps_the_whole_notice_owed_and_writes_none_twice(client, db, monkeypatch):
    from core import lesson_notices
    lesson = _book(client, user="manager_br")
    original = lesson_notices._write

    async def flaky(db_, notice):
        if notice["user_id"] == "trainer_br":
            raise RuntimeError("write refused")
        await original(db_, notice)
    monkeypatch.setattr(lesson_notices, "_write", flaky)
    body = {"reason": "Weather", "request_id": "ln-cancel-3"}
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))
    assert _told(db, lesson["id"], "cancelled") == ["rider_br"]
    row = db.lessons.find_one({"id": lesson["id"]})
    assert [o["op"] for o in row["notice_outbox"]] == ["cancelled"]
    assert _record(db, lesson["id"], "cancelled")["sent"] == {"rider_br": "rider"} and not _record(db, lesson["id"], "cancelled").get("done")
    monkeypatch.setattr(lesson_notices, "_write", original)
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json=body))
    assert _told(db, lesson["id"], "cancelled") == ["rider_br", "trainer_br"]  # the rider's notice is not written twice
    assert db.lessons.find_one({"id": lesson["id"]})["notice_outbox"] == []


def test_an_undone_completion_corrects_whoever_was_told(client, db):
    lesson = _book(client, user="manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    assert _told(db, lesson["id"], "completed") == ["rider_br", "trainer_br"]
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={"reason": "Wrong lesson"}))
    assert _told(db, lesson["id"], "updated") == ["rider_br", "trainer_br"]
    assert db.notifications.find_one({"event_id": lesson["id"], "event_type": "lesson.updated"})["title"] == "Lesson record updated"


def test_an_undone_completion_no_one_was_told_of_sends_nothing(client, db):
    lesson = _book(client, user="manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    db.notifications.delete_many({"event_type": "lesson.completed"})
    db.lesson_notice_deliveries.delete_many({})
    db.lessons.update_one({"id": lesson["id"]}, {"$set": {"completion_notice_ref": "owed-ref", "notice_outbox": [
        {"op": "completed", "ref": "owed-ref", "by": "manager_br", "at": START}]}})  # completion notice still owed
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    row = db.lessons.find_one({"id": lesson["id"]})
    assert row["notice_outbox"] == [] and _told(db, lesson["id"], "updated") == [] and _told(db, lesson["id"], "completed") == []


def test_the_correction_reaches_only_those_who_may_still_be_told(client, db):
    """A guardian withheld after being told of the completion gets no correction (and so, by canon §27, nor does the
    13-17 rider alone); the trainer still does."""
    _consent(db)
    lesson = _book(client, rider="r_m", user="manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    assert _told(db, lesson["id"], "completed") == ["guardian_br", "minor_br", "trainer_br"]
    _report(db)
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json={}))
    assert _told(db, lesson["id"], "updated") == ["trainer_br"]


def test_a_correction_during_a_safeguarding_outage_stays_owed_until_it_can_be_checked(client, db, monkeypatch):
    from core import safeguarding
    _consent(db)
    lesson = _book(client, rider="r_m", user="manager_br")
    ok(client.post(f"/api/lessons/{lesson['id']}/complete", headers=h("manager_br"), json={}))
    real = safeguarding.notice_cases

    async def down(*args, **kwargs):
        raise RuntimeError("reports unreadable")
    monkeypatch.setattr(safeguarding, "notice_cases", down)
    body = {"reason": "Wrong lesson", "request_id": "ln-reopen-1"}
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json=body))
    assert _told(db, lesson["id"], "updated") == ["trainer_br"]  # the guardians' side waits until it can be checked
    assert [o["op"] for o in db.lessons.find_one({"id": lesson["id"]})["notice_outbox"]] == ["updated"]
    monkeypatch.setattr(safeguarding, "notice_cases", real)
    ok(client.post(f"/api/lessons/{lesson['id']}/reopen", headers=h("manager_br"), json=body))  # the replay delivers it
    assert _told(db, lesson["id"], "updated") == ["guardian_br", "minor_br", "trainer_br"]


def test_a_stop_tells_rider_trainer_and_management_without_its_reason(client, db):
    db.horses.insert_one({"id": "h_ln", "barn_id": BARN, "name": "Comet", "status": "active"})
    lesson = _book(client, user="manager_br", horse_id="h_ln")
    stop = ok(client.post(f"/api/lessons/{lesson['id']}/safety-stop", headers=h("trainer_br"),
                          json={"subject": "horse", "reason": "PRIVATE bolted at the gate"}))
    assert "management_notice_owed" not in stop
    assert _told(db, lesson["id"], "stopped") == ["rider_br"]  # the trainer raised it
    told = list(db.notifications.find({"event_type": "lesson.stopped"})) + list(db.notifications.find({"event_type": "lesson.safety_stop"}))
    assert all("PRIVATE" not in n["title"] + n["summary"] for n in told)
    assert sorted(n["user_id"] for n in db.notifications.find({"event_id": stop["id"], "event_type": "lesson.safety_stop"})) == ["manager_br"]
    assert "management_notice_owed" not in db.safety_stops.find_one({"id": stop["id"]})


def test_a_stop_on_a_completed_lesson_tells_management_only(client, db):
    db.horses.insert_one({"id": "h_ln", "barn_id": BARN, "name": "Comet", "status": "active"})
    lesson = _book(client, user="manager_br", horse_id="h_ln")
    db.lessons.update_one({"id": lesson["id"]}, {"$set": {"completed": True, "status": "completed"}})
    stop = ok(client.post(f"/api/lessons/{lesson['id']}/safety-stop", headers=h("trainer_br"),
                          json={"subject": "horse", "reason": "Lame after"}))
    assert _told(db, lesson["id"], "stopped") == []
    assert db.notifications.count_documents({"event_id": stop["id"], "event_type": "lesson.safety_stop"}) == 1


def test_an_approved_request_books_and_tells_like_any_booking(client, db):
    from test_lesson_booking_requests import ask, decide, opening as _opening  # noqa: F401
    today = datetime.now(timezone.utc).date()  # one date for the opening and the request: the run can cross midnight
    day = today + timedelta(days=3)
    made = ok(client.post("/api/lesson-openings", headers=h("trainer_br"), json={
        "request_id": "ln-open-1", "weekday": day.weekday(), "start": "10:00",
        "duration_min": 45, "valid_from": today.isoformat(), "audience": {"kind": "all_riders"},
        "notice_hours": 24, "horizon_days": 14}))
    req = ok(ask(client, made, day=day))
    done = ok(decide(client, req, user="manager_br", decision="approve"))
    assert _told(db, done["lesson_id"], "booked") == ["rider_br", "trainer_br"]


def _sweep(db, **kwargs):
    """Run the background retry (slice 5b) against this test's database."""
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import lesson_notices

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await lesson_notices.sweep(mongo[db.name], **kwargs)
        finally:
            mongo.close()
    return asyncio.run(run())


def _fail_writes(monkeypatch):
    """Every notice write fails until the returned restore() puts the real one back (by hand: monkeypatch.undo()
    would also drop the fixtures' environment)."""
    from core import lesson_notices
    real = lesson_notices._write

    async def refused(db_, notice):
        raise RuntimeError("write refused")
    monkeypatch.setattr(lesson_notices, "_write", refused)
    return lambda: monkeypatch.setattr(lesson_notices, "_write", real)


def test_the_background_retry_sends_what_is_still_owed_once(client, db, monkeypatch):
    lesson = _book(client, user="manager_br")
    restore = _fail_writes(monkeypatch)
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json={"reason": "Weather"}))
    assert _told(db, lesson["id"], "cancelled") == [] and _staff(client, lesson["id"])["outcome"]["notice"] == "owed"
    restore()
    counts = _sweep(db)
    assert (counts["lessons"], counts["sent"], counts["failed"]) == (1, 2, 0)
    assert _told(db, lesson["id"], "cancelled") == ["rider_br", "trainer_br"]
    assert _sweep(db)["lessons"] == 0  # nothing left owed: no second write
    assert db.notifications.count_documents({"event_id": lesson["id"], "event_type": "lesson.cancelled"}) == 2


def test_the_background_retry_tells_management_of_a_stop_once(client, db, monkeypatch):
    db.horses.insert_one({"id": "h_rt", "barn_id": BARN, "name": "Comet", "status": "active"})
    lesson = _book(client, user="manager_br", horse_id="h_rt")
    restore = _fail_writes(monkeypatch)
    stop = ok(client.post(f"/api/lessons/{lesson['id']}/safety-stop", headers=h("trainer_br"),
                          json={"subject": "horse", "reason": "Lame"}))
    assert db.safety_stops.find_one({"id": stop["id"]})["management_notice_owed"] is True
    restore()
    counts = _sweep(db)
    assert counts["stops"] == 1 and "management_notice_owed" not in db.safety_stops.find_one({"id": stop["id"]})
    assert db.notifications.count_documents({"event_id": stop["id"], "event_type": "lesson.safety_stop"}) == 1
    assert _sweep(db)["stops"] == 0


def test_the_background_retry_does_nothing_while_notices_are_off(client, db, monkeypatch):
    lesson = _book(client, user="manager_br")
    db.lessons.update_one({"id": lesson["id"]}, {"$set": {"notice_outbox": [
        {"op": "cancelled", "ref": lesson["id"], "by": "manager_br", "at": START}]}})
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    assert _sweep(db) == {"lessons": 0, "stops": 0, "sent": 0, "failed": 0, "owed": 0, "stuck": 0}
    assert [o["op"] for o in db.lessons.find_one({"id": lesson["id"]})["notice_outbox"]] == ["cancelled"]
    assert _told(db, lesson["id"], "cancelled") == []


def test_the_background_retry_takes_the_oldest_owed_first_in_a_bounded_batch(client, db):
    ids = []
    for n, at in enumerate(("2026-11-01T09:00:00+00:00", "2026-11-01T08:00:00+00:00", "2026-11-01T10:00:00+00:00")):
        lesson = _book(client, user="manager_br")
        db.lessons.update_one({"id": lesson["id"]}, {"$set": {"notice_outbox": [
            {"op": "cancelled", "ref": f"r{n}", "by": "manager_br", "at": at}]}})
        ids.append(lesson["id"])
    assert _sweep(db, limit=2)["lessons"] == 2
    owed = {row["id"] for row in db.lessons.find({"notice_outbox.0": {"$exists": True}})}
    assert owed == {ids[2]}  # 08:00 and 09:00 first; 10:00 waits for the next tick


def test_rows_that_stay_owed_rotate_behind_newer_ones_and_show_as_stuck(client, db, monkeypatch):
    """Two old lessons whose notices cannot be written for now fill a batch of two once; then the newer lesson goes
    out first, and the stuck rows are counted for the job to report."""
    from core import lesson_notices
    real = lesson_notices._write
    stuck_ids, ats = [], ("2026-11-01T08:00:00+00:00", "2026-11-01T09:00:00+00:00", "2026-11-01T10:00:00+00:00")
    for n, at in enumerate(ats):
        lesson = _book(client, user="manager_br")
        db.lessons.update_one({"id": lesson["id"]}, {"$set": {"notice_outbox": [
            {"op": "cancelled", "ref": f"s{n}", "by": "manager_br", "at": at}]}})
        stuck_ids.append(lesson["id"])
    newer = stuck_ids.pop()

    async def blocked(db_, notice):
        if notice["event_id"] in stuck_ids:
            raise RuntimeError("store refuses these")
        await real(db_, notice)
    monkeypatch.setattr(lesson_notices, "_write", blocked)
    first = _sweep(db, limit=2)
    assert (first["lessons"], first["stuck"]) == (2, 0) and _told(db, newer, "cancelled") == []
    second = _sweep(db, limit=2)
    assert _told(db, newer, "cancelled") == ["rider_br", "trainer_br"]  # not starved by the two stuck rows
    assert second["stuck"] == 1  # the stuck row tried again this tick is reported


def test_a_lesson_once_stuck_then_delivered_starts_untried_for_its_next_notice(client, db, monkeypatch):
    from core import lesson_notices
    lesson = _book(client, user="manager_br")
    restore = _fail_writes(monkeypatch)
    ok(client.post(f"/api/lessons/{lesson['id']}/cancel", headers=h("manager_br"), json={"reason": "Weather"}))
    _sweep(db)  # tried and still owed: stamped
    assert db.lessons.find_one({"id": lesson["id"]}).get(lesson_notices.TRIED)
    restore()
    _sweep(db)  # delivered: the stamp is cleared
    assert lesson_notices.TRIED not in db.lessons.find_one({"id": lesson["id"]})
    db.lessons.update_one({"id": lesson["id"]}, {"$set": {"notice_outbox": [
        {"op": "cancelled", "ref": "later", "by": "manager_br", "at": START}]}})  # a later notice
    _fail_writes(monkeypatch)
    assert _sweep(db)["stuck"] == 0  # its first failure is not reported as stuck


def test_an_unreadable_outbox_entry_is_dropped_not_kept_owed(client, db):
    lesson = _book(client, user="manager_br")
    db.lessons.update_one({"id": lesson["id"]}, {"$set": {"notice_outbox": [{"op": "mystery", "ref": "x", "at": START}]}})
    _sweep(db)
    assert db.lessons.find_one({"id": lesson["id"]})["notice_outbox"] == []


def test_a_family_never_reads_the_notice_bookkeeping(client, db):
    lesson = _book(client)
    family = next(row for row in ok(client.get("/api/lessons", headers=h("rider_br"))) if row["id"] == lesson["id"])
    assert "notice_outbox" not in family and "notices" not in family and "notice" not in family["outcome"]
