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


def test_the_loggable_list_reads_the_day_asked(client, db, restricted):
    assert _loggable(client, "trainer_tp", day="2026-11-01")["horse_ids"] == []
    assert _loggable(client, "trainer_tp", day="2026-11-02")["horse_ids"] == ["h1"]


def test_an_archived_horse_named_on_a_trainer_isnt_offered(client, db, restricted):
    db.horses.update_one({"id": "h2"}, {"$set": {"trainer_id": "trainer_2", "archived_at": "2099-01-01T00:00:00+00:00"}})
    assert _loggable(client, "trainer_2")["horse_ids"] == []


# ---------------------------------------------------------------- the import

def _preview(client, user, csv_text):
    response = client.post("/api/onboarding/csv-preview", headers=h(user), json={"kind": "training", "csv_text": csv_text})
    assert response.status_code == 200, response.text
    return response.json()


def test_an_import_refuses_rows_the_trainer_may_not_log(client, db, restricted):
    reviews = _preview(client, "trainer_tp", "horse,date\nApple,2099-01-10\nApple,2026-11-01\nBerry,2099-01-10\n")["row_reviews"]
    assert reviews[0]["status"] == "ready"
    assert [(r["status"], r["messages"]) for r in reviews[1:]] == [("error", [f"{NOT_YOURS} Ask barn management to add you."])] * 2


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
