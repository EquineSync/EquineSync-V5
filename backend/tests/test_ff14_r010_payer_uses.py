"""FF-14-R010 (c): the person who pays for an agreement sees the lessons it was used on, on their Trainer Agreements page,
and may ask the trainer about one, while they pay.

The count and the uses are My Lessons' own (core/own_lessons), so the two pages can't differ. Only the payer of the
version in force today reads them; a former payer, a proposed payer or anyone else gets the page's one refusal, and no
lesson is read for them. Paying opens nothing about a minor that My Lessons wouldn't show that person, and gives no
ground to ask about a minor. One rule (core/agreement_payer.pays_for) decides the control, the send, the trainer's list
and the answer.

Uses the allowance counting tests' app, logins and records (test_ff14_r002_allowance_counting) and the helpers of the
usage detail and Ask Trainer tests. Real MongoDB and the real routes."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from test_ff14_r002_allowance_counting import ON, ctx, ok  # noqa: F401  (ctx is that file's fixture)
from test_ff14_r010_ask_trainer import (
    ANSWER_REFUSED, ASK, BODY, REFUSED, aged, answer, answers, minor, on_motor, open_for, questions, stored)
from test_ff14_r010_usage_detail import AGREEMENT_USE, allowance, login, on_day

WEDNESDAY = datetime(2026, 3, 4, 18, tzinfo=timezone.utc)   # 4 March on the barn's clock; its week began 2 March
MONDAY = "2026-03-02T10:00:00-06:00"
GONE = "Agreement unavailable"


@pytest.fixture
def c(ctx, monkeypatch):  # noqa: F811
    monkeypatch.setenv("TRAINING_FEATURES", ON)
    monkeypatch.setenv("COMMS_FEATURES", "lesson_questions")
    on_day(monkeypatch, WEDNESDAY)
    return ctx


def propose(c, payer, **terms):
    return ok(c.call("POST", "/billing/trainer-bindings",
                     c.proposal(**{"count": 2, "period": "weekly", "payer_user_id": payer, **terms})))


def paid_by(c, name="sponsor", role="parent", **terms):
    """This person's login and the agreement they pay for, proposed by the trainer and accepted by them. The fixture's
    ``c.payer`` is the rider's own login."""
    uid = c.headers.get(name) and f"{c.key}-{name}" or login(c, name, role)
    row = propose(c, uid, **terms)
    ok(c.call("POST", f"/billing/trainer-bindings/agreements/{row['agreement_id']}/respond",
              {"version": row["version"], "accept": True, "confirmed": True}, role=name))
    return uid, row["agreement_id"]


def taught(c, start=MONDAY, **extra):
    lesson = c.lesson(start, **extra)
    ok(c.complete(lesson))
    return lesson


def read(c, agreement, role="sponsor"):
    return c.call("GET", f"/billing/trainer-bindings/agreements/{agreement}/uses", role=role)


def row_for(c, agreement, role="sponsor"):
    return ok(read(c, agreement, role))["allowance"]


def gone(response):
    assert (response.status_code, response.json().get("detail")) == (404, GONE), response.text


def ask(c, agreement, lesson, role="sponsor", body=BODY, request_id="ask-payer-0001"):
    return c.call("POST", ASK, {"request_id": request_id, "allowance_id": "contract:" + agreement, "lesson_id": lesson,
                                "body": body}, role=role)


def refused(response, words=REFUSED):
    assert (response.status_code, response.json().get("detail")) == (403, words), response.text


def state(c, agreement, role="sponsor"):
    return [(use.get("question"), use.get("can_ask")) for use in row_for(c, agreement, role)["uses"]]


def takes_over(c, agreement, name="next"):
    """Another adult accepts paying from today, by a later version of the same agreement."""
    uid = c.headers.get(name) and f"{c.key}-{name}" or login(c, name, "parent")
    c.amend(agreement, "2026-03-04", payer_user_id=uid, accepted_by=uid, responded_by=uid)
    return uid


def ends(c, agreement):
    row = c.db.trainer_billing_agreements.find_one({"id": agreement})
    ok(c.call("POST", f"/billing/trainer-bindings/agreements/{agreement}/revoke",
              {"revision": row["revision"], "reason": "Synthetic end", "confirmed": True}))


def profiled(c):
    """The rider has a student profile, linked to their own login."""
    profile = c.key + "-profile"
    c.db.student_profiles.insert_one({"id": profile, "barn_id": c.barn, "minor_status": "adult", "status": "active",
                                      "linked_user_id": c.payer})
    c.db.riders.update_one({"id": c.rider}, {"$set": {"student_profile_id": profile}})
    return profile


def test_the_payer_reads_the_same_count_and_uses_as_the_riders_my_lessons(c):
    _, agreement = paid_by(c)
    kept, given_back = taught(c), taught(c, "2026-03-03T10:00:00-06:00")
    ok(c.call("POST", f"/lessons/{given_back}/reopen", {"reason": "Marked on the wrong lesson"}))
    response = read(c, agreement)
    page = ok(response)
    assert response.headers["cache-control"] == "no-store, private"
    assert (page["agreement_id"], page["version"], page["barn_timezone"]) == (agreement, 1, "America/Chicago")
    mine = page["allowance"]
    assert [(u["lesson"]["id"], u["returned"]) for u in mine["uses"]] == [(kept, False), (given_back, True)]
    assert (mine["current_period"]["used_quarters"], mine["current_period"]["remaining_quarters"]) == (4, 4)
    # My Lessons' own row, less the rider's record id and the link to this page. A question's state is each reader's own.
    plain = [{k: use[k] for k in AGREEMENT_USE} for use in mine["uses"]]
    theirs = allowance(c, "contract_allowance", "contract:" + agreement)
    assert plain == [{k: use[k] for k in AGREEMENT_USE} for use in theirs["uses"]]
    assert {k: v for k, v in mine.items() if k != "uses"} == {
        k: v for k, v in theirs.items() if k not in ("uses", "rider_id", "source")}
    assert c.rider not in response.text and c.payer not in response.text


def _former(c, agreement):
    takes_over(c, agreement)


def _ended(c, agreement):
    c.db.trainer_billing_agreements.update_one({"id": agreement}, {"$set": {"versions.0.effective_through": "2026-03-03"}})


def _not_these_terms(c, agreement):
    c.db.trainer_billing_agreements.update_one({"id": agreement}, {"$set": {"versions.0.accepted_source_hash": "other"}})


def _accepted_by_another(c, agreement):
    c.db.trainer_billing_agreements.update_one({"id": agreement}, {"$set": {"versions.0.accepted_by": c.payer}})


def _trainer_suspended(c, agreement):
    c.db.users.update_one({"id": c.trainer}, {"$set": {"role_status": "suspended"}})


def _another_barn(c, agreement):
    c.db.trainer_billing_agreements.update_one({"id": agreement}, {"$set": {"barn_id": c.key + "-elsewhere"}})


@pytest.mark.parametrize("change", [_former, _ended, ends, _not_these_terms, _accepted_by_another, _trainer_suspended,
                                    _another_barn], ids=lambda change: change.__name__.strip("_"))
def test_someone_who_does_not_pay_now_is_refused_and_no_lesson_is_read(c, monkeypatch, change):
    _, agreement = paid_by(c)
    lesson = taught(c)
    assert [use["lesson"]["id"] for use in row_for(c, agreement)["uses"]] == [lesson]  # while they pay
    change(c, agreement)
    seen = watched(monkeypatch)
    gone(read(c, agreement))
    assert seen == []


def watched(monkeypatch):
    """The reads of a count, of uses and of lesson times from now on, by name."""
    from core import lesson_allowance, own_lessons
    seen = []

    def watch(where, name):
        real = getattr(where, name)

        async def recording(*args, **kwargs):
            seen.append(name)
            return await real(*args, **kwargs)
        monkeypatch.setattr(where, name, recording)
    for where, name in ((lesson_allowance, "current_period"), (lesson_allowance, "period_uses"),
                        (own_lessons, "_lesson_names")):
        watch(where, name)
    return seen


def test_a_proposed_payer_and_everyone_who_never_paid_are_refused(c, monkeypatch):
    """The rider and the trainer have their own pages; this one is the payer's. A proposal isn't an acceptance."""
    _, agreement = paid_by(c)
    taught(c)
    login(c, "stranger", "parent")
    waiting = propose(c, login(c, "proposed", "parent"), program_name="Synthetic second contract")["agreement_id"]
    seen = watched(monkeypatch)
    for role in ("rider", "trainer", "stranger", "proposed"):
        gone(read(c, agreement, role))
    gone(read(c, waiting, "proposed"))
    gone(read(c, "no-such-agreement"))
    assert seen == []
    ok(read(c, agreement))
    assert set(seen) == {"current_period", "period_uses", "_lesson_names"}  # what the payer's own read does


def test_a_new_payer_never_reads_the_lessons_an_earlier_payer_paid_for(c):
    """My Lessons gives no count when an agreement's accepted versions name different payers; nor does this page."""
    _, agreement = paid_by(c)
    taught(c)
    takes_over(c, agreement)
    gone(read(c, agreement))
    page = ok(read(c, agreement, "next"))
    assert page["version"] == 2
    assert "uses" not in page["allowance"] and "current_period" not in page["allowance"]


def test_a_proposed_change_leaves_the_version_in_force_on_the_page(c):
    payer, agreement = paid_by(c)
    lesson = taught(c)
    program = c.db.trainer_billing_agreements.find_one({"id": agreement})["program_id"]
    assert propose(c, payer, agreement_id=agreement, program_id=program, start="2099-01-01", through=None)["version"] == 2
    page = ok(read(c, agreement))
    assert (page["version"], [use["lesson"]["id"] for use in page["allowance"]["uses"]]) == (1, [lesson])


@pytest.mark.parametrize("link, shown", [
    ({}, True), ({"authority_scopes": ["COMMUNICATION"]}, False), ({"consent_status": "withdrawn"}, False),
], ids=["lesson_scope", "no_lesson_scope", "consent_withdrawn"])
def test_a_minors_payer_sees_uses_only_when_my_lessons_shows_them_that_minor(c, monkeypatch, link, shown):
    guardian = login(c, "sponsor", "parent")
    profile, young = minor(c, guardian)
    _, agreement = paid_by(c, beneficiary={"kind": "rider", "id": young})
    lesson = taught(c, rider_id=young)
    c.db.guardian_links.update_one({"student_profile_id": profile}, {"$set": link})
    mine = ok(c.call("GET", "/my-lessons", role="sponsor"))
    assert [rider["id"] for rider in mine["riders"]] == ([young] if shown else [])
    if shown:
        assert [use["lesson"]["id"] for use in row_for(c, agreement)["uses"]] == [lesson]
        return
    # They still pay: the terms are on their page. Only the minor's lessons are kept from them.
    assert agreement in {row["id"] for row in ok(c.call("GET", "/billing/trainer-bindings", role="sponsor"))["agreements"]}
    seen = watched(monkeypatch)
    gone(read(c, agreement))
    assert seen == []


def test_a_payer_who_is_no_guardian_never_reads_a_rider_whose_age_is_unknown(c):
    _, agreement = paid_by(c)
    lesson = taught(c)
    c.db.riders.update_one({"id": c.rider}, {"$set": {"minor_status": "unknown"}, "$unset": {"age": ""}})
    before = stored(c)
    gone(read(c, agreement))
    refused(ask(c, agreement, lesson))
    assert stored(c) == before


def test_another_record_of_the_student_that_is_not_adult_is_only_added_up(c):
    """A student agreement counts the lessons of every rider record with that profile. One record says 17: its lessons
    are in the count and the total, and none is named."""
    profile, other = profiled(c), c.key + "-second-record"
    c.db.riders.insert_one({"id": other, "barn_id": c.barn, "full_name": "Synthetic second record", "minor_status": "adult",
                            "age": 30, "trainer_id": c.trainer, "status": "active", "student_profile_id": profile})
    _, agreement = paid_by(c, count=3, beneficiary={"kind": "student", "id": profile})
    mine, theirs = taught(c), taught(c, "2026-03-03T10:00:00-06:00", rider_id=other)
    assert [use["lesson"]["id"] for use in row_for(c, agreement)["uses"]] == [mine, theirs]
    c.db.riders.update_one({"id": other}, {"$set": {"minor_status": "minor_13_to_17", "age": 17}})
    response = read(c, agreement)
    row = ok(response)["allowance"]
    assert [use["lesson"]["id"] for use in row["uses"]] == [mine]
    assert (row["current_period"]["used_quarters"], row["other_riders_quarters"]) == (8, 4)
    assert theirs not in response.text


def test_a_payer_who_stops_during_the_read_gets_nothing(c, monkeypatch):
    from core import own_lessons
    _, agreement = paid_by(c)
    taught(c)
    login(c, "next", "parent")  # before the read: a request can't be made from inside the app's own
    real = own_lessons._name_used_lessons

    async def then_another_takes_over(*args):
        await real(*args)
        takes_over(c, agreement)
    monkeypatch.setattr(own_lessons, "_name_used_lessons", then_another_takes_over)
    gone(read(c, agreement))


def test_with_counting_off_there_is_nothing_to_read_and_with_questions_off_no_ask(c, monkeypatch):
    _, agreement = paid_by(c)
    lesson = taught(c)
    monkeypatch.delenv("COMMS_FEATURES")
    assert [sorted({"question", "can_ask"} & set(use)) for use in row_for(c, agreement)["uses"]] == [[]]
    assert ask(c, agreement, lesson).status_code == 404
    monkeypatch.setenv("COMMS_FEATURES", "lesson_questions")
    monkeypatch.setenv("TRAINING_FEATURES", "lessons")
    gone(read(c, agreement))


# ---------------- Ask Trainer ----------------

def inbox(c, name, role="parent"):
    """The messages this person reads: a family's own inbox, or the barn's list for its management."""
    return str(ok(c.call("GET", "/messages" if role == "barn_manager" else "/messages/inbox", role=name)))


@pytest.mark.parametrize("role", ["parent", "barn_manager"])
def test_the_payer_asks_reads_the_answer_and_neither_they_nor_the_rider_sees_the_others_question(c, role):
    profile = profiled(c)
    payer, agreement = paid_by(c, role=role)
    lesson = taught(c)
    assert state(c, agreement) == [(None, True)]
    question = ok(ask(c, agreement, lesson))["id"]
    [asked] = questions(c)
    pair = sorted([payer, c.trainer])
    assert (asked["id"], asked["from_user_id"], asked["to_user_id"], sorted(asked["participant_user_ids"])) == (
        question, payer, c.trainer, pair)
    assert asked["lesson_question"] == {"lesson_id": lesson, "allowance_id": "contract:" + agreement, "use_kind": "lesson",
                                        "relation": "payer"}
    # The rider isn't copied, and no profile ties the question to them.
    assert (asked.get("guardian_user_ids") or [], asked.get("student_profile_id"), asked.get("student_profile_ids") or []) == (
        [], None, [])
    assert question not in inbox(c, "rider") and profile not in str(asked)

    # The rider's own page shows no question, and they may ask their own; the payer's page never shows that one.
    def riders_page():
        return [(u.get("question"), u.get("can_ask")) for u in
                allowance(c, "contract_allowance", "contract:" + agreement)["uses"]]
    assert riders_page() == [(None, True)]
    own = ok(ask(c, agreement, lesson, role="rider", body="Mine", request_id="ask-rider-0001"))["id"]
    listed = ok(c.call("GET", "/trainer/lesson-questions"))["questions"]
    assert [(q["id"], q["relation"], q["asked_by"]) for q in listed] == [
        (question, "payer", "Synthetic sponsor"), (own, "rider", "Synthetic rider")]
    ok(answer(c, own, body="Only for the rider."))
    assert (state(c, agreement), riders_page()) == ([("open", None)], [("answered", True)])

    sent = answer(c, question, body="Yes, the full 45 minutes.")
    assert sent.status_code == 200, sent.text
    [theirs] = [row for row in answers(c) if row["lesson_question_answer"]["question_id"] == question]
    assert (theirs["to_user_id"], sorted(theirs["participant_user_ids"]), theirs.get("student_profile_id")) == (payer, pair, None)
    assert theirs["id"] in inbox(c, "sponsor", role) and theirs["id"] not in inbox(c, "rider")
    if role == "parent":  # management already reads every message of the barn, whoever pays
        assert own not in inbox(c, "sponsor")
    assert state(c, agreement) == [("answered", True)]


def _payer_teaches(c, agreement, lesson):
    """The payer is a trainer who covered the lesson: a question never goes to its own asker."""
    ok(c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": f"{c.key}-sponsor", "reason": "Cover"}))


def _teacher_left(c, agreement, lesson):
    """The substitute who taught it left. The agreement's own trainer is still here, so its uses still show."""
    second = login(c, "second", "trainer")
    ok(c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": second, "reason": "Cover"}))
    c.db.account_memberships.update_one({"id": second + "-membership"}, {"$set": {"membership_status": "ended"}})


@pytest.mark.parametrize("role, change", [("parent", None), ("trainer", _payer_teaches), ("parent", _teacher_left)],
                         ids=["pays", "teaches_it", "teacher_left"])
def test_the_payer_is_offered_the_question_exactly_when_the_send_is_allowed(c, role, change):
    _, agreement = paid_by(c, role=role)
    lesson = taught(c)
    if change:
        change(c, agreement, lesson)
    before = stored(c)
    assert state(c, agreement) == [(None, None if change else True)]
    response = ask(c, agreement, lesson)
    if change:
        refused(response)
        assert stored(c) == before
    else:
        assert response.status_code == 200, response.text


@pytest.mark.parametrize("status", ["minor_13_to_17", "under_13", "unknown"])
def test_paying_gives_no_ground_to_ask_about_a_minor_or_a_rider_of_unknown_age(c, status):
    """This guardian pays, and My Lessons shows them the rider, but their link carries no authority over messages."""
    guardian = login(c, "sponsor", "parent")
    profile, young = minor(c, guardian)
    _, agreement = paid_by(c, beneficiary={"kind": "rider", "id": young})
    lesson = taught(c, rider_id=young)
    aged(c, status, profile=profile, rider=young)
    c.db.guardian_links.update_one({"student_profile_id": profile}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"]}})
    before = stored(c)
    assert state(c, agreement) == [(None, None)]
    refused(ask(c, agreement, lesson))
    assert (questions(c), stored(c)) == ([], before)


@pytest.mark.parametrize("status, age", [("minor_13_to_17", 15), ("under_13", 11), ("unknown", None)],
                         ids=["minor_13_to_17", "under_13", "unknown"])
def test_a_payers_open_question_closes_once_one_record_of_the_rider_is_not_adult(c, status, age):
    """The rider's own record is corrected and their profile still says adult, so the agreement stands. Paying is the only
    ground here (this payer is nobody's guardian), so nothing else about them stops the answer."""
    profiled(c)
    _, agreement = paid_by(c)
    lesson = taught(c)
    question = ok(ask(c, agreement, lesson))["id"]
    assert [row[0] for row in open_for(c)] == [question]
    c.db.riders.update_one({"id": c.rider}, {"$set": {"minor_status": status, "age": age}})
    before = stored(c)
    assert open_for(c) == []
    refused(answer(c, question), ANSWER_REFUSED)
    assert (answers(c), stored(c)) == ([], before)
    gone(read(c, agreement))   # their page names none of the rider's lessons either


@pytest.mark.parametrize("asks, other", [("sponsor", "rider"), ("rider", "sponsor")], ids=["payer_asks", "rider_asks"])
def test_an_answered_question_shows_on_its_askers_page_alone(c, asks, other):
    _, agreement = paid_by(c)
    lesson = taught(c)

    def page(name):
        rows = row_for(c, agreement) if name == "sponsor" else allowance(c, "contract_allowance", "contract:" + agreement)
        return [(use.get("question"), use.get("can_ask")) for use in rows["uses"]]
    question = ok(ask(c, agreement, lesson, role=asks))["id"]
    assert (page(asks), page(other)) == ([("open", None)], [(None, True)])
    ok(answer(c, question))
    assert (page(asks), page(other)) == ([("answered", True)], [(None, True)])


def test_a_minors_payer_whose_link_covers_messages_asks_as_their_guardian(c):
    guardian = login(c, "sponsor", "parent")
    profile, young = minor(c, guardian)
    _, agreement = paid_by(c, beneficiary={"kind": "rider", "id": young})
    lesson = taught(c, rider_id=young)
    assert state(c, agreement) == [(None, True)]
    ok(ask(c, agreement, lesson))
    [asked] = questions(c)
    assert (asked["lesson_question"]["relation"], asked["student_profile_id"]) == ("guardian", profile)


@pytest.mark.parametrize("change", [takes_over, ends], ids=["another_pays", "agreement_ended"])
def test_a_payer_who_stops_after_opening_the_page_can_no_longer_ask(c, change):
    _, agreement = paid_by(c)
    lesson = taught(c)
    assert state(c, agreement) == [(None, True)]
    change(c, agreement)
    before = stored(c)
    refused(ask(c, agreement, lesson))
    assert (questions(c), stored(c)) == ([], before)


def test_a_payer_who_stops_while_their_question_is_being_sent_is_refused(c, monkeypatch):
    """The send reads the use first and who may ask after it, so paying is asked again once the use was found."""
    from core import lesson_questions
    _, agreement = paid_by(c)
    lesson = taught(c)
    login(c, "next", "parent")  # before the send: a request can't be made from inside the app's own
    real = lesson_questions._shown_use

    async def then_another_takes_over(*args):
        found = await real(*args)
        takes_over(c, agreement)
        return found
    monkeypatch.setattr(lesson_questions, "_shown_use", then_another_takes_over)
    response = ask(c, agreement, lesson)
    assert (response.status_code, response.json().get("detail"), questions(c)) == (403, REFUSED, [])


@pytest.mark.parametrize("change", [takes_over, ends], ids=["another_pays", "agreement_ended"])
def test_when_the_payer_stops_their_open_question_leaves_the_list_and_takes_no_answer(c, change):
    _, agreement = paid_by(c)
    lesson = taught(c)
    question = ok(ask(c, agreement, lesson))["id"]
    own = ok(ask(c, agreement, lesson, role="rider", body="Mine", request_id="ask-rider-0001"))["id"]
    assert [row[0] for row in open_for(c)] == [question, own]
    change(c, agreement)
    before = stored(c)
    assert [row[0] for row in open_for(c)] == [own]  # the rider's own question doesn't depend on who pays
    refused(answer(c, question), ANSWER_REFUSED)
    assert (answers(c), stored(c)) == ([], before)
    ok(answer(c, own))


def test_an_agreement_id_gives_no_ground_about_a_rider_it_does_not_cover(c):
    """The page sends the allowance's id, so the rule reads the agreement itself: who pays for it now, and for whom."""
    from core import lesson_questions
    payer, agreement = paid_by(c)
    lesson = taught(c)
    other = c.key + "-other-rider"
    c.db.riders.insert_one({"id": other, "barn_id": c.barn, "full_name": "Synthetic other rider", "minor_status": "adult",
                            "age": 30, "trainer_id": c.trainer, "status": "active"})
    theirs = taught(c, "2026-03-03T10:00:00-06:00", rider_id=other)
    login(c, "elsewhere", "parent")
    _, second = paid_by(c, "elsewhere", program_name="Synthetic second contract", beneficiary={"kind": "rider", "id": other})

    def grounds(pairs):
        async def work(db):
            person = await db.users.find_one({"id": payer}, {"_id": 0})
            found = []
            for rider, allowance_id in pairs:
                row = await db.riders.find_one({"id": rider}, {"_id": 0})
                found.append(await lesson_questions.asker(db, person, row, allowance_id))
            return found
        return on_motor(c, work)
    pays = {"relation": "payer", "student_profile_id": None}
    assert grounds([(c.rider, "contract:" + agreement), (other, "contract:" + agreement), (other, "contract:" + second),
                    (c.rider, "package:" + agreement), (c.rider, agreement), (c.rider, None)]) == [
        pays, None, None, None, None, None]
    before = stored(c)
    refused(ask(c, agreement, theirs))
    refused(ask(c, second, theirs, request_id="ask-payer-0002"))
    refused(ask(c, second, lesson, request_id="ask-payer-0003"))
    assert (questions(c), stored(c)) == ([], before)
    # Another barn's agreement is no ground here, whoever it names.
    c.db.trainer_billing_agreements.update_one({"id": agreement}, {"$set": {"barn_id": c.key + "-elsewhere"}})
    assert grounds([(c.rider, "contract:" + agreement)]) == [None]


def test_paying_for_one_agreement_offers_no_question_about_uses_counted_on_another(c):
    """Two agreements cover the rider and this person pays for one. Whichever a page lists first, only its uses offer it."""
    from core import lesson_questions
    payer, agreement = paid_by(c)
    lesson = taught(c)
    login(c, "elsewhere", "parent")
    _, second = paid_by(c, "elsewhere", program_name="Synthetic second contract")

    def offered(*agreements):
        rows = [{"id": "contract:" + found, "uses": [{"lesson": {"id": lesson}}]} for found in agreements]

        async def work(db):
            await lesson_questions.mark_uses(db, await db.users.find_one({"id": payer}, {"_id": 0}), rows)
        on_motor(c, work)
        return [row["id"] for row in rows if row["uses"][0].get("can_ask")]
    assert offered(agreement, second) == offered(second, agreement) == ["contract:" + agreement]
