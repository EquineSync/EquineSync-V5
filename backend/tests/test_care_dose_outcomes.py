"""Founder C58 (3 Nov 2026) on the dose a person records: administered, partial, not given, refused and error, each with
the actual amount and time and, where needed, a reason; an error tells barn management, the owner side and a vet holding
a grant, and never suggests a treatment (core/care_dose_outcomes.py, CARE_DOSE_OUTCOMES_ENABLED). A dose given on the
Medications screen is a Task Engine completion. Real app and MongoDB."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import notifications
from core import care_dose_outcomes as doses
from core import care_task_outcomes as outcomes
from core.auth import create_token

BARN = "barn_dose_words"
TIME = "2026-11-07T08:00:00+00:00"


def _iso(**ago) -> str:
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


def _person(db, uid: str, role: str, barn: str = BARN):
    db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                         "role": role, "barn_id": barn, "email_verified": True, "account_status": "active",
                         "role_status": "active", "created_at": _iso()})
    return {"Authorization": f"Bearer {create_token(uid, role, barn)}"}


@pytest.fixture
def world(client, app_database, monkeypatch):   # after the client, which clears the database
    monkeypatch.setenv(doses.ENV, "1")
    monkeypatch.delenv(outcomes.ENV, raising=False)
    outcomes._claim_index_ready.clear()
    db = app_database
    db.barns.insert_one({"id": BARN, "name": "Dose Words Barn", "status": "active"})
    people = {name: _person(db, uid, role) for name, uid, role in (
        ("groom", "dw_groom", "groom"), ("manager", "dw_manager", "barn_manager"),
        ("barn_owner", "dw_barn_owner", "barn_owner"), ("owner", "dw_owner", "horse_owner"),
        ("vet", "dw_vet", "veterinarian"), ("farrier", "dw_farrier", "farrier"),
        ("old_vet", "dw_old_vet", "veterinarian"), ("removed", "dw_removed", "barn_manager"))}
    _person(db, "dw_elsewhere", "barn_manager", barn="barn_other")
    db.horses.insert_one({"id": "h_dw", "barn_id": BARN, "name": "Comet", "status": "active", "created_at": _iso(),
                          "owner_id": "dw_owner", "removed_custodian_user_ids": ["dw_removed"]})
    for grantee, status in (("dw_vet", "active"), ("dw_farrier", "active"), ("dw_old_vet", "revoked")):
        db.horse_access_grants.insert_one({"id": f"g_{grantee}", "horse_id": "h_dw", "barn_id": BARN,
                                           "grant_type": "ledger_view", "category": "provider",
                                           "grantee_user_id": grantee, "status": status})
    return db, people


def _task(db, task_id="dose", category="medication"):
    db.tasks.insert_one({"id": task_id, "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": category,
                         "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": ["h_dw"],
                         "priority": "normal", "payload": {"med_name": "Bute", "dose": 2, "unit": "g"},
                         "created_at": _iso(), "updated_at": _iso()})


def _complete(client, who, *, outcome, task_id="dose", key="dw-device-1", **body):
    return client.post(f"/api/tasks/{task_id}/complete", headers=who,
                       json={"client_completion_id": key, "outcome": outcome, **body})


def _live(db, task_id="dose"):
    return list(db.task_completions.find({"task_id": task_id, "voided": {"$ne": True}}, {"_id": 0}))


def _notices(db):
    return sorted(db.notifications.find({"event_type": doses.NOTICE_EVENT}, {"_id": 0}), key=lambda n: n["user_id"])


# ---------------- what a dose must say ----------------

def test_the_five_words_sit_over_the_engines_outcomes():
    assert {o: doses.word(o) for o in outcomes.OUTCOMES} == {
        "done": "administered", "partial": "partial", "skipped": "not given", "refused": "refused", "issue": "error"}


def test_administered_records_the_amount_actually_given(client, world):
    db, people = world
    _task(db)
    given = _complete(client, people["groom"], outcome="done", payload_actual={"amount": " 2 g "}, completed_at=_iso(minutes=3))
    assert given.status_code == 200, given.text
    (row,) = _live(db)
    assert row["outcome"] == "done" and row["payload_actual"]["amount"] == "2 g"


@pytest.mark.parametrize("outcome,extra", [("done", {}), ("partial", {"notes": "spat some out"}),
                                           ("issue", {"notes": "gave twice"})])
@pytest.mark.parametrize("amount", [None, "", "some", "2", 2])
def test_a_dose_that_was_given_says_how_much(client, world, outcome, extra, amount):
    db, people = world
    _task(db)
    sent = {} if amount is None else {"amount": amount}
    refused = _complete(client, people["groom"], outcome=outcome, payload_actual=sent, **extra)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == {"code": "care_dose_amount_required", "message": doses.AMOUNT_REQUIRED}
    assert _live(db) == [] and db.tasks.find_one({"id": "dose"})["status"] == "scheduled"


@pytest.mark.parametrize("outcome", ["skipped", "refused"])
def test_a_dose_not_given_has_no_amount(client, world, outcome):
    db, people = world
    _task(db)
    refused = _complete(client, people["groom"], outcome=outcome, payload_actual={"amount": "2 g", "reason": "x"})
    assert refused.json()["detail"]["code"] == "care_dose_amount_not_expected"
    ok = _complete(client, people["groom"], outcome=outcome, payload_actual={"reason": "horse would not take it"},
                   key="dw-device-2")
    assert ok.status_code == 200, ok.text


@pytest.mark.parametrize("outcome,payload", [("partial", {"amount": "1 g"}), ("skipped", {}), ("refused", {}),
                                             ("issue", {"amount": "4 g"})])
def test_each_word_but_administered_says_why(client, world, outcome, payload):
    db, people = world
    _task(db)
    refused = _complete(client, people["groom"], outcome=outcome, payload_actual=payload, notes="   ")
    assert refused.json()["detail"] == {"code": "care_dose_reason_required", "message": doses.REASON_REQUIRED}
    assert _live(db) == []


@pytest.mark.parametrize("when,code", [("2026-11-07T08:00:00", "care_dose_time_unreadable"),
                                       ("yesterday", "care_dose_time_unreadable"),
                                       ("2099-01-01T00:00:00+00:00", "care_dose_time_ahead")])
def test_the_time_given_is_a_real_time_and_not_ahead(client, world, when, code):
    db, people = world
    _task(db)
    refused = _complete(client, people["groom"], outcome="done", payload_actual={"amount": "2 g"}, completed_at=when)
    assert refused.json()["detail"]["code"] == code and _live(db) == []


def test_the_refused_button_still_records_a_refusal(client, world):
    db, people = world
    _task(db)
    skipped = client.post("/api/tasks/dose/skip", headers=people["groom"],
                          json={"client_completion_id": "dw-skip", "refused": True, "reason": "Horse refused"})
    assert skipped.status_code == 200, skipped.text
    assert _live(db)[0]["outcome"] == "refused"


def test_other_care_is_untouched(client, world):
    db, people = world
    _task(db, task_id="hay", category="feed")
    assert _complete(client, people["groom"], outcome="done", task_id="hay").status_code == 200


def test_with_the_switch_off_a_dose_records_as_before(client, world, monkeypatch):
    db, people = world
    monkeypatch.delenv(doses.ENV)
    _task(db)
    assert _complete(client, people["groom"], outcome="done").status_code == 200
    assert _notices(db) == []


# ---------------- an error tells the people C58 names ----------------

def test_an_error_tells_management_the_owner_and_a_vet_with_a_grant(client, world):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"},
                     notes="gave the evening dose as well")
    assert made.status_code == 200, made.text
    told = {n["user_id"]: n for n in _notices(db)}
    assert sorted(told) == ["dw_barn_owner", "dw_manager", "dw_owner", "dw_vet"]
    # not the recorder, not a removed custodian, not a farrier, not a revoked vet, not another barn's manager
    assert told["dw_manager"]["link"] == "/medications" and told["dw_owner"]["link"] == "/owner/horses/h_dw"
    assert told["dw_vet"]["link"] is None
    for notice in told.values():
        assert notice["title"] == "Medication error recorded: Bute for Comet"
        assert notice["summary"] == "Dw Groom recorded an error with this dose. The barn is following it up."
        assert "evening dose" not in str(notice)   # what happened stays on the record, not in a notice
    completion_id = made.json()["completion"]["id"]
    assert {n["event_id"] for n in told.values()} == {completion_id}


def test_a_replayed_error_tells_no_one_twice(client, world):
    db, people = world
    _task(db)
    body = {"outcome": "issue", "payload_actual": {"amount": "4 g"}, "notes": "twice"}
    assert _complete(client, people["groom"], **body).status_code == 200
    assert _complete(client, people["groom"], **body).status_code == 200   # the device retries
    assert len(_notices(db)) == 4


@pytest.mark.parametrize("outcome,payload", [("done", {"amount": "2 g"}), ("partial", {"amount": "1 g"}),
                                             ("refused", {}), ("skipped", {})])
def test_no_other_word_sends_an_error_notice(client, world, outcome, payload):
    db, people = world
    _task(db)
    assert _complete(client, people["groom"], outcome=outcome, payload_actual=payload, notes="why").status_code == 200
    assert _notices(db) == []


def test_a_notice_that_fails_never_undoes_the_dose(client, world, monkeypatch):
    db, people = world
    _task(db)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("notice store down")
    monkeypatch.setattr(doses, "_notify", broken)
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"}, notes="twice")
    assert made.status_code == 200, made.text
    assert _live(db)[0]["outcome"] == "issue"


# ---------------- the inbox never calls a problem done ----------------

@pytest.mark.parametrize("outcome,text", [("done", "Bute marked done"), (None, "Bute marked done"),
                                          ("partial", "Bute partly done"), ("issue", "Bute: problem recorded")])
def test_the_inbox_says_what_was_recorded(outcome, text):
    snapshot = {"title": "Bute", **({"outcome": outcome} if outcome else {})}
    assert notifications._summarize({"event_type": "task.completed", "payload_snapshot": snapshot}) == text
