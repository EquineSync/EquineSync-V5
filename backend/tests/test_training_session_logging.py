"""Founder item 19d (11 Nov 2026) and the lead's rulings Q4-Q7: who may log a training session on a horse.

Behind ``TRAINING_FEATURES=session_logging_restricted`` (off by default). With it on, a trainer logs a session only on a
horse they're named on (``horses.trainer_id``), lead (an accepted enrollment covering the session's day), hold a
specialty or clinic grant for (in force, its dates covering the day), or cover for a trainer who may (a lesson cover),
and the same for whoever a trainer delegated training:write to. Management keeps logging. Substitution stays open.
The refusal names who can add the trainer.

Real app and MongoDB. h1 "Apple" (owner_tp) runs in trainer_tp's program from 2 Nov 2026; the barn's date is pinned to
2099-01-10, which that enrollment covers, so nothing here reads the clock.
"""
from __future__ import annotations

import pytest

from core import training_log_authority as logging_rules
from core import training_programs as tp
from tests.test_training_programs import ROLES, db, decide, h, ok, on, person, program, propose  # noqa: F401

TODAY = "2099-01-10"
ALL_ON = "programs,secondary_trainers,session_logging_restricted"
NOT_YOURS = "You can log sessions only for horses you train here."


def _barn_today(monkeypatch, today):
    async def barn_today(db_, barn_id):
        return today
    monkeypatch.setattr(tp, "_today", barn_today)


@pytest.fixture
def restricted(client, db, person, monkeypatch):
    """trainer_tp leads h1 from 2 Nov 2026; trainer_2 and trainer_3 are other trainers here; nobody is named on h2."""
    monkeypatch.setenv("TRAINING_FEATURES", ALL_ON)
    person("trainer_3", "trainer")
    _barn_today(monkeypatch, TODAY)
    return ok(decide(client, ok(propose(client, ok(program(client))))))


def _log(client, user="trainer_tp", horse="h1", day=TODAY, **extra):
    return client.post("/api/training", headers=h(user), json={"horse_id": horse, "date": day, "discipline": "Flat", **extra})


def _refused(response, *, leads=("trainer_tp",)):
    names = " or ".join(leads)
    expected = f"{NOT_YOURS} Ask {names} or barn management to add you." if leads else f"{NOT_YOURS} Ask barn management to add you."
    assert response.status_code == 403 and response.json()["detail"] == expected, response.text
    return True


def _loggable(client, user, day=None):
    return ok(client.get("/api/training/loggable-horses" + (f"?date={day}" if day else ""), headers=h(user)))


def _grant(client, trainer="trainer_2", rid="sg-log", **extra):
    body = {"request_id": rid, "trainer_user_id": trainer, "kind": "clinic", "label": "Clinic", "session_limit": 2, **extra}
    return ok(client.post("/api/horses/h1/secondary-trainers", headers=h("owner_tp"),
                          json={k: v for k, v in body.items() if v is not None}))


def _cover(db, grantor="trainer_tp", grantee="trainer_3", status="active"):
    db.barn_privilege_grants.insert_one({"id": f"cov_{grantor}_{grantee}", "barn_id": "barn_tp", "kind": "lesson_cover",
                                         "grantor_user_id": grantor, "grantee_user_id": grantee, "status": status})


# ---------------------------------------------------------------- the switch

def test_switch_off_any_trainer_logs_as_before(client, db, restricted, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs,secondary_trainers")
    ok(_log(client, "trainer_3"))
    assert _loggable(client, "trainer_3") == {"restricted": False, "date": TODAY, "horse_ids": None}


# ---------------------------------------------------------------- the grounds

def test_the_lead_trainer_logs_on_their_horse(client, db, restricted):
    ok(_log(client))
    assert _loggable(client, "trainer_tp") == {"restricted": True, "date": TODAY, "horse_ids": ["h1"]}


def test_the_lead_trainer_doesnt_log_a_day_before_the_training_began(client, db, restricted):
    assert _refused(_log(client, day="2026-11-01"), leads=())


@pytest.mark.parametrize("field", ["trainer_id", "trainer_user_id"])
def test_the_trainer_named_on_the_horse_logs_on_it(client, db, restricted, field):
    assert _refused(_log(client, "trainer_2", horse="h2"), leads=())
    db.horses.update_one({"id": "h2"}, {"$set": {field: "trainer_2"}})
    ok(_log(client, "trainer_2", horse="h2"))
    assert _loggable(client, "trainer_2")["horse_ids"] == ["h2"]


def test_a_specialty_trainer_logs_inside_their_grant_only(client, db, restricted):
    _grant(client, date_to="2099-01-12")
    ok(_log(client, "trainer_2"))
    assert _refused(_log(client, "trainer_2", day="2099-01-13"))   # after its window
    assert _refused(_log(client, "trainer_2", day="2099-01-09"))   # before it began


def test_a_specialty_trainer_whose_sessions_ran_out_no_longer_logs(client, db, restricted):
    _grant(client, session_limit=1)
    ok(_log(client, "trainer_2"))
    assert _refused(_log(client, "trainer_2", day="2099-01-11"))


def test_a_grant_counts_only_while_specialty_grants_are_on(client, db, restricted, monkeypatch):
    _grant(client)
    monkeypatch.setenv("TRAINING_FEATURES", "programs,session_logging_restricted")
    assert _refused(_log(client, "trainer_2"))


def test_another_trainer_is_refused_and_told_who_can_add_them(client, db, restricted):
    assert _refused(_log(client, "trainer_3"))
    assert db.training.count_documents({}) == 0
    assert _loggable(client, "trainer_3")["horse_ids"] == []


def test_a_horse_with_no_lead_trainer_points_to_management(client, db, restricted):
    assert _refused(_log(client, "trainer_3", horse="h2"), leads=())


# ---------------------------------------------------------------- cover and delegation

def test_a_covering_trainer_logs_on_the_covered_trainers_horses(client, db, restricted):
    _cover(db)
    ok(_log(client, "trainer_3"))
    assert _loggable(client, "trainer_3")["horse_ids"] == ["h1"]


def test_a_cover_that_isnt_active_gives_nothing(client, db, restricted):
    _cover(db, status="pending")
    assert _refused(_log(client, "trainer_3"))


def test_cover_still_works_while_the_covered_trainer_is_suspended(client, db, restricted):
    # FF-04-R009: cover exists because the trainer is unavailable, so a suspension keeps it working.
    _cover(db)
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    ok(_log(client, "trainer_3"))


def test_a_cover_passes_on_only_the_covered_trainers_own_grounds(client, db, restricted):
    # trainer_2 covers trainer_3, who covers trainer_tp: trainer_2 gets nothing on h1.
    _cover(db)
    _cover(db, grantor="trainer_3", grantee="trainer_2")
    assert _refused(_log(client, "trainer_2"))


def _delegate(db, person, from_user):
    person("assist_tp", "groom")
    db.delegations.insert_one({"id": f"del_{from_user}", "barn_id": "barn_tp", "from_user_id": from_user,
                               "to_user_id": "assist_tp", "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00"})


def test_someone_a_lead_trainer_delegated_to_logs_on_their_horses(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    ok(_log(client, "assist_tp"))


def test_someone_another_trainer_delegated_to_is_refused(client, db, restricted, person):
    _delegate(db, person, "trainer_2")
    assert _refused(_log(client, "assist_tp"))


def test_a_trainer_delegated_to_by_the_lead_logs_on_their_horses(client, db, restricted):
    # A trainer covering a colleague's leave through a delegation (not a lesson cover) is a delegate like anyone.
    db.delegations.insert_one({"id": "del_t3", "barn_id": "barn_tp", "from_user_id": "trainer_tp", "to_user_id": "trainer_3",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00"})
    ok(_log(client, "trainer_3"))


@pytest.mark.parametrize("change", [{"status": "revoked"}, {"ends_at": "2021-01-01T00:00:00+00:00"},
                                    {"starts_at": "2999-01-01T00:00:00+00:00"}], ids=["revoked", "ended", "not-yet"])
def test_a_trainer_delegate_gets_nothing_from_a_delegation_not_in_force(client, db, restricted, change):
    # A trainer holds training:write by role, so only the delegation's own status and window stand between them and
    # the delegator's horses.
    db.delegations.insert_one({"id": "del_t3", "barn_id": "barn_tp", "from_user_id": "trainer_tp", "to_user_id": "trainer_3",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00", **change})
    assert _refused(_log(client, "trainer_3"))


def test_a_delegation_from_a_suspended_trainer_gives_nothing(client, db, restricted, person):
    # core/delegation: suspended pauses a delegation (unlike a lesson cover), so training:write itself is gone.
    _delegate(db, person, "trainer_tp")
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    assert _log(client, "assist_tp").status_code == 403 and db.training.count_documents({}) == 0


def test_a_managers_delegation_passes_on_no_trainers_grounds(client, db, restricted, person):
    # The delegation stands (a current manager), so training:write does; only a trainer's grounds pass on.
    _delegate(db, person, "manager_tp")
    db.training_enrollments.update_one({"id": restricted["id"]}, {"$set": {"trainer_user_id": "manager_tp"}})
    assert _refused(_log(client, "assist_tp"), leads=("manager_tp",))


def test_a_delegate_names_only_a_trainer_they_act_for(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    refused = _log(client, "assist_tp", trainer_id="trainer_2")
    assert refused.status_code == 403 and refused.json()["detail"] == logging_rules.NOT_THEIRS
    made = ok(_log(client, "assist_tp", trainer_id="trainer_tp"))
    assert db.training.find_one({"id": made["id"]})["trainer_id"] == "trainer_tp"


def test_a_delegate_of_two_trainers_is_judged_on_the_one_they_name(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    db.delegations.insert_one({"id": "del_t2", "barn_id": "barn_tp", "from_user_id": "trainer_2", "to_user_id": "assist_tp",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00"})
    assert _refused(_log(client, "assist_tp", trainer_id="trainer_2"))   # trainer_2 has no ground on h1
    ok(_log(client, "assist_tp", trainer_id="trainer_tp"))


def test_a_delegate_naming_no_one_logs_on_the_delegators_horse(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    made = ok(_log(client, "assist_tp"))
    assert db.training.find_one({"id": made["id"]}).get("trainer_id") is None


def test_a_trainer_naming_another_trainer_is_refused_as_before(client, db, restricted):
    refused = _log(client, "trainer_tp", trainer_id="trainer_2")
    assert refused.status_code == 403 and refused.json()["detail"] == "Trainer can only assign their own trainer id"


def test_two_sessions_at_once_cant_both_take_a_grants_last_session(client, db, restricted, monkeypatch):
    # The check before the session's transaction sees one left; the other session takes it before this one's mark.
    from core import training_secondary_grants as secondary
    made = _grant(client, session_limit=1)
    real = secondary.session_grant

    async def taken_meanwhile(db_, user, doc):
        found = await real(db_, user, doc)
        db.training_secondary_grants.update_one({"id": made["id"]}, {"$set": {"sessions_used": 1}})
        return found
    monkeypatch.setattr(secondary, "session_grant", taken_meanwhile)
    refused = _log(client, "trainer_2")
    assert refused.status_code == 403 and refused.json()["detail"] == logging_rules.GRANT_FULL
    assert db.training.count_documents({}) == 0


def test_a_covering_trainer_doesnt_log_under_the_covered_trainers_grant(client, db, restricted):
    # A grant is its trainer's own: each session under it is counted as they log it.
    _grant(client)
    _cover(db, grantor="trainer_2", grantee="trainer_3")
    assert _refused(_log(client, "trainer_3"))
    ok(_log(client, "trainer_2"))


def test_another_barns_enrollment_grant_cover_or_horse_counts_for_nothing(client, db, restricted):
    db.training_enrollments.insert_one({"id": "ten_other", "barn_id": "barn_tp_other", "horse_id": "h1", "program_id": "p",
                                        "trainer_user_id": "trainer_3", "state": "accepted", "live_key": "live",
                                        "effective_from": "2026-11-02", "effective_to": None, "version": 1})
    db.training_secondary_grants.insert_one({"id": "tsg_other", "barn_id": "barn_tp_other", "horse_id": "h1",
                                             "trainer_user_id": "trainer_3", "state": "active", "date_from": "2099-01-01",
                                             "date_to": None, "session_limit": None, "sessions_used": 0,
                                             "granted_as": "owner", "granted_by_user_id": "owner_tp"})
    db.barn_privilege_grants.insert_one({"id": "cov_other", "barn_id": "barn_tp_other", "kind": "lesson_cover",
                                         "grantor_user_id": "trainer_tp", "grantee_user_id": "trainer_3", "status": "active"})
    db.horses.insert_one({"id": "h_other", "barn_id": "barn_tp_other", "name": "Elsewhere", "trainer_id": "trainer_3"})
    assert _refused(_log(client, "trainer_3"))
    assert _loggable(client, "trainer_3")["horse_ids"] == []


def test_a_training_ended_before_it_was_accepted_makes_no_lead(client, db, restricted):
    db.training_enrollments.update_one({"id": restricted["id"]}, {"$set": {"state": "ended", "ended_from_state": "proposed"}})
    assert _refused(_log(client), leads=())


def test_a_lead_who_no_longer_trains_here_isnt_named_in_a_refusal(client, db, restricted):
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    assert _refused(_log(client, "trainer_3"), leads=())


def test_a_horse_whose_owner_removed_the_trainer_isnt_listed(client, db, restricted):
    db.horses.update_one({"id": "h2"}, {"$set": {"trainer_id": "trainer_2", "removed_custodian_user_ids": ["trainer_2"]}})
    assert _loggable(client, "trainer_2")["horse_ids"] == []


def test_another_barns_horse_naming_the_trainer_isnt_among_their_grounds(client, db, restricted):
    # Every caller reads a horse in its own barn anyway; the grounds themselves stay in the barn asked about.
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    db.horses.insert_one({"id": "h_other", "barn_id": "barn_tp_other", "name": "Elsewhere", "trainer_id": "trainer_3"})
    db.horses.update_one({"id": "h2"}, {"$set": {"trainer_id": "trainer_3"}})   # the read finds this barn's horse

    async def named():
        connection = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        try:
            return (await logging_rules.grounds(connection[os.environ["DB_NAME"]], "barn_tp", ["trainer_3"], TODAY)).named
        finally:
            connection.close()
    assert asyncio.run(named()) == {"h2"}


@pytest.mark.parametrize("ground", ["named", "lead"])
def test_a_trainer_the_owner_removed_from_the_horse_passes_nothing_on_for_it(client, db, restricted, person, ground):
    # The owner took trainer_tp off h1 (core/horse_scope): their delegate can't log there for them either.
    _delegate(db, person, "trainer_tp")
    if ground == "named":
        db.training_enrollments.delete_many({})
        db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_tp"}})
    ok(_log(client, "assist_tp"))
    db.horses.update_one({"id": "h1"}, {"$set": {"removed_custodian_user_ids": ["trainer_tp"]}})
    # Refused, and not pointed at the trainer the owner removed.
    assert _refused(_log(client, "assist_tp", day="2099-01-11"), leads=())


@pytest.mark.parametrize("ground", ["named", "lead"])
def test_an_owner_left_on_the_removed_list_keeps_their_grounds(client, db, restricted, ground):
    # The fence never reaches one of the horse's owners (core/horse_ledger_grants.is_removed_custodian, FD-27).
    if ground == "named":
        db.training_enrollments.delete_many({})
        db.horses.update_one({"id": "h1"}, {"$set": {"trainer_id": "trainer_tp"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "trainer_tp", "removed_custodian_user_ids": ["trainer_tp"]}})
    assert "h1" in _loggable(client, "trainer_tp")["horse_ids"]
    ok(_log(client))
    if ground == "lead":   # and a refusal still names them
        assert _refused(_log(client, "trainer_3"))


def test_an_enrollment_ended_early_runs_to_its_end_date(client, db, restricted):
    db.training_enrollments.update_one({"id": restricted["id"]}, {"$set": {
        "state": "ended", "ended_from_state": "accepted", "effective_to": "2099-01-12"}})
    ok(_log(client, day="2099-01-12"))
    assert _refused(_log(client, day="2099-01-13"), leads=())


# ---------------------------------------------------------------- management, substitution, the day

def test_management_keeps_logging_and_naming_the_trainer(client, db, restricted):
    made = ok(_log(client, "manager_tp", horse="h2", trainer_id="trainer_2"))
    assert db.training.find_one({"id": made["id"]})["trainer_id"] == "trainer_2"
    assert _loggable(client, "manager_tp")["restricted"] is False


def test_substitution_stays_open(client, db, restricted):
    session = ok(_log(client))
    ok(client.post(f"/api/training/{session['id']}/substitute", headers=h("trainer_tp"),
                   json={"reason": "Cover", "substitute_trainer_id": "trainer_3", "substitute_horse_id": "h2"}))


def test_a_sessions_time_is_read_on_the_barns_day(client, db, restricted):
    # The barn reads America/New_York: 02:00Z on 2 Nov 2026 is still 1 Nov there, before the training began.
    assert _refused(_log(client, day="2026-11-02T02:00:00Z"), leads=())
    ok(_log(client, day="2026-11-02T12:00:00Z"))


@pytest.mark.parametrize("value", ["", "2026-11-01 ", "2026/11/01", "2099-02-30", "soon"],
                         ids=["blank", "trailing-space", "slashes", "no-such-day", "words"])
def test_a_date_that_cant_be_read_is_refused_not_judged_as_today(client, db, restricted, value):
    refused = _log(client, day=value)
    assert refused.status_code == 422 and refused.json()["detail"] == logging_rules.BAD_DATE
    assert db.training.count_documents({}) == 0


def test_an_unreadable_date_is_logged_as_before_with_the_switch_off(client, db, restricted, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    ok(_log(client, "trainer_3", day="soon"))


def test_the_loggable_list_refuses_a_date_it_cant_read(client, db, restricted):
    assert client.get("/api/training/loggable-horses?date=2099-02-30", headers=h("trainer_tp")).status_code == 422


def test_the_loggable_list_reads_the_day_asked(client, db, restricted):
    assert _loggable(client, "trainer_tp", day="2026-11-01")["horse_ids"] == []
    assert _loggable(client, "trainer_tp", day="2026-11-02")["horse_ids"] == ["h1"]


def test_an_archived_horse_is_judged_as_any_other_and_the_list_agrees_with_the_form(client, db, restricted):
    # POST /training has never refused an archived horse; the named ground reads it as the lead and grant grounds do.
    db.horses.update_one({"id": "h2"}, {"$set": {"trainer_id": "trainer_2", "archived_at": "2099-01-01T00:00:00+00:00"}})
    assert _loggable(client, "trainer_2")["horse_ids"] == ["h2"]
    ok(_log(client, "trainer_2", horse="h2"))


# ---------------------------------------------------------------- the import

def _preview(client, user, csv_text):
    response = client.post("/api/onboarding/csv-preview", headers=h(user), json={"kind": "training", "csv_text": csv_text})
    assert response.status_code == 200, response.text
    return response.json()


def test_an_import_refuses_rows_the_trainer_may_not_log(client, db, restricted):
    reviews = _preview(client, "trainer_tp", "horse,date\nApple,2099-01-10\nApple,2026-11-01\nBerry,2099-01-10\n")["row_reviews"]
    assert reviews[0]["status"] == "ready"
    assert [(r["status"], r["messages"]) for r in reviews[1:]] == [("error", [f"{NOT_YOURS} Ask barn management to add you."])] * 2


def test_an_import_reads_names_and_days_as_its_rows_resolve_them(client, db, restricted):
    reviews = _preview(client, "trainer_tp", "horse,date\n  apple ,2099-01-10\nAPPLE,2099-02-30\n")["row_reviews"]
    assert reviews[0]["status"] == "ready"
    assert (reviews[1]["status"], reviews[1]["messages"]) == ("error", [logging_rules.BAD_DATE])


def test_an_import_with_the_switch_on_commits_what_the_trainer_may_log(client, db, restricted):
    preview = _preview(client, "trainer_tp", "horse,date\nApple,2099-01-10\n")
    committed = ok(client.post("/api/onboarding/csv-commit", headers=h("trainer_tp"),
                               json={"kind": "training", "rows": preview["rows"], "reviewed": True}))
    assert committed["created"] == 1 and db.training.find_one({})["trainer_id"] == "trainer_tp"


def test_an_import_doesnt_log_under_a_grant(client, db, restricted):
    # Each session under a grant is counted as it's logged on the form; an import logs many at once, uncounted.
    _grant(client, session_limit=1)
    reviews = _preview(client, "trainer_2", "horse,date\nApple,2099-01-10\nApple,2099-01-11\n")["row_reviews"]
    assert [(r["status"], r["messages"]) for r in reviews] == [("error", [logging_rules.GRANT_ON_FORM])] * 2
    ok(_log(client, "trainer_2"))


def test_an_import_row_naming_one_of_two_delegators_is_judged_on_that_trainer(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    db.delegations.insert_one({"id": "del_t2", "barn_id": "barn_tp", "from_user_id": "trainer_2", "to_user_id": "assist_tp",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2020-01-01T00:00:00+00:00", "ends_at": "2999-01-01T00:00:00+00:00"})
    reviews = _preview(client, "assist_tp",
                       "horse,date,trainer\nApple,2099-01-10,trainer_2\nApple,2099-01-11,trainer_tp\n")["row_reviews"]
    assert reviews[0]["messages"] == ["Trainer 'trainer_2' isn't named on or leading this horse on 2099-01-10."]
    assert reviews[1]["status"] == "ready"


def test_an_imports_trainer_column_names_only_a_trainer_the_delegate_acts_for(client, db, restricted, person):
    _delegate(db, person, "trainer_tp")
    response = client.post("/api/onboarding/csv-preview", headers=h("assist_tp"),
                           json={"kind": "training", "csv_text": "horse,date,trainer\nApple,2099-01-10,trainer_2\n"})
    assert response.status_code == 200, response.text
    assert response.json()["row_reviews"][0]["messages"] == [logging_rules.NOT_THEIRS]


def test_an_import_refusal_names_the_lead(client, db, restricted):
    reviews = _preview(client, "trainer_3", "horse,date\nApple,2099-01-10\n")["row_reviews"]
    assert reviews[0]["messages"] == [f"{NOT_YOURS} Ask trainer_tp or barn management to add you."]


def test_a_refused_row_isnt_written_by_committing_it_anyway(client, db, restricted):
    preview = _preview(client, "trainer_3", "horse,date\nApple,2099-01-10\n")
    committed = ok(client.post("/api/onboarding/csv-commit", headers=h("trainer_3"),
                               json={"kind": "training", "rows": preview["rows"], "reviewed": True}))
    assert (committed["created"], committed["errors"]) == (0, 1) and db.training.count_documents({}) == 0


def test_an_import_with_the_switch_off_is_as_before(client, db, restricted, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert _preview(client, "trainer_3", "horse,date\nApple,2099-01-10\n")["row_reviews"][0]["status"] == "ready"
