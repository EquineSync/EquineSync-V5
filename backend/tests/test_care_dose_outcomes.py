"""Founder C58 (3 Nov 2026) on the dose a person records: administered, partial, not given, refused and error, each with
the actual amount and time and, where needed, a reason; an error tells barn management, the owner side and a vet holding
a grant, and never suggests a treatment (core/care_dose_outcomes.py, CARE_DOSE_OUTCOMES_ENABLED). A dose given on the
Medications screen is a Task Engine completion. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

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
        ("old_vet", "dw_old_vet", "veterinarian"), ("removed", "dw_removed", "barn_manager"),
        ("ended_vet", "dw_ended_vet", "veterinarian"), ("suspended", "dw_suspended", "barn_manager"),
        ("suspended_vet", "dw_suspended_vet", "veterinarian"))}
    db.users.update_many({"id": {"$in": ["dw_suspended", "dw_suspended_vet"]}}, {"$set": {"account_status": "suspended"}})
    _person(db, "dw_elsewhere", "barn_manager", barn="barn_other")
    db.horses.insert_one({"id": "h_dw", "barn_id": BARN, "name": "Comet", "status": "active", "created_at": _iso(),
                          "owner_id": "dw_owner", "removed_custodian_user_ids": ["dw_removed"]})
    for grantee, status in (("dw_vet", "active"), ("dw_farrier", "active"), ("dw_old_vet", "revoked"),
                            ("dw_suspended_vet", "active")):   # an active grant, but the account is suspended
        db.horse_access_grants.insert_one({"id": f"g_{grantee}", "horse_id": "h_dw", "barn_id": BARN,
                                           "grant_type": "ledger_view", "category": "provider",
                                           "grantee_user_id": grantee, "status": status})
    db.horse_access_grants.insert_one({"id": "g_ended", "horse_id": "h_dw", "barn_id": BARN, "grant_type": "ledger_view",
                                       "category": "provider", "grantee_user_id": "dw_ended_vet", "status": "active",
                                       "ends_at": _iso(days=2)})   # still marked active, but its end has passed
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
    # not the recorder, a removed custodian, a farrier, a revoked or ended grant, a suspended account, another barn
    assert told["dw_manager"]["link"] == "/medications" and told["dw_owner"]["link"] == "/owner/horses/h_dw"
    assert told["dw_vet"]["link"] is None
    for notice in told.values():
        assert notice["title"] == "Medication error recorded: Bute for Comet"
        assert notice["summary"] == "Dw Groom recorded an error with this dose. The barn is following it up."
        assert "evening dose" not in str(notice)   # what happened stays on the record, not in a notice
    completion_id = made.json()["completion"]["id"]
    assert {n["event_id"] for n in told.values()} == {completion_id}


def test_each_person_is_told_about_their_own_horses_only(client, world):
    """A dose task can link horses with different owners. The bell shows each notice's title, so an owner, or a vet
    with a grant on one horse, is told about that horse only; barn management is told about both (review of #1508)."""
    db, people = world
    _person(db, "dw_owner_b", "horse_owner")
    db.horses.insert_one({"id": "h_dw_b", "barn_id": BARN, "name": "Willow", "status": "active", "created_at": _iso(),
                          "owner_id": "dw_owner_b"})
    db.tasks.insert_one({"id": "dose", "tenant_id": "default", "barn_id": BARN, "title": "Bute", "category": "medication",
                         "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": ["h_dw", "h_dw_b"],
                         "priority": "normal", "payload": {"med_name": "Bute", "dose": 2, "unit": "g"},
                         "created_at": _iso(), "updated_at": _iso()})
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"}, notes="both")
    assert made.status_code == 200, made.text
    told = {n["user_id"]: n for n in _notices(db)}
    assert told["dw_manager"]["title"] == "Medication error recorded: Bute for Comet, Willow"
    assert sorted(told["dw_manager"]["subject_horse_ids"]) == ["h_dw", "h_dw_b"]
    for uid, name, horse in (("dw_owner", "Comet", "h_dw"), ("dw_vet", "Comet", "h_dw"), ("dw_owner_b", "Willow", "h_dw_b")):
        # The medicine is one line for both horses, so it can name the other's treatment (G-067): held from each
        assert told[uid]["title"] == f"Medication error recorded: a medication for {name}", uid
        assert told[uid]["subject_horse_ids"] == [horse], uid
    assert "Willow" not in str(told["dw_owner"]) and "Comet" not in str(told["dw_owner_b"])


def test_a_task_with_no_medicine_name_never_puts_its_own_title_in_the_notice(client, world):
    """The task's title is free text ("Bute for Comet and Willow"), so it is never the medicine (#1508 review)."""
    db, people = world
    db.tasks.insert_one({"id": "dose", "tenant_id": "default", "barn_id": BARN, "title": "Bute for Comet and Willow",
                         "category": "medication", "status": "scheduled", "scheduled_at": TIME, "linked_horse_ids": ["h_dw"],
                         "priority": "normal", "payload": {"dose": 2, "unit": "g"}, "created_at": _iso(), "updated_at": _iso()})
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"}, notes="gave it twice")
    assert made.status_code == 200, made.text
    titles = {n["title"] for n in _notices(db)}
    assert titles == {"Medication error recorded: a medication for Comet"}
    assert all(n.get(doses.TITLE_SCOPED) is True for n in _notices(db))


def test_a_notice_written_before_titles_were_scoped_reads_with_the_generic_title(client, world):
    """A row from before #1508 holds one shared title naming every horse on the task; the bell's list shows the generic
    words for it, while a scoped notice keeps its own title."""
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome="issue", payload_actual={"amount": "4 g"}, notes="gave it twice")
    assert made.status_code == 200, made.text
    db.notifications.insert_one({"id": "old_dose_error", "user_id": "dw_owner", "event_type": doses.NOTICE_EVENT,
                                 "category": doses.NOTICE_CATEGORY, "barn_id": BARN,
                                 "title": "Medication error recorded: Bute for Comet, Willow", "summary": "x",
                                 "occurred_at": TIME, "read_at": None, "created_at": TIME})
    db.notifications.insert_one({"id": "old_ward_copy", "user_id": "dw_owner", "event_type": doses.NOTICE_EVENT,
                                 "category": doses.NOTICE_CATEGORY, "barn_id": BARN, "guardian_copy_for": "ward_1",
                                 "title": "For Amy: Medication error recorded: Bute for Comet, Willow", "summary": "x",
                                 "occurred_at": TIME, "read_at": None, "created_at": TIME})
    listed = client.get("/api/notifications", headers=people["owner"])
    assert listed.status_code == 200, listed.text
    by_id = {n["id"]: n for n in listed.json()["items"]}
    assert by_id["old_dose_error"]["title"] == doses.GENERIC_TITLE and "Willow" not in str(by_id["old_dose_error"])
    assert by_id["old_ward_copy"]["title"] == "For Amy: Medication error recorded"   # still says which child
    assert "Willow" not in str(by_id["old_ward_copy"])
    scoped = [n for n in listed.json()["items"] if n["id"] != "old_dose_error" and n["event_type"] == doses.NOTICE_EVENT]
    assert scoped and scoped[0]["title"] == "Medication error recorded: Bute for Comet"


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


def test_when_finding_who_to_tell_fails_the_dose_stands_and_a_replay_tells_them(client, world, monkeypatch):
    db, people = world
    _task(db)
    real = doses._vets_with_a_grant

    async def broken(*_args, **_kwargs):
        raise RuntimeError("grants unreadable")
    monkeypatch.setattr(doses, "_vets_with_a_grant", broken)
    body = {"outcome": "issue", "payload_actual": {"amount": "4 g"}, "notes": "twice"}
    first = _complete(client, people["groom"], **body)
    assert first.status_code == 200, first.text   # never a 500 after the dose is committed
    assert _live(db)[0]["outcome"] == "issue" and _notices(db) == []
    monkeypatch.setattr(doses, "_vets_with_a_grant", real)
    again = _complete(client, people["groom"], **body)   # the device retries the same record
    assert again.status_code == 200 and again.json()["deduped"] is True
    assert sorted(n["user_id"] for n in _notices(db)) == ["dw_barn_owner", "dw_manager", "dw_owner", "dw_vet"]


def test_an_error_recorded_on_top_of_a_dose_already_given_still_tells_them(client, world):
    db, people = world
    _task(db)
    assert _complete(client, people["manager"], outcome="done", payload_actual={"amount": "2 g"}).status_code == 200
    second = _complete(client, people["groom"], outcome="issue", key="dw-device-2", payload_actual={"amount": "2 g"},
                       notes="gave it again, not knowing")
    assert second.status_code == 200, second.text
    duplicate = db.task_completions.find_one({"client_completion_id": "dw-device-2"}, {"_id": 0})
    assert duplicate["voided"] is True and duplicate["outcome"] == "issue"
    told = _notices(db)
    assert sorted(n["user_id"] for n in told) == ["dw_barn_owner", "dw_manager", "dw_owner", "dw_vet"]
    assert {n["event_id"] for n in told} == {duplicate["id"]}


def _correct(db, completion_id, outcome, *, who="dw_manager", role="barn_manager", key="fix-dose-1"):
    async def go():
        from task_engine import TaskEngine
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            body = outcomes.CorrectionIn(client_correction_id=key, completion_id=completion_id, outcome=outcome,
                                         reason="looked again at what happened")
            return await outcomes.correct(mongo[db.name], TaskEngine(mongo[db.name]),
                                          user={"id": who, "role": role, "barn_id": BARN, "full_name": "Dw Manager"},
                                          barn_id=BARN, task_id="dose", body=body, is_lead=True)
        finally:
            mongo.close()
    return asyncio.run(go())


@pytest.mark.parametrize("before,payload,after", [("done", {"amount": "2 g"}, "refused"),
                                                  ("done", {"amount": "2 g"}, "skipped"),
                                                  ("refused", {"reason": "spat out"}, "done"),
                                                  ("skipped", {"reason": "not given"}, "partial"),
                                                  ("done", {"amount": "2 g"}, "partial"),
                                                  ("partial", {"amount": "1 g", "reason": "spat some"}, "done"),
                                                  ("issue", {"amount": "4 g", "reason": "twice"}, "done"),
                                                  ("issue", {"amount": "4 g", "reason": "twice"}, "partial"),
                                                  ("refused", {"reason": "spat out"}, "issue")])
def test_a_correction_never_adds_or_strands_an_amount(client, world, before, payload, after):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome=before, payload_actual=payload)
    with pytest.raises(HTTPException) as refused:
        _correct(db, made.json()["completion"]["id"], after)
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "care_dose_correction_by_void"
    assert db[outcomes.CORRECTIONS].count_documents({}) == 0 and _live(db)[0]["outcome"] == before


@pytest.mark.parametrize("before,payload,after", [("refused", {"reason": "spat out"}, "skipped"),
                                                  ("skipped", {"reason": "not given"}, "refused")])
def test_a_correction_within_the_same_amount_rule_stands(client, world, before, payload, after):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome=before, payload_actual=payload)
    told_before = _notices(db)   # an error recorded at first has told them already
    _correct(db, made.json()["completion"]["id"], after)
    assert _live(db)[0]["outcome"] == after and _notices(db) == told_before   # the correction tells no one more


def test_a_partial_dose_found_to_be_an_error_is_corrected_and_tells_them(client, world):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome="partial", payload_actual={"amount": "1 g"}, notes="spat some")
    _correct(db, made.json()["completion"]["id"], "issue")
    assert _live(db)[0]["outcome"] == "issue" and len(_notices(db)) == 3


def test_a_dose_corrected_to_an_error_tells_the_people_c58_names(client, world):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome="done", payload_actual={"amount": "4 g"})
    _correct(db, made.json()["completion"]["id"], "issue")
    told = _notices(db)
    # the manager who corrected it knows; the groom who first recorded it is not someone C58 names
    assert sorted(n["user_id"] for n in told) == ["dw_barn_owner", "dw_owner", "dw_vet"]
    assert {n["event_id"] for n in told} == {made.json()["completion"]["id"]}


# ---------------- the inbox never calls a problem done ----------------

@pytest.mark.parametrize("outcome,text", [("done", "Bute marked done"), (None, "Bute marked done"),
                                          ("partial", "Bute partly done"), ("issue", "Bute: problem recorded")])
def test_the_inbox_says_what_was_recorded(outcome, text):
    snapshot = {"title": "Bute", **({"outcome": outcome} if outcome else {})}
    assert notifications._summarize({"event_type": "task.completed", "payload_snapshot": snapshot}) == text


def test_a_correction_to_an_error_that_could_not_tell_anyone_tells_them_on_resend(client, world, monkeypatch):
    db, people = world
    _task(db)
    made = _complete(client, people["groom"], outcome="done", payload_actual={"amount": "4 g"})
    from core import barn_members
    real = barn_members.member_ids

    async def broken(*_args, **_kwargs):
        raise RuntimeError("members unreadable")
    monkeypatch.setattr(barn_members, "member_ids", broken)
    _correct(db, made.json()["completion"]["id"], "issue")   # applied; nobody could be told
    assert _live(db)[0]["outcome"] == "issue" and _notices(db) == []
    monkeypatch.setattr(barn_members, "member_ids", real)
    _correct(db, made.json()["completion"]["id"], "issue")   # the same correction, sent again
    assert sorted(n["user_id"] for n in _notices(db)) == ["dw_barn_owner", "dw_owner", "dw_vet"]


def test_with_the_switch_off_a_correction_to_an_error_tells_no_one(client, world, monkeypatch):
    db, people = world
    monkeypatch.delenv(doses.ENV)
    _task(db)
    made = _complete(client, people["groom"], outcome="done")
    _correct(db, made.json()["completion"]["id"], "issue")
    assert _live(db)[0]["outcome"] == "issue" and _notices(db) == []


# ---------------- what the Medications screen is told ----------------

def test_the_screen_is_told_each_word_and_the_amount_rule_only_where_it_is_on(client, world, monkeypatch):
    db, people = world
    on = client.get("/api/care/dose-outcomes", headers=people["groom"])
    assert on.status_code == 200, on.text
    body = on.json()
    assert [(o["outcome"], o["word"], o["amount"], o["reason"]) for o in body["outcomes"]] == [
        ("done", "administered", True, False), ("partial", "partial", True, True),
        ("skipped", "not given", False, True), ("refused", "refused", False, True), ("issue", "error", True, True)]
    import re
    pattern = re.compile(body["amount_pattern"], re.IGNORECASE)   # the server's own rule, as the screen uses it
    assert pattern.match("2 g") and pattern.match("1.5 ml") and not pattern.match("some") and not pattern.match("2")
    assert body["clock_skew_seconds"] == 300
    assert client.get("/api/care/dose-outcomes", headers=people["owner"]).status_code == 403
    monkeypatch.delenv(doses.ENV)
    assert client.get("/api/care/dose-outcomes", headers=people["groom"]).status_code == 404


def test_the_screens_fallback_rules_are_the_servers():
    """The Medications screen falls back to a copy of these rules while it can't ask; the copy must not drift."""
    import json
    import re
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "doseOutcomes.js").read_text()
    block = source[source.index("export const FALLBACK_RULES"):source.index("const KEPT")]
    pattern = json.loads('"' + re.search(r'amount_pattern: "(.*?)",\n', block).group(1) + '"')
    rules = doses.rules()
    assert pattern == rules["amount_pattern"]
    shown = re.findall(r'outcome: "(\w+)", word: "([\w ]+)", amount: (true|false), reason: (true|false)', block)
    assert [(o, w, a == "true", r == "true") for o, w, a, r in shown] == [
        (o["outcome"], o["word"], o["amount"], o["reason"]) for o in rules["outcomes"]]
    assert f"clock_skew_seconds: {rules['clock_skew_seconds']}," in block
