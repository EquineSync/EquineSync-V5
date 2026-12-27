"""#1780, the fourth family's second slice (the acting lead's decision of 7 Dec on #1780): delegated authority reaches
no further than the delegator's own, for lessons and training sessions.

With ``IDENTITY_FEATURES=delegated_reach``, someone who holds ``training:write`` only by delegation needs it for every
horse a lesson or training session names (its horse, its substitute horse and the horse actually ridden), before and
after the change, each judged on its own (``core.delegation.require_for_horse_ids``). That covers booking, cancelling,
substituting, completing, rescheduling, reopening, recording what happened, and the Lessons screen's commands. So a
delegate does nothing to a lesson or session on a horse their delegator was removed from, and a delegator demoted to a
role without the capability passes on nothing, for a lesson with no horse too. Someone who holds ``training:write`` by
role is not asked, and the existing trainer, assignment and cover rules stay as they are.

Real app and MongoDB, with synthetic people, horses, riders, lessons and sessions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.auth import create_token

BARN = "barn_lessons_reach"
TRAINING = "training:write"
USERS = {"owner_f": "horse_owner", "mgr": "barn_manager", "tr_removed": "trainer", "tr_other": "trainer",
         "tr_demoted": "trainer", "tr_x": "trainer", "groom_d": "groom", "groom_self": "groom",
         "ws_d": "working_student"}
REFUSED = "Insufficient permissions"   # core.permissions.require's refusal, word for word
COMET, DASHER, SWAP = "h_fenced", "h_open", "h_swap"


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}"}


def _at(day, hour):
    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).replace(hour=hour).isoformat()


def _future(hour):
    return _at(datetime.now(timezone.utc).date() + timedelta(days=3), hour)


def _past(hour):
    return _at(datetime.now(timezone.utc).date() - timedelta(days=1), hour)


def _iso():
    return datetime.now(timezone.utc).isoformat()


LESSONS = {   # id: (horse, start hour, extra fields)
    "l_comet": (COMET, 9, {}),
    "l_dasher": (DASHER, 11, {}),
    "l_sub_comet": (DASHER, 13, {"substitute_horse_id": COMET, "substitute_horse_name": "Comet",
                                 "substitution_state": "substituted"}),
    "l_none": (None, 15, {}),
}
TRAININGS = {"t_comet": (COMET, {}), "t_dasher": (DASHER, {}),
             "t_sub_comet": (DASHER, {"substitute_horse_id": COMET, "substitute_horse_name": "Comet"})}


@pytest.fixture
def db(isolated_app_database, monkeypatch):
    """Comet is the horse tr_removed and groom_self were removed from."""
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": BARN, "status": "active", "timezone": "UTC"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.title(), "role": role,
                             "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult"})
    db.horses.insert_many([
        {"id": COMET, "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "owner_f",
         "removed_custodian_user_ids": ["tr_removed", "groom_self"]},
        {"id": DASHER, "barn_id": BARN, "name": "Dasher", "status": "active", "owner_user_id": "owner_f"},
        {"id": SWAP, "barn_id": BARN, "name": "Swap", "status": "active", "owner_user_id": "owner_f"}])
    db.student_profiles.insert_one({"id": "s_a", "barn_id": BARN, "minor_status": "adult"})
    db.riders.insert_one({"id": "r_a", "barn_id": BARN, "full_name": "Ada", "student_profile_id": "s_a",
                          "minor_status": "adult"})
    for lesson_id, (horse, hour, extra) in LESSONS.items():
        add_lesson(db, lesson_id, horse, _future(hour), **extra)
    for training_id, (horse, extra) in TRAININGS.items():
        db.training.insert_one({"id": training_id, "barn_id": BARN, "horse_id": horse, "trainer_id": "tr_other",
                                "trainer_name": "Tr_Other", "date": _future(9)[:10], "status": "scheduled",
                                "created_at": _iso(), **extra})
    return db


def add_lesson(db, lesson_id, horse, start, **fields):
    db.lessons.insert_one({"id": lesson_id, "barn_id": BARN, "rider_id": "r_a", "rider_name": "Ada",
                           "horse_id": horse, "horse_name": {COMET: "Comet", DASHER: "Dasher"}.get(horse),
                           "trainer_id": "tr_other", "trainer_name": "Tr_Other", "start_time": start,
                           "duration_min": 30, "status": "scheduled", "completed": False, "created_at": _iso(),
                           "updated_at": _iso(), **fields})


@pytest.fixture
def reach(monkeypatch):
    monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")


def delegate(db, frm, to, caps=(TRAINING,), *, did=None):
    """A live delegation as core/delegation.grant stores it."""
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({
        "id": did or f"dlg_{frm}_{to}", "barn_id": BARN, "status": "active", "from_user_id": frm,
        "from_role": USERS.get(frm), "to_user_id": to, "to_role": USERS.get(to), "capabilities": list(caps),
        "reason": "Away at a show", "starts_at": (now - timedelta(hours=1)).isoformat(),
        "ends_at": (now + timedelta(hours=24)).isoformat(), "created_at": now.isoformat()})


def demote(db, uid, role="groom"):
    db.users.update_one({"id": uid}, {"$set": {"role": role}})


def refused(response):
    return response.status_code == 403 and response.json()["detail"] == REFUSED


def lesson(db, lesson_id):
    return db.lessons.find_one({"id": lesson_id}, {"_id": 0})


def session_row(db, training_id):
    return db.training.find_one({"id": training_id}, {"_id": 0})


def unanswering_store():
    async def unanswering(*args, **kwargs):
        raise RuntimeError("the store cannot answer")
    return unanswering


# ---------------- the lesson routes ----------------

def book(client, uid, horse, *, hour=10, headers=None):
    body = {"rider_id": "r_a", "start_time": _future(hour), "duration_min": 30, "trainer_id": "tr_other"}
    if horse:
        body["horse_id"] = horse
    return client.post("/api/lessons", headers={**h(uid), **(headers or {})}, json=body)


def act(client, uid, lesson_id, action, **body):
    defaults = {"cancel": {"reason": "Rain"}, "complete": {}, "reopen": {"reason": "Recorded by mistake"},
                "reschedule": {"start_time": _future(17)}, "substitute": {"reason": "Swap"}}
    return client.post(f"/api/lessons/{lesson_id}/{action}", headers=h(uid), json={**defaults[action], **body})


def lessons_on(db, horse):
    return db.lessons.count_documents({"horse_id": horse})


def test_a_delegate_of_a_removed_delegator_books_no_lesson_on_that_horse_but_still_on_others(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = lessons_on(db, COMET)
    assert refused(book(client, "groom_d", COMET))
    assert lessons_on(db, COMET) == before
    response = book(client, "groom_d", DASHER)
    assert response.status_code == 200, response.text
    assert response.json()["horse_id"] == DASHER


@pytest.mark.parametrize("action", ["cancel", "complete", "reschedule"])
def test_acting_on_a_lesson_on_that_horse_is_refused_and_changes_nothing(client, db, reach, action):
    delegate(db, "tr_removed", "groom_d")
    before = lesson(db, "l_comet")
    assert refused(act(client, "groom_d", "l_comet", action))
    assert lesson(db, "l_comet") == before
    assert db.lesson_training_events.count_documents({"record_id": "l_comet"}) == 0


@pytest.mark.parametrize("action", ["cancel", "complete", "reschedule"])
def test_the_same_action_on_a_lesson_on_another_horse_goes_ahead(client, db, reach, action):
    delegate(db, "tr_removed", "groom_d")
    response = act(client, "groom_d", "l_dasher", action)
    assert response.status_code == 200, response.text


def test_undoing_a_completion_on_that_horse_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_done_comet", COMET, _past(9), completed=True, completed_at=_iso(), status="completed")
    before = lesson(db, "l_done_comet")
    assert refused(act(client, "groom_d", "l_done_comet", "reopen"))
    assert lesson(db, "l_done_comet") == before


def test_undoing_a_completion_on_another_horse_goes_ahead(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_done_dasher", DASHER, _past(9), completed=True, completed_at=_iso(), status="completed")
    response = act(client, "groom_d", "l_done_dasher", "reopen")
    assert response.status_code == 200, response.text
    assert lesson(db, "l_done_dasher")["completed"] is False


def changed_after_the_check(monkeypatch, db, lesson_id, fields):
    """Another writer names ``fields``' horses on the lesson once, right after the route's first reach check."""
    from core import lesson_reach
    original, done = lesson_reach.require, []

    async def then_changed(*args, **kwargs):
        await original(*args, **kwargs)
        if not done:
            done.append(True)
            db.lessons.update_one({"id": lesson_id}, {"$set": {**fields, "updated_at": _iso()}})
    monkeypatch.setattr(lesson_reach, "require", then_changed)


RACES = {   # action: (lesson, its fields, the request)
    "complete": ("l_race", {}, lambda client: act(client, "groom_d", "l_race", "complete")),
    "reopen": ("l_race", {"completed": True, "completed_at": "2026-01-01T00:00:00+00:00", "status": "completed"},
               lambda client: act(client, "groom_d", "l_race", "reopen")),
    "allowance-return": ("l_race", {"cancelled": True, "status": "cancelled", "cancel_late": True,
                                    "allowance_use_id": "use_1", "allowance_state": "used"},
                         lambda client: client.post("/api/lessons/l_race/allowance-return", headers=h("groom_d"),
                                                    json={"request_id": "reach-race-1", "reason": "Family emergency"})),
}


@pytest.mark.parametrize("action", sorted(RACES))
def test_a_horse_the_lesson_names_after_the_check_is_asked_before_the_write(client, db, reach, monkeypatch, action):
    lesson_id, fields, send = RACES[action]
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, lesson_id, DASHER, _past(9), **fields)
    changed_after_the_check(monkeypatch, db, lesson_id, {"actual_horse_id": COMET})
    response = send(client)
    assert refused(response), response.text
    row = lesson(db, lesson_id)
    assert row["actual_horse_id"] == COMET   # the other writer's change, and nothing of this action's
    assert {key: row.get(key) for key in ("completed", "allowance_state")} == {
        "completed": fields.get("completed", False), "allowance_state": fields.get("allowance_state")}


def test_a_horse_named_after_the_check_that_the_store_cannot_check_is_a_503_and_writes_nothing(client, db, reach,
                                                                                               monkeypatch):
    from core import delegation
    delegate(db, "tr_other", "groom_d")
    add_lesson(db, "l_race", DASHER, _past(9))
    changed_after_the_check(monkeypatch, db, "l_race", {"actual_horse_id": COMET})
    original = delegation.holds_for_horse

    async def unanswering_for_comet(db_, person, capability, horse):
        if horse.get("id") == COMET:
            raise RuntimeError("the store cannot answer")
        return await original(db_, person, capability, horse)
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_for_comet)
    response = act(client, "groom_d", "l_race", "complete")
    assert response.status_code == 503, response.text
    assert lesson(db, "l_race")["completed"] is False


def test_a_horse_changed_after_the_check_to_one_the_delegator_reaches_still_completes(client, db, reach, monkeypatch):
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_race", DASHER, _past(9))
    changed_after_the_check(monkeypatch, db, "l_race", {"actual_horse_id": SWAP})
    response = act(client, "groom_d", "l_race", "complete")
    assert response.status_code == 200, response.text
    assert lesson(db, "l_race")["completed"] is True


def _answer(send):
    """The status and detail; an unhandled server error (the client raises it) counts as a 500."""
    try:
        response = send()
    except Exception as error:   # noqa: BLE001 - what the server raised, for the assertion below
        return 500, repr(error)
    body = response.json()
    return response.status_code, body.get("detail") if isinstance(body, dict) else None


MALFORMED = {"list": [], "nested-list": [[COMET]], "dict": {"id": COMET}}
MALFORMED_CASES = {   # case: (lesson or session fields, the request)
    "lesson-complete": ({}, lambda client, uid, rid: act(client, uid, rid, "complete")),
    "lesson-reopen": ({"completed": True, "completed_at": "2026-01-01T00:00:00+00:00", "status": "completed"},
                      lambda client, uid, rid: act(client, uid, rid, "reopen")),
    "lesson-allowance-return": ({"cancelled": True, "status": "cancelled", "cancel_late": True,
                                 "allowance_use_id": "use_1", "allowance_state": "used"},
                                lambda client, uid, rid: client.post(
                                    f"/api/lessons/{rid}/allowance-return", headers=h(uid),
                                    json={"request_id": f"malformed-{rid}", "reason": "Family emergency"})),
    "lesson-cancel": ({}, lambda client, uid, rid: act(client, uid, rid, "cancel")),
    "training-cancel": ({}, lambda client, uid, rid: act_session(client, uid, rid, "cancel")),
}


@pytest.mark.parametrize("value", sorted(MALFORMED))
@pytest.mark.parametrize("who", ["role-holder", "delegate"])
@pytest.mark.parametrize("case", sorted(MALFORMED_CASES))
def test_a_malformed_horse_field_gets_the_routes_own_answer_not_a_500(client, db, monkeypatch, case, who, value):
    # A substitute horse stored as an empty list, a list of lists or an object names no horse anyone can check (the
    # lessons fence's $nin does not look inside a nested list, and nor does the reach): with the switch on, the route
    # answers as it does with the switch off (a completion's is the parties review), for a role holder and a delegate.
    fields, send = MALFORMED_CASES[case]
    uid = "tr_other" if who == "role-holder" else "groom_d"
    delegate(db, "tr_removed", "groom_d")
    answers = {}
    for switch in ("off", "on"):
        if switch == "on":
            monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")
        else:
            monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
        record_id = f"m_{switch}"
        if case.startswith("training"):
            db.training.insert_one({"id": record_id, "barn_id": BARN, "horse_id": DASHER, "trainer_id": "tr_other",
                                    "trainer_name": "Tr_Other", "date": _future(9)[:10], "status": "scheduled",
                                    "created_at": _iso(), "substitute_horse_id": MALFORMED[value], **fields})
        else:
            add_lesson(db, record_id, DASHER, _past(9), substitute_horse_id=MALFORMED[value], **fields)
        answers[switch] = _answer(lambda: send(client, uid, record_id))
    assert answers["on"][0] < 500, answers
    assert answers["on"] == answers["off"], answers


def test_returning_an_allowance_unit_on_that_horse_is_refused(client, db, reach):
    # A lesson cancelled late with a unit used reaches the route with allowance counting off (as reopen returns one).
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_late_comet", COMET, _past(9), cancelled=True, status="cancelled", cancel_late=True,
               allowance_use_id="use_1", allowance_state="used")
    before = lesson(db, "l_late_comet")
    response = client.post("/api/lessons/l_late_comet/allowance-return", headers=h("groom_d"),
                           json={"request_id": "reach-return-1", "reason": "Family emergency"})
    assert refused(response), response.text
    assert lesson(db, "l_late_comet") == before


def test_a_lesson_naming_that_horse_only_as_its_substitute_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = lesson(db, "l_sub_comet")
    for action in ("cancel", "complete", "reschedule"):
        assert refused(act(client, "groom_d", "l_sub_comet", action)), action
    assert lesson(db, "l_sub_comet") == before


def test_a_lesson_naming_that_horse_only_as_the_horse_ridden_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_rode_comet", DASHER, _past(9), actual_horse_id=COMET, attendance="attended")
    before = lesson(db, "l_rode_comet")
    assert refused(act(client, "groom_d", "l_rode_comet", "cancel"))
    assert lesson(db, "l_rode_comet") == before


@pytest.mark.parametrize("order", ["fenced-last", "fenced-first"])
@pytest.mark.parametrize("field", ["horse_id", "substitute_horse_id", "actual_horse_id"])
def test_a_horse_field_holding_a_list_is_read_for_the_horses_in_it_as_the_lessons_fence_reads_it(client, db, reach, field,
                                                                                                  order):
    """The round-4 review of this slice. The lessons list leaves out a lesson whose horse field is a list holding a
    horse the reader was removed from (``lesson_horse_fence``: ``$nin`` matches a list's elements, wherever in the list),
    so the delegator does not see it, and the delegate does not act on it either. A list of horses the delegator reaches
    goes ahead."""
    from routes.operations import lesson_horse_fence
    delegate(db, "tr_removed", "groom_d")
    horses = [DASHER, COMET] if order == "fenced-last" else [COMET, DASHER]
    add_lesson(db, "l_list_comet", DASHER, _future(14), **{field: horses})
    add_lesson(db, "l_list_swap", DASHER, _future(15), **{field: [SWAP]})
    # The fence any reader removed from Comet gets: it leaves out the one and keeps the other.
    assert db.lessons.count_documents({"id": "l_list_comet", **lesson_horse_fence([COMET])}) == 0
    assert db.lessons.count_documents({"id": "l_list_swap", **lesson_horse_fence([COMET])}) == 1
    before = lesson(db, "l_list_comet")
    for action in ("cancel", "reschedule"):
        assert refused(act(client, "groom_d", "l_list_comet", action)), action
    assert lesson(db, "l_list_comet") == before
    response = act(client, "groom_d", "l_list_swap", "cancel")
    assert response.status_code == 200, response.text


def test_a_sessions_substitute_holding_a_list_is_read_for_the_horses_in_it(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    for training_id, horses in (("t_list_comet", [COMET, SWAP]), ("t_list_swap", [SWAP])):   # Comet first (round 5)
        db.training.insert_one({"id": training_id, "barn_id": BARN, "horse_id": DASHER, "trainer_id": "tr_other",
                                "trainer_name": "Tr_Other", "date": _future(9)[:10], "status": "scheduled",
                                "created_at": _iso(), "substitute_horse_id": horses})
    before = session_row(db, "t_list_comet")
    assert refused(act_session(client, "groom_d", "t_list_comet", "cancel"))
    assert session_row(db, "t_list_comet") == before
    response = act_session(client, "groom_d", "t_list_swap", "cancel")
    assert response.status_code == 200, response.text


def test_a_substitution_onto_that_horse_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = lesson(db, "l_dasher")
    assert refused(act(client, "groom_d", "l_dasher", "substitute", substitute_horse_id=COMET))
    assert lesson(db, "l_dasher") == before


def test_a_substitution_off_that_horse_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = lesson(db, "l_comet")
    assert refused(act(client, "groom_d", "l_comet", "substitute", substitute_horse_id=SWAP))
    assert lesson(db, "l_comet") == before


def test_a_substitution_between_horses_the_delegator_reaches_goes_ahead(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    response = act(client, "groom_d", "l_dasher", "substitute", substitute_horse_id=SWAP)
    assert response.status_code == 200, response.text
    assert lesson(db, "l_dasher")["substitute_horse_id"] == SWAP


# ---------------- what happened: the actual horse ----------------

def actuals(client, uid, lesson_id, request_id, **body):
    return client.post(f"/api/lessons/{lesson_id}/actuals", headers=h(uid),
                       json={"request_id": request_id, "attendance": "attended", **body})


def test_recording_that_horse_as_the_horse_ridden_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_rode", DASHER, _past(9))
    before = lesson(db, "l_rode")
    assert refused(actuals(client, "groom_d", "l_rode", "reach-act-1", actual_horse_id=COMET))
    assert lesson(db, "l_rode") == before
    response = actuals(client, "groom_d", "l_rode", "reach-act-2", actual_horse_id=SWAP)
    assert response.status_code == 200, response.text
    assert lesson(db, "l_rode")["actual_horse_id"] == SWAP


def test_correcting_a_record_that_named_that_horse_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    start = _past(9)
    add_lesson(db, "l_rode_comet", DASHER, start, actual_horse_id=COMET, attendance="attended",
               actuals_history=[{"request_id": "earlier-1", "actual_horse_id": COMET, "attendance": "attended",
                                 "reason": None, "previous": None, "lesson_start_time": start,
                                 "by_user_id": "tr_other", "at": _iso()}])
    before = lesson(db, "l_rode_comet")
    assert refused(actuals(client, "groom_d", "l_rode_comet", "reach-act-3", actual_horse_id=DASHER,
                           reason="It was Dasher"))
    assert lesson(db, "l_rode_comet") == before


# ---------------- a lesson with no horse, and who the source is ----------------

def test_a_lesson_with_no_horse_still_needs_a_delegator_who_holds_it_now(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    demote(db, "tr_demoted")
    before = lesson(db, "l_none")
    assert refused(book(client, "groom_d", None))
    assert refused(act(client, "groom_d", "l_none", "cancel"))
    assert lesson(db, "l_none") == before
    delegate(db, "tr_other", "groom_d")
    assert book(client, "groom_d", None).status_code == 200
    assert act(client, "groom_d", "l_none", "cancel").status_code == 200


def test_a_demoted_delegator_passes_on_nothing(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    demote(db, "tr_demoted")
    assert refused(book(client, "groom_d", DASHER))
    assert refused(act(client, "groom_d", "l_dasher", "cancel"))


def test_another_current_delegator_who_reaches_the_horse_still_counts(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    delegate(db, "tr_other", "groom_d")
    assert book(client, "groom_d", COMET).status_code == 200
    assert act(client, "groom_d", "l_comet", "cancel").status_code == 200


def test_a_delegates_own_removal_refuses_them_even_with_a_delegator_who_reaches_the_horse(client, db, reach):
    delegate(db, "tr_other", "groom_self")
    before = lesson(db, "l_comet")
    assert refused(act(client, "groom_self", "l_comet", "cancel"))
    assert lesson(db, "l_comet") == before
    assert act(client, "groom_self", "l_dasher", "cancel").status_code == 200


def test_writers_by_their_own_role_are_not_asked(client, db, reach, monkeypatch):
    from core import delegation
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    assert book(client, "mgr", COMET).status_code == 200
    assert act(client, "tr_other", "l_comet", "cancel").status_code == 200
    assert act(client, "mgr", "l_sub_comet", "cancel").status_code == 200
    assert log_session(client, "tr_other", COMET).status_code == 200
    assert act(client, "mgr", "l_dasher", "substitute", substitute_horse_id=COMET).status_code == 200
    assert source(client, "tr_other", "training_action", "t_comet", "cancel").status_code == 200
    # A trainer removed from Comet, on their own session: the route's own 404 for the hidden horse, as before.
    db.training.insert_one({"id": "t_own", "barn_id": BARN, "horse_id": DASHER, "trainer_id": "tr_removed",
                            "date": _future(9)[:10], "status": "scheduled", "created_at": _iso()})
    seen = source(client, "tr_removed", "training_action", "t_own", "substitute")
    assert seen.status_code == 200, seen.text
    response = command(client, "tr_removed", "training_action", "substitute", "t_own", "reach-role-tsub",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert (response.status_code, response.json()["detail"]) == (404, "Horse not found"), response.text


def test_the_trainer_and_cover_rules_still_apply(client, db, reach):
    # Another trainer's lesson is not theirs to act on, with or without a delegation (operations._session_scope).
    delegate(db, "tr_other", "tr_x")
    response = act(client, "tr_x", "l_dasher", "cancel")
    assert response.status_code == 404, response.text


# ---------------- training sessions ----------------

def log_session(client, uid, horse, *, headers=None):
    return client.post("/api/training", headers={**h(uid), **(headers or {})},
                       json={"horse_id": horse, "date": _future(9)[:10], "trainer_id": "tr_other"})


def act_session(client, uid, training_id, action, **body):
    defaults = {"cancel": {"reason": "Rain"}, "share": {"owner_visible": True}, "substitute": {"reason": "Swap"}}
    return client.post(f"/api/training/{training_id}/{action}", headers=h(uid), json={**defaults[action], **body})


def test_a_delegate_logs_no_session_on_that_horse_but_still_on_others(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = db.training.count_documents({"horse_id": COMET})
    assert refused(log_session(client, "groom_d", COMET))
    assert db.training.count_documents({"horse_id": COMET}) == before
    response = log_session(client, "groom_d", DASHER)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("action", ["cancel", "share"])
def test_acting_on_a_session_on_that_horse_is_refused(client, db, reach, action):
    delegate(db, "tr_removed", "groom_d")
    for training_id in ("t_comet", "t_sub_comet"):
        before = session_row(db, training_id)
        assert refused(act_session(client, "groom_d", training_id, action)), training_id
        assert session_row(db, training_id) == before
    assert act_session(client, "groom_d", "t_dasher", action).status_code == 200


def test_a_session_substitution_onto_or_off_that_horse_is_refused(client, db, reach):
    delegate(db, "tr_removed", "groom_d")
    before = session_row(db, "t_dasher"), session_row(db, "t_comet")
    assert refused(act_session(client, "groom_d", "t_dasher", "substitute", substitute_horse_id=COMET))
    assert refused(act_session(client, "groom_d", "t_comet", "substitute", substitute_horse_id=SWAP))
    assert (session_row(db, "t_dasher"), session_row(db, "t_comet")) == before
    response = act_session(client, "groom_d", "t_dasher", "substitute", substitute_horse_id=SWAP)
    assert response.status_code == 200, response.text


# ---------------- the training-log import ----------------

CSV = "horse,date,trainer\nComet,2099-01-10,tr_other\nDasher,2099-01-10,tr_other\n"


def preview(client, uid, csv_text=CSV):
    return client.post("/api/onboarding/csv-preview", headers=h(uid), json={"kind": "training", "csv_text": csv_text})


def import_command(client, uid, request_id, shown):
    """The import's command, for the rows ``shown`` (a preview's body) as reviewed."""
    return client.post("/api/onboarding/commands/csv-training", headers=h(uid), json={
        "request_id": request_id, "base_version": shown["source_version"],
        "data": {"kind": "training", "rows": shown["rows"], "reviewed": True}})


def test_an_import_refuses_rows_on_that_horse_and_takes_the_others(client, db, reach):
    from core import lesson_reach
    delegate(db, "tr_removed", "groom_d")
    shown = preview(client, "groom_d")
    assert shown.status_code == 200, shown.text
    reviews = shown.json()["row_reviews"]
    assert (reviews[0]["status"], reviews[0]["messages"]) == ("error", [lesson_reach.OUT_OF_REACH])
    assert reviews[1]["status"] == "ready"
    committed = client.post("/api/onboarding/csv-commit", headers=h("groom_d"),
                            json={"kind": "training", "rows": shown.json()["rows"], "reviewed": True})
    assert committed.status_code == 200, committed.text
    assert (committed.json()["created"], committed.json()["errors"]) == (1, 1)
    assert db.training.count_documents({"source": "csv_import", "horse_id": COMET}) == 0
    assert db.training.count_documents({"source": "csv_import", "horse_id": DASHER}) == 1


def test_an_import_by_a_delegate_of_a_demoted_delegator_takes_nothing(client, db, reach):
    delegate(db, "tr_demoted", "groom_d")
    demote(db, "tr_demoted")
    shown = preview(client, "groom_d")
    assert [r["status"] for r in shown.json()["row_reviews"]] == ["error", "error"], shown.text
    response = import_command(client, "groom_d", "reach-csv-demoted", shown.json())
    assert response.status_code == 200, response.text
    assert db.training.count_documents({"source": "csv_import"}) == 0


def test_an_import_the_store_cannot_check_refuses_with_503_and_holds_no_receipt(client, db, reach, monkeypatch):
    from core import delegation
    delegate(db, "tr_other", "groom_d")
    shown = preview(client, "groom_d").json()
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    response = preview(client, "groom_d")
    assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED_HORSES, response.text
    response = import_command(client, "groom_d", "reach-csv-503", shown)
    assert response.status_code == 503, response.text
    # Rows chosen from the review build the context in the preflight, before any claim.
    response = client.post("/api/onboarding/commands/csv-training", headers=h("groom_d"), json={
        "request_id": "reach-csv-503-selected", "base_version": shown["source_version"],
        "data": {"kind": "training", "rows": shown["rows"], "reviewed": True, "selected_indexes": [1]}})
    assert response.status_code == 503, response.text
    assert db.onboarding_command_receipts.count_documents({}) == 0
    response = preview(client, "groom_d", "horse,date\nComet,2099-01-10\n")
    assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED, response.text
    assert db.training.count_documents({"source": "csv_import"}) == 0


def test_an_import_by_someone_without_training_write_is_refused_before_any_reach_is_read(client, db, reach, monkeypatch):
    from core import delegation
    shown = preview(client, "tr_other").json()
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    committed = client.post("/api/onboarding/csv-commit", headers=h("owner_f"),
                            json={"kind": "training", "rows": shown["rows"], "reviewed": True})
    assert committed.status_code == 403, committed.text
    assert db.training.count_documents({"source": "csv_import"}) == 0


def test_an_import_by_a_trainer_is_not_asked(client, db, reach, monkeypatch):
    from core import delegation
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    shown = preview(client, "tr_other", "horse,date\nComet,2099-01-10\n")
    assert shown.status_code == 200 and shown.json()["row_reviews"][0]["status"] == "ready", shown.text


# ---------------- the Lessons screen's commands and their editor ----------------

EDITORS = {"cancel": ("lesson_action", "l_comet", {"reason": "Rain"}),
           "reschedule": ("lesson_action", "l_comet", {"start_time": _future(17)}),
           "complete": ("lesson_completion", "l_comet", {}),
           "training-cancel": ("training_action", "t_comet", {"reason": "Rain"})}


def editor_params(adapter, record_id, action):
    subject = record_id if adapter == "lesson_completion" else f"{record_id}:{action}"
    return {"subject_id": subject, "record_id": record_id}


def source(client, uid, adapter, record_id, action):
    return client.get(f"/api/editor-sources/{adapter}", headers=h(uid), params=editor_params(adapter, record_id, action))


def command(client, uid, adapter, action, record_id, request_id, payload, base_version):
    params = editor_params(adapter, record_id, action)
    return client.post(f"/api/editor-commands/{adapter}/{action}", headers=h(uid), json={
        "request_id": request_id, "base_version": base_version,
        "context": {**params, "source_version": "everyday-editor:v1"},
        "data": {"target_id": record_id, "payload": payload}})


@pytest.mark.parametrize("name", sorted(EDITORS))
def test_the_lessons_screen_opens_no_editor_and_takes_no_command_for_that_horse(client, db, reach, name):
    from core.editor_commands import COLLECTION
    delegate(db, "tr_removed", "groom_d")
    delegate(db, "tr_other", "ws_d")
    adapter, record_id, payload = EDITORS[name]
    action = name.replace("training-", "")
    collection = "training" if adapter == "training_action" else "lessons"
    before = db[collection].find_one({"id": record_id}, {"_id": 0})
    assert refused(source(client, "groom_d", adapter, record_id, action))
    # The same editor, as a delegate whose delegator reaches the horse saw it: its command is still refused, unclaimed.
    seen = source(client, "ws_d", adapter, record_id, action)
    assert seen.status_code == 200, seen.text
    response = command(client, "groom_d", adapter, action, record_id, f"reach-cmd-{name}", payload,
                       seen.json()["source_version"])
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == {"code": "editor_command_rejected", "message": REFUSED}
    assert db[COLLECTION].find_one({"request_id": f"reach-cmd-{name}"}) is None
    assert db[collection].find_one({"id": record_id}, {"_id": 0}) == before


def test_the_lessons_screen_substitution_onto_that_horse_is_refused_before_its_claim(client, db, reach):
    from core.editor_commands import COLLECTION
    delegate(db, "tr_removed", "groom_d")
    seen = source(client, "groom_d", "lesson_action", "l_dasher", "substitute")
    assert seen.status_code == 200, seen.text
    before = lesson(db, "l_dasher")
    response = command(client, "groom_d", "lesson_action", "substitute", "l_dasher", "reach-cmd-sub",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert (response.status_code, response.json()["detail"]) == (
        403, {"code": "editor_command_rejected", "message": REFUSED}), response.text
    assert db[COLLECTION].find_one({"request_id": "reach-cmd-sub"}) is None
    assert lesson(db, "l_dasher") == before
    done = command(client, "groom_d", "lesson_action", "substitute", "l_dasher", "reach-cmd-sub-2",
                   {"reason": "Swap", "substitute_horse_id": SWAP}, seen.json()["source_version"])
    assert done.status_code == 200 and done.json()["state"] == "completed", done.text


def test_the_lessons_screen_training_substitution_onto_that_horse_is_refused_before_its_claim(client, db, reach):
    from core.editor_commands import COLLECTION
    delegate(db, "tr_removed", "groom_d")
    seen = source(client, "groom_d", "training_action", "t_dasher", "substitute")
    assert seen.status_code == 200, seen.text
    before = session_row(db, "t_dasher")
    response = command(client, "groom_d", "training_action", "substitute", "t_dasher", "reach-tcmd-sub",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert (response.status_code, response.json()["detail"]) == (
        403, {"code": "editor_command_rejected", "message": REFUSED}), response.text
    assert db[COLLECTION].find_one({"request_id": "reach-tcmd-sub"}) is None
    assert session_row(db, "t_dasher") == before
    done = command(client, "groom_d", "training_action", "substitute", "t_dasher", "reach-tcmd-sub-2",
                   {"reason": "Swap", "substitute_horse_id": SWAP}, seen.json()["source_version"])
    assert done.status_code == 200 and done.json()["state"] == "completed", done.text


def test_the_lessons_screen_training_substitution_the_store_cannot_check_holds_no_claim(client, db, reach, monkeypatch):
    from core import delegation
    from core.editor_commands import COLLECTION
    delegate(db, "tr_other", "groom_d")
    seen = source(client, "groom_d", "training_action", "t_dasher", "substitute")
    original = delegation.holds_for_horse

    async def unanswering_for_comet(db_, person, capability, horse):   # Dasher, the session's own, still answers
        if horse.get("id") == COMET:
            raise RuntimeError("the store cannot answer")
        return await original(db_, person, capability, horse)
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_for_comet)
    response = command(client, "groom_d", "training_action", "substitute", "t_dasher", "reach-tcmd-503",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert response.status_code == 503, response.text
    assert db[COLLECTION].find_one({"request_id": "reach-tcmd-503"}) is None


def _at_the_route(monkeypatch, then):
    """``then()`` runs once as the route starts: after the command was accepted and claimed, before the route's first
    read of the lesson (the route's first call, op_identity.request_of)."""
    from core import lesson_op_identity
    original, done = lesson_op_identity.request_of, []

    def first(*args, **kwargs):
        if not done:
            done.append(True)
            then()
        return original(*args, **kwargs)
    monkeypatch.setattr(lesson_op_identity, "request_of", first)


def _at_the_write(monkeypatch, then):
    """``then()`` runs once as the route starts its write: after its first check, before the write's own read."""
    from core import lesson_coverage_safety
    original, done = lesson_coverage_safety.transaction, []

    async def first(*args, **kwargs):
        if not done:
            done.append(True)
            then()
        return await original(*args, **kwargs)
    monkeypatch.setattr(lesson_coverage_safety, "transaction", first)


def _set(db, lesson_id, fields):
    return lambda: db.lessons.update_one({"id": lesson_id}, {"$set": {**fields, "updated_at": _iso()}})


SOURCE_CHANGED = {"complete": "Completion not recorded. The lesson changed; review its current state.",
                  "reopen": "Undo not recorded. The lesson changed; review its current state."}
DONE = {"completed": True, "completed_at": "2026-01-01T00:00:00+00:00", "status": "completed"}


def _not_applied(db, response, request_id, message):
    from core.editor_commands import COLLECTION
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["state"], body.get("rejection_code")) == ("rejected", "lesson_completion_not_applied"), body
    saved = db[COLLECTION].find_one({"request_id": request_id})
    assert (saved["state"], saved.get("rejection_message")) == ("rejected", message), saved


@pytest.mark.parametrize("action", ["complete", "reopen"])
@pytest.mark.parametrize("when", ["before-the-first-read", "in-the-write"])
def test_the_lessons_screens_completion_changed_since_its_review_is_not_applied(client, db, reach, monkeypatch, action,
                                                                                when):
    # Before the first read, the route's own check refuses the horse now named; in the write, its source check comes
    # first. Either way nothing is written and the command is "not applied", not held.
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_race", DASHER, _past(9), **(DONE if action == "reopen" else {}))
    seen = source(client, "groom_d", "lesson_completion", "l_race", action)
    assert seen.status_code == 200, seen.text
    hook = _at_the_route if when == "before-the-first-read" else _at_the_write
    hook(monkeypatch, _set(db, "l_race", {"actual_horse_id": COMET}))
    request_id = f"reach-race-{action}-{when}"
    response = command(client, "groom_d", "lesson_completion", action, "l_race", request_id, {},
                       seen.json()["source_version"])
    _not_applied(db, response, request_id, REFUSED if when == "before-the-first-read" else SOURCE_CHANGED[action])
    assert lesson(db, "l_race")["completed"] is (action == "reopen")


def _withdrawn(db):
    return lambda: db.delegations.update_one({"id": "dlg_tr_removed_groom_d"}, {"$set": {"status": "revoked"}})


def _unanswering(monkeypatch):
    from core import delegation
    return lambda: monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())


@pytest.mark.parametrize("action", ["complete", "reopen"])
@pytest.mark.parametrize("then", ["withdrawn", "unanswering"])
def test_the_lessons_screens_completion_refused_at_the_routes_check_is_not_applied(client, db, reach, monkeypatch,
                                                                                   action, then):
    # The delegation is withdrawn, or the store stops answering, after the command was accepted and claimed: nothing
    # is written, so the command is "not applied" rather than held. A direct call keeps its 403 or 503.
    from core import delegation
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_race", DASHER, _past(9), **(DONE if action == "reopen" else {}))
    seen = source(client, "groom_d", "lesson_completion", "l_race", action)
    assert seen.status_code == 200, seen.text
    _at_the_route(monkeypatch, _withdrawn(db) if then == "withdrawn" else _unanswering(monkeypatch))
    request_id = f"reach-route-{action}-{then}"
    response = command(client, "groom_d", "lesson_completion", action, "l_race", request_id, {},
                       seen.json()["source_version"])
    _not_applied(db, response, request_id, REFUSED if then == "withdrawn" else delegation.REACH_UNCHECKED)
    assert lesson(db, "l_race")["completed"] is (action == "reopen")


@pytest.mark.parametrize("action", ["complete", "reopen"])
@pytest.mark.parametrize("then", ["withdrawn", "unanswering"])
def test_the_lessons_screens_completion_refused_when_asked_again_in_its_write_is_not_applied(client, db, reach,
                                                                                             monkeypatch, action,
                                                                                             then):
    # The route first reads the lesson naming Swap as well (asked and reached), then the write reads it as reviewed:
    # the horses differ, so it is asked again, and refused there. The aborted write leaves the lesson as it was.
    from core import delegation
    delegate(db, "tr_removed", "groom_d")
    add_lesson(db, "l_race", DASHER, _past(9), **(DONE if action == "reopen" else {}))
    reviewed = lesson(db, "l_race")
    seen = source(client, "groom_d", "lesson_completion", "l_race", action)
    assert seen.status_code == 200, seen.text
    _at_the_route(monkeypatch, _set(db, "l_race", {"actual_horse_id": SWAP}))
    refuse = _withdrawn(db) if then == "withdrawn" else _unanswering(monkeypatch)

    def as_reviewed_then_refused():
        db.lessons.replace_one({"id": "l_race"}, reviewed)
        refuse()
    _at_the_write(monkeypatch, as_reviewed_then_refused)
    request_id = f"reach-write-{action}-{then}"
    response = command(client, "groom_d", "lesson_completion", action, "l_race", request_id, {},
                       seen.json()["source_version"])
    _not_applied(db, response, request_id, REFUSED if then == "withdrawn" else delegation.REACH_UNCHECKED)
    assert lesson(db, "l_race") == reviewed


def test_the_lessons_screen_substitution_of_a_cancelled_session_onto_that_horse_is_refused_before_its_claim(client, db,
                                                                                                           reach):
    # The reach is asked before the session's own checks, as in the routes: a cancelled session's 409 comes after it.
    from core.editor_commands import COLLECTION
    delegate(db, "tr_removed", "groom_d")
    db.training.update_one({"id": "t_dasher"}, {"$set": {"status": "cancelled", "cancelled": True}})
    seen = source(client, "groom_d", "training_action", "t_dasher", "substitute")
    assert seen.status_code == 200, seen.text
    response = command(client, "groom_d", "training_action", "substitute", "t_dasher", "reach-tcmd-cancelled",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert (response.status_code, response.json()["detail"]) == (
        403, {"code": "editor_command_rejected", "message": REFUSED}), response.text
    assert db[COLLECTION].find_one({"request_id": "reach-tcmd-cancelled"}) is None


def test_the_training_substitution_check_fails_closed_when_it_is_not_attached():
    import asyncio
    from fastapi import HTTPException
    from core import lesson_substitution_guard

    with pytest.raises(HTTPException) as refused_here:
        asyncio.run(lesson_substitution_guard.check_training_reach(object(), {"id": "u"}, {"id": "t"}, None))
    assert refused_here.value.status_code == 503


# ---------------- Quick Add ----------------

def _released(monkeypatch):
    from core import quick_add_commands
    original, calls = quick_add_commands.release_claim, []

    async def counted(request):
        calls.append(request.headers.get("X-Editor-Request-ID"))
        return await original(request)
    monkeypatch.setattr(quick_add_commands, "release_claim", counted)
    return calls


@pytest.mark.parametrize("kind", ["lesson", "training"])
def test_a_quick_add_is_refused_and_releases_its_claim(client, db, reach, monkeypatch, kind):
    released = _released(monkeypatch)
    delegate(db, "tr_removed", "groom_d")
    send = book if kind == "lesson" else log_session
    response = send(client, "groom_d", COMET, headers={"X-Editor-Request-ID": f"reach-quick-{kind}"})
    assert refused(response), response.text
    assert released == [f"reach-quick-{kind}"]   # claimed, then released, so it can be tried again
    assert db.quick_add_command_receipts.count_documents({}) == 0


@pytest.mark.parametrize("kind", ["lesson", "training"])
def test_a_quick_add_the_store_cannot_check_releases_its_claim(client, db, reach, monkeypatch, kind):
    from core import delegation
    released = _released(monkeypatch)
    delegate(db, "tr_other", "groom_d")
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    send = book if kind == "lesson" else log_session
    response = send(client, "groom_d", COMET, headers={"X-Editor-Request-ID": f"reach-quick-503-{kind}"})
    assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED, response.text
    assert released == [f"reach-quick-503-{kind}"]
    assert db.quick_add_command_receipts.count_documents({}) == 0


# ---------------- the switch, and a store that cannot answer ----------------

def test_with_the_switch_off_nothing_changes(client, db, monkeypatch):
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    delegate(db, "tr_removed", "groom_d")
    assert book(client, "groom_d", COMET).status_code == 200
    assert act(client, "groom_d", "l_comet", "cancel").status_code == 200
    assert act(client, "groom_d", "l_dasher", "substitute", substitute_horse_id=COMET).status_code == 200
    assert log_session(client, "groom_d", COMET).status_code == 200
    assert act_session(client, "groom_d", "t_comet", "cancel").status_code == 200
    assert source(client, "groom_d", "lesson_action", "l_sub_comet", "cancel").status_code == 200
    seen = source(client, "groom_d", "training_action", "t_dasher", "substitute")
    response = command(client, "groom_d", "training_action", "substitute", "t_dasher", "reach-off-tsub",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert response.status_code == 200 and response.json()["state"] == "completed", response.text
    delegate(db, "tr_other", "groom_self")   # Comet is hidden from groom_self: the route's own 404, as before
    db.training.insert_one({"id": "t_off", "barn_id": BARN, "horse_id": DASHER, "trainer_id": "tr_other",
                            "date": _future(9)[:10], "status": "scheduled", "created_at": _iso()})
    seen = source(client, "groom_self", "training_action", "t_off", "substitute")
    response = command(client, "groom_self", "training_action", "substitute", "t_off", "reach-off-hidden",
                       {"reason": "Swap", "substitute_horse_id": COMET}, seen.json()["source_version"])
    assert (response.status_code, response.json()["detail"]) == (404, "Horse not found"), response.text
    shown = preview(client, "groom_d")   # the import asks holds_for_horse itself, so it reads the switch itself
    assert [r["status"] for r in shown.json()["row_reviews"]] == ["ready", "ready"], shown.text


def test_with_the_switch_off_the_check_reads_nothing(client, db, monkeypatch):
    from core import delegation
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    delegate(db, "tr_removed", "groom_d")
    assert book(client, "groom_d", COMET).status_code == 200
    assert act(client, "groom_d", "l_comet", "reschedule").status_code == 200
    assert act_session(client, "groom_d", "t_comet", "share").status_code == 200
    assert source(client, "groom_d", "lesson_action", "l_comet", "cancel").status_code == 200
    shown = preview(client, "groom_d")
    assert [r["status"] for r in shown.json()["row_reviews"]] == ["ready", "ready"], shown.text


@pytest.mark.parametrize("who", ["switch-off", "role-holder"])
def test_a_write_that_reads_its_lesson_again_looks_at_no_horse_for_someone_not_asked(client, db, monkeypatch, who):
    # With the switch off, or for a trainer by role, completing, undoing and returning a unit look at none of the
    # lesson's horses (lesson_reach.horse_ids), first or again in the write, so nothing there can fail them.
    from core import lesson_reach
    if who == "switch-off":
        monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
        uid = "groom_d"
        delegate(db, "tr_removed", "groom_d")
    else:
        monkeypatch.setenv("IDENTITY_FEATURES", "delegated_reach")
        uid = "tr_other"

    def unread(*args, **kwargs):
        raise AssertionError("the lesson's horses were looked at")
    answers = {}
    for looked in ("as-is", "not-looked-at"):   # each request past the write's own read, then the same one again
        if looked == "not-looked-at":
            monkeypatch.setattr(lesson_reach, "horse_ids", unread)
        for case in ("lesson-complete", "lesson-reopen", "lesson-allowance-return"):
            fields, send = MALFORMED_CASES[case]
            add_lesson(db, f"l_{case}_{looked}", DASHER, _past(9), **fields)
            answers[looked, case] = _answer(lambda: send(client, uid, f"l_{case}_{looked}"))[0]
    assert answers[("as-is", "lesson-complete")] == 200 and answers[("as-is", "lesson-reopen")] == 200, answers
    assert {case: code for (looked, case), code in answers.items() if looked == "not-looked-at"} == {
        case: code for (looked, case), code in answers.items() if looked == "as-is"}, answers


def test_a_store_that_cannot_answer_refuses_with_503_and_writes_nothing(client, db, reach, monkeypatch):
    from core import delegation
    delegate(db, "tr_other", "groom_d")
    monkeypatch.setattr(delegation, "holds_for_horse", unanswering_store())
    before = lesson(db, "l_comet"), lesson(db, "l_sub_comet"), session_row(db, "t_comet")
    lessons_before = db.lessons.count_documents({})
    for response in (book(client, "groom_d", COMET), act(client, "groom_d", "l_comet", "cancel"),
                     log_session(client, "groom_d", COMET), act_session(client, "groom_d", "t_comet", "cancel")):
        assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED, response.text
    response = act(client, "groom_d", "l_sub_comet", "cancel")   # Dasher, with Comet as its substitute
    assert response.status_code == 503 and response.json()["detail"] == delegation.REACH_UNCHECKED_HORSES, response.text
    response = act(client, "groom_d", "l_none", "cancel")
    assert response.status_code == 503 and response.json()["detail"] == delegation.AUTHORITY_UNCHECKED, response.text
    assert (lesson(db, "l_comet"), lesson(db, "l_sub_comet"), session_row(db, "t_comet")) == before
    assert db.lessons.count_documents({}) == lessons_before


def test_importing_the_reach_module_loads_no_database():
    # recovery_finance.authorize imports it at call time, in harnesses that run without a database
    # (test_lesson_completion_current_safety.py, standalone): it must not load core.db on import.
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = {key: value for key, value in os.environ.items() if key not in {"MONGO_URL", "DB_NAME"}}
    probe = "import sys; import core.lesson_reach; print(sorted(m for m in ('core.db', 'server') if m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", probe], cwd=Path(__file__).resolve().parents[1], env=env,
                            capture_output=True, text=True, timeout=120)
    assert (result.returncode, result.stdout.strip()) == (0, "[]"), result.stderr[-2000:]
