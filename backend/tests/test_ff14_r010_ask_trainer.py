"""FF-14-R010 (b): Ask Trainer about one use of a lesson credit on My Lessons, and the trainer's answer.

The question goes only to the lesson's trainer while they teach it and are a trainer here, through the one send path,
so every minor and guardian rule applies. An adult rider writes directly and no guardian is copied (at 18 a guardian is
no longer party to the rider's messages with the trainer). A guardian asks about a minor's lesson naming the minor; a
minor, or anyone whose age is unknown, never asks. The answer is a second message to the asker, linked to the question.

Uses the allowance counting tests' app, logins and records (test_ff14_r002_allowance_counting) and the usage detail
tests' helpers (test_ff14_r010_usage_detail). Real MongoDB and the real routes."""
from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest

from test_ff14_r002_allowance_counting import ON, ctx, ok  # noqa: F401  (ctx is that file's fixture)
from test_ff14_r010_usage_detail import login

ASK = "/my-lessons/questions"
TRAINER = "/trainer/lesson-questions"
BODY = "Was this the 45-minute lesson?"
SUBJECT = "Question about the lesson on Mon 02 Mar, 10:00"
REFUSED = "This question can't be sent here. Your draft is kept."
ANSWER_REFUSED = "This answer can't be sent here. Your draft is kept."


@pytest.fixture
def on(ctx, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    monkeypatch.setenv("COMMS_FEATURES", "lesson_questions")
    return ctx


def used(c, rider=None, buyer=None, start="2026-03-02T10:00:00-06:00"):
    """A package of four credits and one completed lesson that spent one of them."""
    purchase = c.package(credits=4) if rider is None else bought(c, rider, buyer)
    lesson = c.lesson(start) if rider is None else c.lesson(start, rider_id=rider)
    ok(c.complete(lesson))
    return purchase, lesson


def bought(c, rider, buyer, credits=4):
    """The allowance tests' package record, for another rider and buyer."""
    purchase = c.key + "-purchase-" + uuid4().hex[:6]
    c.db.trainer_package_purchases.insert_one({
        "id": purchase, "barn_id": c.barn, "rider_id": rider, "trainer_user_id": c.trainer, "purchased_by_user_id": buyer,
        "package_name": "Synthetic settled-status fixture only", "status": "active", "settlement_status": "settled",
        "activated_at": "2026-01-01T00:00:00+00:00", "lesson_credits_total": credits, "lesson_credits_remaining": credits,
        "lesson_credit_events": [], "refunded_credits": 0, "financial_effect": None, "amount_cents": 20000})
    return purchase


def ask(c, lesson, purchase, body=BODY, role="rider", request_id=None):
    return c.call("POST", ASK, {"request_id": request_id or "ask-" + uuid4().hex[:12], "allowance_id": "package:" + purchase,
                                "lesson_id": lesson, "body": body}, role=role)


def asked(c, lesson, purchase, body=BODY, role="rider"):
    response = ask(c, lesson, purchase, body=body, role=role)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def answer(c, question, body="Yes, the full 45 minutes.", role="trainer", request_id=None):
    payload = {"request_id": request_id or "answer-" + uuid4().hex[:12], "body": body}
    return c.call("POST", f"{TRAINER}/{question}/answer", payload, role=role)


def uses(c, purchase, role="rider"):
    page = ok(c.call("GET", "/my-lessons", role=role))
    rows = [row for row in page["allowances"] if row["id"] == "package:" + purchase]
    assert len(rows) == 1, page["allowances"]
    return rows[0]["uses"]


def state(c, purchase, role="rider"):
    """Each use's question state and whether it may be asked about now, oldest lesson first."""
    return [(use.get("question"), use.get("can_ask")) for use in uses(c, purchase, role)]


def questions(c):
    return list(c.db.messages.find({"lesson_question": {"$exists": True}}, {"_id": 0}))


def answers(c):
    return list(c.db.messages.find({"lesson_question_answer": {"$exists": True}}, {"_id": 0}))


def open_for(c, role="trainer"):
    return [(q["id"], q["lesson_id"], q["body"], q["rider_name"]) for q in ok(c.call("GET", TRAINER, role=role))["questions"]]


def minor(c, guardian, status="minor_13_to_17", own=None):
    """A rider under 18 (or of unknown age) with a verified guardian who may book and message for them, and the
    lesson-ready consent a booking needs."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    profile, rider = c.key + "-young-profile", c.key + "-young"
    c.db.student_profiles.insert_one({"id": profile, "barn_id": c.barn, "minor_status": status, "status": "active",
                                      **({"linked_user_id": own} if own else {})})
    c.db.riders.insert_one({"id": rider, "barn_id": c.barn, "full_name": "Synthetic young rider", "student_profile_id": profile,
                            "minor_status": status, "trainer_id": c.trainer, "status": "active"})
    c.db.guardian_links.insert_one({"id": c.key + "-link", "barn_id": c.barn, "guardian_user_id": guardian,
                                    "student_profile_id": profile, "status": "active", "consent_status": "granted",
                                    "authority_scopes": ["LESSON_PARTICIPATION", "COMMUNICATION"]})
    c.db.guardian_workflow_consents.insert_one({
        "id": c.key + "-consent", "barn_id": c.barn, "student_profile_id": profile, "guardian_user_id": guardian,
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope(profile, WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})
    return profile, rider


def link(c, guardian, profile, **changes):
    """A second verified guardian of the same minor, with their own lesson-ready consent."""
    from core.minor_safety import WORKFLOW_LESSON_READY, student_workflow_scope
    c.db.guardian_links.insert_one({"id": f"{c.key}-link-{guardian}", "barn_id": c.barn, "guardian_user_id": guardian,
                                    "student_profile_id": profile, "status": "active", "consent_status": "granted",
                                    "authority_scopes": ["LESSON_PARTICIPATION", "COMMUNICATION"], **changes})
    c.db.guardian_workflow_consents.insert_one({
        "id": f"{c.key}-consent-{guardian}", "barn_id": c.barn, "student_profile_id": profile, "guardian_user_id": guardian,
        "workflow": WORKFLOW_LESSON_READY, "scope_reference": student_workflow_scope(profile, WORKFLOW_LESSON_READY),
        "policy_version": "lesson-ready-v1", "status": "granted", "version": 1})


def aged(c, status, *, profile, rider, login=None):
    """The rider's age as the records now say it. A lesson for a rider of unknown age can't be completed (its guardian
    setup is refused), so a test of an unknown age sets it after the credit was used, as a corrected record would."""
    c.db.student_profiles.update_one({"id": profile}, {"$set": {"minor_status": status}})
    c.db.riders.update_one({"id": rider}, {"$set": {"minor_status": status}})
    if login:
        c.db.users.update_one({"id": login}, {"$set": {"minor_status": status}})


def read_asker(c, uid, riders):
    """lesson_questions.asker for this person, for each rider, on the app's database."""
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import lesson_questions
    person = c.db.users.find_one({"id": uid}, {"_id": 0})

    async def read():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return [await lesson_questions.asker(client[c.db.name], person, rider) for rider in riders]
        finally:
            client.close()
    return asyncio.run(read())


def test_off_every_route_answers_404_and_my_lessons_adds_nothing(ctx, monkeypatch):
    c = ctx
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    purchase, lesson = used(c)
    assert ask(c, lesson, purchase).status_code == 404
    assert c.call("GET", TRAINER).status_code == 404
    assert answer(c, "any-question").status_code == 404
    assert [sorted({"question", "can_ask"} & set(use)) for use in uses(c, purchase)] == [[]]
    assert questions(c) == []


def test_an_adult_rider_asks_the_lessons_trainer_and_nobody_else_is_copied(on):
    c = on
    purchase, lesson = used(c)
    assert state(c, purchase) == [(None, True)]
    response = ask(c, lesson, purchase, request_id="ask-first-0001")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store, private"
    found = questions(c)
    assert len(found) == 1, found
    stored = found[0]
    assert (stored["id"], stored["from_user_id"], stored["to_user_id"], stored["subject"], stored["body"]) == (
        response.json()["id"], c.payer, c.trainer, SUBJECT, BODY)
    assert (sorted(stored["participant_user_ids"]), stored.get("guardian_user_ids") or []) == (sorted([c.payer, c.trainer]), [])
    assert stored["lesson_question"] == {"lesson_id": lesson, "allowance_id": "package:" + purchase, "use_kind": "lesson",
                                         "relation": "rider"}
    assert state(c, purchase) == [("open", None)]  # one open question at a time
    assert open_for(c) == [(stored["id"], lesson, BODY, "Synthetic adult")]
    # The same request sent again is the same question, stored once; the same id with other words is refused.
    again = ask(c, lesson, purchase, request_id="ask-first-0001")
    assert (again.status_code, again.json().get("id"), len(questions(c))) == (200, stored["id"], 1)
    assert ask(c, lesson, purchase, body="Other words", request_id="ask-first-0001").status_code == 409
    assert len(questions(c)) == 1


def test_the_trainers_answer_reaches_the_asker_and_only_it_marks_the_question_answered(on):
    c = on
    purchase, lesson = used(c)
    question = asked(c, lesson, purchase)
    # A message from the trainer that isn't the answer leaves the question open, even one carrying the answer's key.
    other = c.call("POST", "/messages", {"subject": "Arena", "body": "The arena is closed on Friday.", "to_user_id": c.payer,
                                         "lesson_question_answer": {"question_id": question, "lesson_id": lesson}})
    assert other.status_code == 200, other.text
    assert (answers(c), state(c, purchase)) == ([], [("open", None)])

    response = answer(c, question)
    assert response.status_code == 200, response.text
    found = answers(c)
    assert len(found) == 1, found
    reply = found[0]
    assert (reply["from_user_id"], reply["to_user_id"], reply["subject"], reply["body"]) == (
        c.trainer, c.payer, "Answer: " + SUBJECT, "Yes, the full 45 minutes.")
    assert reply["lesson_question_answer"] == {"question_id": question, "lesson_id": lesson}
    assert sorted(reply["participant_user_ids"]) == sorted([c.payer, c.trainer])
    assert state(c, purchase) == [("answered", True)]  # and the family may ask again
    assert open_for(c) == []
    # A question takes one answer, so an answer sent again after a lost reply is never a second one.
    again = answer(c, question, body="One more thing.")
    assert (again.status_code, again.json().get("detail")) == (403, ANSWER_REFUSED)
    assert (len(answers(c)), state(c, purchase)) == (1, [("answered", True)])


def test_only_the_trainer_asked_answers_and_only_while_they_teach_the_lesson(on):
    c = on
    purchase, lesson = used(c)
    question = asked(c, lesson, purchase)
    second = login(c, "second", "trainer")
    assert answer(c, question, role="second").status_code == 404  # not addressed to them
    family = answer(c, question, role="rider")
    assert (family.status_code, family.json().get("detail")) == (403, ANSWER_REFUSED)
    assert c.call("GET", TRAINER, role="rider").status_code == 404

    covered = c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": second, "reason": "Synthetic cover"})
    assert covered.status_code == 200, covered.text
    late = answer(c, question)
    assert (late.status_code, late.json().get("detail")) == (403, ANSWER_REFUSED)
    assert answers(c) == []
    assert (open_for(c), open_for(c, "second")) == ([], [])
    # The family reads it as not answered and may ask the trainer who teaches the lesson now.
    assert state(c, purchase) == [("not_answered", True)]
    again = asked(c, lesson, purchase, body="Who taught it?")
    assert c.db.messages.find_one({"id": again})["to_user_id"] == second
    assert open_for(c, "second") == [(again, lesson, "Who taught it?", "Synthetic adult")]
    assert state(c, purchase) == [("open", None)]
    # The substitute leaves while the package's own trainer stays: the use is still listed, but nobody can be asked.
    c.db.account_memberships.update_one({"id": second + "-membership"}, {"$set": {"membership_status": "ended"}})
    assert state(c, purchase) == [("not_answered", None)]
    left = ask(c, lesson, purchase, body="Is anyone covering?")
    assert (left.status_code, left.json().get("detail")) == (403, REFUSED)
    gone = answer(c, again, role="second")
    assert (gone.status_code, gone.json().get("detail")) == (403, ANSWER_REFUSED)
    assert answers(c) == []


def test_a_trainer_whose_membership_ended_can_neither_answer_nor_be_asked(on):
    """About a second use, which nobody has asked about: on the first, the waiting question alone would refuse another."""
    c = on
    purchase, lesson = used(c)
    another = c.lesson("2026-03-03T10:00:00-06:00")
    ok(c.complete(another))
    question = asked(c, lesson, purchase)
    assert state(c, purchase) == [("open", None), (None, True)]
    c.db.account_memberships.update_one({"id": c.trainer + "-membership"}, {"$set": {"membership_status": "ended"}})
    assert state(c, purchase) == [("not_answered", None), (None, None)]
    late = answer(c, question)
    assert (late.status_code, late.json().get("detail")) == (403, ANSWER_REFUSED)
    assert answers(c) == []
    refused = ask(c, another, purchase, body="Anyone there?")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert len(questions(c)) == 1


def test_a_substitute_suspended_here_is_not_asked_though_their_membership_is_active(on):
    """My Lessons reads a trainer at their own barn from their user record, so a suspended trainer is not current
    there, whatever their membership row still says. The package's own trainer stays current, so the use is still
    listed; the substitute who teaches the lesson is neither offered nor asked."""
    c = on
    purchase, lesson = used(c)
    second = login(c, "second", "trainer")
    covered = c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": second, "reason": "Synthetic cover"})
    assert covered.status_code == 200, covered.text
    assert state(c, purchase) == [(None, True)]
    c.db.users.update_one({"id": second}, {"$set": {"role_status": "suspended"}})
    assert state(c, purchase) == [(None, None)]
    refused = ask(c, lesson, purchase)
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert questions(c) == []


def test_a_question_about_a_use_not_on_their_page_is_refused_and_stores_nothing(on):
    c = on
    purchase, lesson = used(c)
    other = c.lesson("2026-03-03T10:00:00-06:00")  # booked, never completed: no credit was used
    login(c, "stranger", "rider")
    for response in (ask(c, other, purchase), ask(c, lesson, purchase + "-elsewhere"), ask(c, lesson, purchase, role="stranger")):
        assert (response.status_code, response.json().get("detail")) == (403, REFUSED)
    assert ask(c, lesson, purchase, body="   ").status_code == 422
    assert questions(c) == []


def test_a_guardian_asks_about_a_minors_lesson_naming_the_minor_and_reads_the_answer(on):
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    assert state(c, purchase, "guardian") == [(None, True)]
    other = login(c, "other", "parent")
    link(c, other, profile)
    question = asked(c, lesson, purchase, role="guardian")
    assert state(c, purchase, "other") == [(None, True)]  # a question is the asker's own: the other guardian may still ask
    stored = c.db.messages.find_one({"id": question}, {"_id": 0})
    assert (stored["from_user_id"], stored["to_user_id"], stored["student_profile_id"]) == (guardian, c.trainer, profile)
    assert stored["lesson_question"]["relation"] == "guardian"
    assert guardian in stored["participant_user_ids"] and c.trainer in stored["participant_user_ids"]
    assert open_for(c) == [(question, lesson, BODY, "Synthetic young rider")]

    assert answer(c, question).status_code == 200
    found = answers(c)
    assert len(found) == 1, found
    assert (found[0]["to_user_id"], found[0]["student_profile_id"]) == (guardian, profile)
    assert state(c, purchase, "guardian") == [("answered", True)]


@pytest.mark.parametrize("gap", ["no_communication_authority", "age_unknown"])
def test_a_guardian_the_send_would_refuse_is_not_offered_the_question_and_cannot_send_it(on, gap):
    """My Lessons shows a minor's uses to a guardian with lesson participation; the send's guardian gate also needs the
    link's communication authority, and refuses a minor of unknown age. Ask Trainer is offered only where it would pass."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    if gap == "no_communication_authority":
        c.db.guardian_links.update_one({"id": c.key + "-link"}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"]}})
    else:
        aged(c, "unknown", profile=profile, rider=young)
    assert state(c, purchase, "guardian") == [(None, None)]
    refused = ask(c, lesson, purchase, role="guardian")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert questions(c) == []
    rider = c.db.riders.find_one({"id": young}, {"_id": 0})
    assert read_asker(c, guardian, [rider]) == [None]


@pytest.mark.parametrize("status", ["minor_13_to_17", "unknown"])
def test_a_minor_or_a_rider_of_unknown_age_never_asks_for_themselves(on, status):
    c = on
    guardian = login(c, "guardian", "parent")
    young_login = login(c, "young", "rider")
    profile, young = minor(c, guardian, own=young_login)
    c.db.users.update_one({"id": young_login}, {"$set": {"minor_status": "minor_13_to_17", "student_profile_id": profile}})
    purchase, lesson = used(c, rider=young, buyer=guardian)
    aged(c, status, profile=profile, rider=young, login=young_login)
    refused = ask(c, lesson, purchase, role="young")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert questions(c) == []
    # The rule itself, not only a later gate: the rider's own login under 18 or of unknown age is never the asker.
    rider = c.db.riders.find_one({"id": young}, {"_id": 0})
    assert read_asker(c, young_login, [rider]) == [None]


def test_an_adult_riders_question_reaches_no_guardian_still_linked_from_before_18(on):
    c = on
    rider_login = login(c, "grown", "rider")
    parent = login(c, "parent", "parent")
    profile, grown = minor(c, parent, status="adult", own=rider_login)  # turning 18 ends no guardian link
    c.db.users.update_one({"id": rider_login}, {"$set": {"student_profile_id": profile}})
    c.db.riders.update_one({"id": grown}, {"$set": {"age": 19}})
    purchase, lesson = used(c, rider=grown, buyer=rider_login)
    question = asked(c, lesson, purchase, role="grown")
    stored = c.db.messages.find_one({"id": question}, {"_id": 0})
    assert parent not in [*stored["participant_user_ids"], *(stored.get("guardian_user_ids") or [])]
    assert stored["lesson_question"]["relation"] == "rider"
    assert question in str(ok(c.call("GET", "/messages/inbox", role="grown")))
    assert question not in str(ok(c.call("GET", "/messages/inbox", role="parent")))
    assert answer(c, question).status_code == 200
    assert question not in str(ok(c.call("GET", "/messages/inbox", role="parent")))


def test_a_buyer_who_is_neither_the_rider_nor_a_guardian_is_refused_and_nothing_is_stored(on):
    """The buyer of an adult rider's package who isn't the rider or their guardian: My Lessons doesn't show them that
    rider's single uses, so the send refuses them with the one sentence and stores nothing. Paying makes nobody the
    asker, read here directly so the rule holds on its own."""
    c = on
    buyer = login(c, "buyer", "parent")
    purchase, lesson = used(c, rider=c.rider, buyer=buyer)
    before = stored(c)
    refused = ask(c, lesson, purchase, role="buyer")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert (questions(c), stored(c)) == ([], before)
    adult = c.db.riders.find_one({"id": c.rider}, {"_id": 0})
    assert read_asker(c, buyer, [adult]) == [None]


def test_an_account_holder_of_an_adult_rider_is_offered_the_question_exactly_when_they_may_send_it(on):
    """A parent whose account holds an adult rider sees that rider on My Lessons (the adult account link). They ask as
    the rider's own account, so only while their own record is a known adult: the control and the send agree on both
    sides. Unknown age first, so a control offered without the asker rule shows there."""
    c = on
    holder = login(c, "holder", "parent")
    held = c.key + "-held"
    c.db.riders.insert_one({"id": held, "barn_id": c.barn, "full_name": "Synthetic held rider", "minor_status": "adult",
                            "age": 30, "account_user_id": holder, "trainer_id": c.trainer, "status": "active"})
    purchase, lesson = used(c, rider=held, buyer=holder)
    c.db.users.update_one({"id": holder}, {"$set": {"minor_status": "unknown"}})
    before = stored(c)
    assert state(c, purchase, "holder") == [(None, None)]
    refused = ask(c, lesson, purchase, role="holder")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert (questions(c), stored(c)) == ([], before)

    c.db.users.update_one({"id": holder}, {"$set": {"minor_status": "adult"}})
    assert state(c, purchase, "holder") == [(None, True)]
    question = c.db.messages.find_one({"id": asked(c, lesson, purchase, role="holder")}, {"_id": 0})
    assert (question["from_user_id"], question["to_user_id"], question["lesson_question"]["relation"]) == (
        holder, c.trainer, "rider")
    assert (sorted(question["participant_user_ids"]), question.get("guardian_user_ids") or []) == (
        sorted([holder, c.trainer]), [])


@pytest.mark.parametrize("where, change", [
    (None, {}), ("guardian_links", {"status": "revoked"}), ("guardian_links", {"suspended_at": "2026-03-01T00:00:00Z"}),
    ("guardian_links", {"authority_scopes": ["MEDIA_RELEASE"]}), ("guardian_links", {"authority_scopes": ["COMMUNICATION"]}),
    ("guardian_links", {"consent_status": "withdrawn"}),
], ids=["verified", "link_revoked", "link_suspended", "other_scope", "messages_only", "consent_withdrawn"])
def test_a_guardian_asks_only_by_a_current_consented_link_for_lessons_and_only_for_a_minor(on, where, change):
    """A question also needs the use on the asker's My Lessons, which reads the same link rules; the rule is read here
    directly so it holds on its own."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    if where:
        c.db[where].update_one({"student_profile_id": profile, "guardian_user_id": guardian}, {"$set": change})
    under = c.db.riders.find_one({"id": young}, {"_id": 0})
    expected = {"relation": "guardian", "student_profile_id": profile} if where is None else None
    assert read_asker(c, guardian, [under]) == [expected]
    # Once the rider is an adult the link no longer makes them the asker's to write about.
    c.db.student_profiles.update_one({"id": profile}, {"$set": {"minor_status": "adult"}})
    grown = {**under, "minor_status": "adult", "age": 19}
    assert read_asker(c, guardian, [grown]) == [None]


def on_motor(c, work):
    """``work(db)`` on the app's database through its own client, as the app's modules read it."""
    from motor.motor_asyncio import AsyncIOMotorClient

    async def run():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await work(client[c.db.name])
        finally:
            client.close()
    return asyncio.run(run())


# ---------------- Safeguards: a restricted trainer ----------------

def test_a_restriction_naming_the_trainer_stops_neither_the_guardians_question_nor_the_answer_and_the_minor_gets_nothing(on):
    """A contact restriction keeps the trainer from reaching the minor. Here the minor is never a party: the guardian asks
    and the trainer answers the guardian, as in their ordinary messages. The minor has a login, so anything sent to them
    would show."""
    from core import minor_contact_restrictions as restrictions
    c = on
    guardian, own = login(c, "guardian", "parent"), login(c, "own", "rider")
    profile, young = minor(c, guardian, own=own)
    c.db.users.update_one({"id": own}, {"$set": {"minor_status": "minor_13_to_17"}})
    purchase, lesson = used(c, rider=young, buyer=guardian)
    made = c.call("POST", "/minor-contact-restrictions",
                  {"student_profile_id": profile, "scope": "adult", "adult_user_id": c.trainer}, role="guardian")
    assert made.status_code == 201, made.text
    binding = on_motor(c, lambda db: restrictions.find_violations(
        db, actor_user={"id": c.trainer, "barn_id": c.barn}, resolved=[{"student_profile_id": profile, "user_id": own}]))
    assert [rule["id"] for rule in binding] == [made.json()["id"]]  # the trainer may not write to the minor
    noticed = c.db.notifications.count_documents({"user_id": own})

    assert state(c, purchase, "guardian") == [(None, True)]
    question = asked(c, lesson, purchase, role="guardian")
    assert open_for(c) == [(question, lesson, BODY, "Synthetic young rider")]
    replied = answer(c, question)
    assert replied.status_code == 200, replied.text
    assert state(c, purchase, "guardian") == [("answered", True)]

    pair = sorted([guardian, c.trainer])
    assert [(m["to_user_id"], sorted(m["participant_user_ids"])) for m in questions(c) + answers(c)] == [
        (c.trainer, pair), (guardian, pair)]
    assert c.db.messages.count_documents({"$or": [{"to_user_id": own}, {"participant_user_ids": own}]}) == 0
    assert c.db.notifications.count_documents({"user_id": own}) == noticed


# ---------------- Safeguards: a blocked pair ----------------
# Ask Trainer adds no block check of its own: the shared contact check Messages uses (preview_contact) and the send
# decide, so nothing can drift. The control stays as it was: one that vanished for a blocked pair would tell the
# blocked person so (a block never says why).

def block(c, by, of):
    """``by`` blocks ``of`` in the barn, through the block's own writer, and the block applies to them now."""
    from core import contact_blocks
    on_motor(c, lambda db: contact_blocks.record_block(db, barn_id=c.barn, blocker_user_id=by, blocked_user_id=of))
    assert on_motor(c, lambda db: contact_blocks.contact_allowed(db, barn_id=c.barn, sender_id=of, recipient_id=by)) is False


def stored(c):
    """Every message and every bell notice, so a refusal can be shown to have written neither."""
    return (c.db.messages.count_documents({}), c.db.notifications.count_documents({}))


@pytest.fixture
def blocks(ctx, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", ON + ",packages")
    monkeypatch.setenv("COMMS_FEATURES", "lesson_questions,contact_blocks")
    return ctx


def test_a_question_to_a_trainer_who_blocked_the_rider_is_refused_and_nothing_is_stored_or_noticed(blocks):
    """The shared contact check refuses it (it would reach the trainer, who blocked the rider), as the send would. The
    rider sees the one sentence, and neither of them gets a notice."""
    c = blocks
    purchase, lesson = used(c)
    block(c, c.trainer, c.payer)
    before = stored(c)
    assert state(c, purchase) == [(None, True)]
    refused = ask(c, lesson, purchase)
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert (questions(c), stored(c)) == ([], before)


def test_a_rider_who_blocked_the_trainer_may_ask_but_the_answer_is_refused_and_nothing_is_stored_or_noticed(blocks):
    """A block stops the blocked person's messages to the blocker, not the blocker's own: the rider's question goes, and
    the shared contact check refuses the trainer's answer with the one sentence, writing nothing."""
    c = blocks
    purchase, lesson = used(c)
    block(c, c.payer, c.trainer)
    question = asked(c, lesson, purchase)
    before = stored(c)
    assert [q[0] for q in open_for(c)] == [question]
    refused = answer(c, question)
    assert (refused.status_code, refused.json().get("detail")) == (403, ANSWER_REFUSED)
    assert (answers(c), stored(c)) == ([], before)


# ---------------- One open question, one answer, and what a request id stands for ----------------

def test_a_second_question_about_a_use_is_refused_while_one_is_open(on):
    """The page offers no Ask Trainer then; the send holds the same rule, so a second tab can't ask twice."""
    c = on
    purchase, lesson = used(c)
    first = asked(c, lesson, purchase)
    refused = ask(c, lesson, purchase, body="And how long was it?")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert [q["id"] for q in questions(c)] == [first]
    assert answer(c, first).status_code == 200
    asked(c, lesson, purchase, body="And how long was it?")  # answered, so the next one goes
    assert len(questions(c)) == 2


def test_a_refused_question_goes_as_a_new_request_once_it_may_be_sent(on):
    """The server never sends a refused request later: its id answers 409 for good. So the form takes a new one."""
    c = on
    purchase, lesson = used(c)
    membership = {"id": c.trainer + "-membership"}
    c.db.account_memberships.update_one(membership, {"$set": {"membership_status": "ended"}})
    refused = ask(c, lesson, purchase, request_id="ask-spent-0001")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    c.db.account_memberships.update_one(membership, {"$set": {"membership_status": "active"}})
    spent = ask(c, lesson, purchase, request_id="ask-spent-0001")
    assert (spent.status_code, spent.json()["detail"]["code"], questions(c)) == (409, "command_pending", [])
    # The form reads the first try's receipt then: refused, so nothing was stored and the words may go once more.
    assert c.call("GET", "/messages/send-receipts/ask-spent-0001", role="rider").json()["state"] == "rejected"
    assert ask(c, lesson, purchase, request_id="ask-fresh-0001").status_code == 200
    assert len(questions(c)) == 1


def test_a_request_id_used_for_one_question_never_answers_another(on):
    c = on
    purchase, lesson = used(c)
    first = asked(c, lesson, purchase)
    assert answer(c, first, body="Yes.", request_id="answer-once-0001").status_code == 200
    second = asked(c, lesson, purchase, body="Was it in the big arena?")
    reused = answer(c, second, body="Yes.", request_id="answer-once-0001")
    assert reused.status_code == 409, reused.text
    assert [a["lesson_question_answer"]["question_id"] for a in answers(c)] == [first]
    assert state(c, purchase) == [("open", None)]


# ---------------- The control agrees with the send ----------------

def test_another_childs_incomplete_link_takes_the_control_away_as_it_refuses_the_send(on):
    """The send's guardian gate reads every minor linked to anyone on the message, so the page asks that same gate."""
    c = on
    guardian = login(c, "guardian", "parent")
    _profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    assert state(c, purchase, "guardian") == [(None, True)]
    sibling = c.key + "-sibling-profile"
    c.db.student_profiles.insert_one({"id": sibling, "barn_id": c.barn, "minor_status": "under_13", "status": "active"})
    link(c, guardian, sibling, authority_scopes=["LESSON_PARTICIPATION"])  # this link carries nothing about messages
    before = stored(c)
    assert state(c, purchase, "guardian") == [(None, None)]
    refused = ask(c, lesson, purchase, role="guardian")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert (questions(c), stored(c)) == ([], before)


# ---------------- Who may still be answered ----------------

def _left_the_barn(c, guardian, profile):
    c.db.account_memberships.update_one({"id": guardian + "-membership"}, {"$set": {"membership_status": "ended"}})


def _link_ended(c, guardian, profile):
    c.db.guardian_links.update_one({"student_profile_id": profile, "guardian_user_id": guardian}, {"$set": {"status": "revoked"}})


def _turned_18(c, guardian, profile):
    aged(c, "adult", profile=profile, rider=c.key + "-young")


@pytest.mark.parametrize("change", [_left_the_barn, _link_ended, _turned_18], ids=["left_the_barn", "link_ended", "turned_18"])
def test_an_asker_who_could_no_longer_ask_is_no_longer_answered(on, change):
    """The answer names the minor, so it goes only to someone who would still be told about them. The question also
    leaves the trainer's list, where it would only be refused."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    question = asked(c, lesson, purchase, role="guardian")
    assert [q[0] for q in open_for(c)] == [question] and pointed(c) == [question]
    change(c, guardian, profile)
    before = stored(c)
    refused = answer(c, question)
    assert (refused.status_code, refused.json().get("detail")) == (403, ANSWER_REFUSED)
    assert (answers(c), stored(c), open_for(c), pointed(c)) == ([], before, [], [])


def test_a_question_the_trainer_can_no_longer_answer_is_not_called_open(on):
    """The guardian still reads the lesson, but their link no longer covers messages, so the trainer can't answer them."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    asked(c, lesson, purchase, role="guardian")
    assert (state(c, purchase, "guardian"), len(open_for(c))) == ([("open", None)], 1)
    c.db.guardian_links.update_one({"id": c.key + "-link"}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"]}})
    assert (state(c, purchase, "guardian"), open_for(c)) == ([(None, None)], [])


def test_a_question_from_before_the_rider_turned_18_holds_back_no_new_one(on):
    """At 18 the barn may link the parent's account to the adult rider, who then asks as that account. What they asked as
    a guardian named the minor and can't be answered now, so it isn't the open question that stops the next one."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    before = asked(c, lesson, purchase, role="guardian")
    _turned_18(c, guardian, profile)
    c.db.riders.update_one({"id": young}, {"$set": {"account_user_id": guardian}})
    assert (state(c, purchase, "guardian"), open_for(c)) == ([(None, True)], [])
    refused = answer(c, before)
    assert (refused.status_code, refused.json().get("detail")) == (403, ANSWER_REFUSED)
    response = ask(c, lesson, purchase, role="guardian")
    assert response.status_code == 200, response.text
    # The trainer's list and Messages read both questions together: only the new one can be answered.
    assert ([q[0] for q in open_for(c)], pointed(c)) == ([response.json()["id"]], [response.json()["id"]])


def test_a_use_stays_open_until_every_question_its_trainer_can_answer_is_answered(on):
    """The lesson goes back to the trainer asked first, after its substitute was asked and answered."""
    c = on
    purchase, lesson = used(c)
    first, second = asked(c, lesson, purchase), login(c, "second", "trainer")

    def taught_by(trainer):
        moved = c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": trainer, "reason": "Synthetic cover"})
        assert moved.status_code == 200, moved.text
    taught_by(second)
    assert answer(c, asked(c, lesson, purchase, body="Who taught it?"), role="second").status_code == 200
    assert state(c, purchase) == [("answered", True)]
    taught_by(c.trainer)
    assert (state(c, purchase), [q[0] for q in open_for(c)]) == ([("open", None)], [first])
    refused = ask(c, lesson, purchase, body="And how long was it?")
    assert (refused.status_code, refused.json().get("detail"), len(questions(c))) == (403, REFUSED, 2)
    assert answer(c, first).status_code == 200
    assert (state(c, purchase), open_for(c)) == ([("answered", True)], [])


def withheld(c, guardian, profile):
    """An open protected report about this guardian, naming the minor: they get no message about them (HLF-115)."""
    from core.safeguarding import REPORT_OPEN, REPORTS_COLLECTION
    c.db[REPORTS_COLLECTION].insert_one({"id": c.key + "-report", "barn_id": c.barn, "student_profile_id": profile,
                                         "about_user_id": guardian, "status": REPORT_OPEN, "guardian_notice_exception": True})


@pytest.mark.parametrize("guardians", ["alone", "beside_another"])
def test_a_withheld_guardians_answer_is_refused_exactly_as_every_other_refusal(on, guardians):
    """Other words or another status would tell the trainer that something is being kept from them. With another guardian
    on the question the answer isn't sent to them in the asker's place either."""
    c = on
    guardian = login(c, "guardian", "parent")
    profile, young = minor(c, guardian)
    if guardians == "beside_another":
        link(c, login(c, "other", "parent"), profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    question = asked(c, lesson, purchase, role="guardian")
    before = stored(c)
    membership = {"id": guardian + "-membership"}
    c.db.account_memberships.update_one(membership, {"$set": {"membership_status": "ended"}})
    ordinary = answer(c, question)
    c.db.account_memberships.update_one(membership, {"$set": {"membership_status": "active"}})
    withheld(c, guardian, profile)
    refused = answer(c, question)
    assert (refused.status_code, refused.json()) == (ordinary.status_code, ordinary.json())
    assert (refused.status_code, refused.json()) == (403, {"detail": ANSWER_REFUSED})
    assert (answers(c), stored(c)) == ([], before)
    kept = list(c.db.audit_log.find({"action": "minor_communication.no_eligible_recipient"}, {"_id": 0}))
    assert [row["outcome"] for row in kept] == ["denied"], "safeguarding leads still see the refused attempt"


# ---------------- Every guardian of a minor ----------------

def reads(c, message, name):
    """Whether this person finds the message in their list and can open it, and how often their bell told them of it."""
    from core.message_notices import event_id
    return (message in str(ok(c.call("GET", "/messages/inbox", role=name))),
            c.call("GET", f"/messages/conversations/{message}", role=name).status_code == 200,
            c.db.notifications.count_documents({"user_id": f"{c.key}-{name}", "event_id": event_id(message)}))


def on_it(c, message):
    row = c.db.messages.find_one({"id": message}, {"_id": 0})
    return {row["from_user_id"], row["to_user_id"], *row["participant_user_ids"], *(row.get("guardian_user_ids") or [])}


def test_each_guardian_of_a_minor_opens_the_question_and_the_answer_and_a_withheld_one_neither(on):
    """The inbox shows a message naming a minor to nobody unless every guardian who must have it is on it, so with only
    the asker on it neither parent could open the answer."""
    c = on
    guardian, other, away = (login(c, name, "parent") for name in ("guardian", "other", "away"))
    profile, young = minor(c, guardian)
    link(c, other, profile)
    link(c, away, profile)
    withheld(c, away, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    question = asked(c, lesson, purchase, role="guardian")
    replied = answer(c, question)
    assert replied.status_code == 200, replied.text
    both = (question, replied.json()["id"])
    assert [reads(c, message, "guardian") for message in both] == [(True, True, 0), (True, True, 1)]  # not told of their own
    assert [reads(c, message, "other") for message in both] == [(True, True, 1), (True, True, 1)]
    assert [reads(c, message, "away") for message in both] == [(False, False, 0), (False, False, 0)]
    assert [on_it(c, message) for message in both] == [{guardian, other, c.trainer}] * 2
    assert (state(c, purchase, "guardian"), state(c, purchase, "other")) == ([("answered", True)], [(None, True)])


def test_a_withheld_guardians_own_question_reaches_only_the_trainer(on):
    """They may still write to the trainer, as in Messages; the other guardian isn't sent what a withheld one wrote."""
    c = on
    guardian, other = login(c, "guardian", "parent"), login(c, "other", "parent")
    profile, young = minor(c, guardian)
    link(c, other, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    withheld(c, guardian, profile)
    question = asked(c, lesson, purchase, role="guardian")
    assert on_it(c, question) == {guardian, c.trainer}
    assert reads(c, question, "other") == (False, False, 0)
    assert [q[0] for q in open_for(c)] == [question]


def test_a_withheld_askers_question_shows_as_waiting_and_only_what_an_asker_can_see_closes_one(on):
    """A question that closed, or a page that changed at all, would tell them a report exists. It reads as it does while
    the trainer hasn't replied, before and after the refused answer. Another guardian's question closes when their own
    link stops covering messages, which they can see for themselves."""
    c = on
    guardian, other = login(c, "guardian", "parent"), login(c, "other", "parent")
    profile, young = minor(c, guardian)
    link(c, other, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    question = asked(c, lesson, purchase, role="guardian")
    asked(c, lesson, purchase, role="other")
    waiting = ok(c.call("GET", "/my-lessons", role="guardian"))
    assert state(c, purchase, "guardian") == [("open", None)]
    withheld(c, guardian, profile)
    assert ok(c.call("GET", "/my-lessons", role="guardian")) == waiting
    assert answer(c, question).status_code == 403
    assert ok(c.call("GET", "/my-lessons", role="guardian")) == waiting
    c.db.guardian_links.update_one({"id": f"{c.key}-link-{other}"}, {"$set": {"authority_scopes": ["LESSON_PARTICIPATION"]}})
    assert (state(c, purchase, "guardian"), state(c, purchase, "other")) == ([("open", None)], [(None, None)])


def test_an_answer_carries_the_guardians_the_minor_has_when_it_is_sent(on):
    c = on
    guardian, left = login(c, "guardian", "parent"), login(c, "left", "parent")
    profile, young = minor(c, guardian)
    link(c, left, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    question = asked(c, lesson, purchase, role="guardian")
    _link_ended(c, left, profile)
    link(c, login(c, "joined", "parent"), profile)
    replied = answer(c, question)
    assert replied.status_code == 200, replied.text
    assert [reads(c, replied.json()["id"], name) for name in ("guardian", "joined", "left")] == [
        (True, True, 1), (True, True, 1), (False, False, 0)]


def test_another_guardians_other_child_takes_the_control_away_as_it_refuses_the_send(on):
    """The send reads every minor linked to anyone on the message, the other guardian included."""
    c = on
    guardian, other = login(c, "guardian", "parent"), login(c, "other", "parent")
    profile, young = minor(c, guardian)
    link(c, other, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    assert state(c, purchase, "guardian") == [(None, True)]
    c.db.student_profiles.insert_one({"id": c.key + "-elsewhere", "barn_id": c.barn, "minor_status": "minor_13_to_17", "status": "active"})
    c.db.guardian_links.insert_one({"id": c.key + "-elsewhere-link", "barn_id": c.barn, "guardian_user_id": other, "status": "active",
                                    "student_profile_id": c.key + "-elsewhere", "consent_status": "granted",
                                    "authority_scopes": ["LESSON_PARTICIPATION"]})
    assert state(c, purchase, "guardian") == [(None, None)]
    refused = ask(c, lesson, purchase, role="guardian")
    assert (refused.status_code, refused.json().get("detail")) == (403, REFUSED)
    assert questions(c) == []


def test_another_guardians_complete_link_does_not_stand_in_for_the_askers_own(on):
    """The contact check reads the asker and the trainer alone, so the other guardian's link to the sibling doesn't
    cover the asker's incomplete one there. The control agrees."""
    c = on
    guardian, other = login(c, "guardian", "parent"), login(c, "other", "parent")
    profile, young = minor(c, guardian)
    link(c, other, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    sibling = c.key + "-sibling-profile"
    c.db.student_profiles.insert_one({"id": sibling, "barn_id": c.barn, "minor_status": "minor_13_to_17", "status": "active"})
    for parent, scopes in ((guardian, ["LESSON_PARTICIPATION"]), (other, ["LESSON_PARTICIPATION", "COMMUNICATION"])):
        c.db.guardian_links.insert_one({"id": f"{c.key}-sibling-link-{parent}", "barn_id": c.barn, "guardian_user_id": parent,
                                        "student_profile_id": sibling, "status": "active", "consent_status": "granted",
                                        "authority_scopes": scopes})
    assert state(c, purchase, "guardian") == [(None, None)]
    refused = ask(c, lesson, purchase, role="guardian")
    assert (refused.status_code, refused.json().get("detail"), questions(c)) == (403, REFUSED, [])


def test_a_guardian_whose_own_record_has_no_age_is_not_offered_the_question_the_send_refuses(on):
    """A parent who rides here too, with no age on their account or their own rider profile: the recipient rules read them
    as unknown age. An account made from an invitation holds no age while the date of birth switch is off."""
    c = on
    guardian = login(c, "guardian", "parent")
    c.db.users.update_one({"id": guardian}, {"$unset": {"minor_status": ""}})
    _profile, young = minor(c, guardian)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    assert state(c, purchase, "guardian") == [(None, True)]
    c.db.student_profiles.insert_one({"id": c.key + "-parent-rides", "barn_id": c.barn, "linked_user_id": guardian,
                                      "minor_status": "unknown", "status": "active"})
    assert state(c, purchase, "guardian") == [(None, None)]
    refused = ask(c, lesson, purchase, role="guardian")
    assert (refused.status_code, refused.json().get("detail"), questions(c)) == (403, REFUSED, [])


def test_a_trainer_another_guardian_blocked_is_refused_in_the_one_sentence(blocks):
    """The answer would reach that guardian too, so the block stops it, as it stops any message they must have."""
    c = blocks
    guardian, other = login(c, "guardian", "parent"), login(c, "other", "parent")
    profile, young = minor(c, guardian)
    link(c, other, profile)
    purchase, lesson = used(c, rider=young, buyer=guardian)
    block(c, other, c.trainer)
    question = asked(c, lesson, purchase, role="guardian")
    before = stored(c)
    refused = answer(c, question)
    assert (refused.status_code, refused.json()) == (403, {"detail": ANSWER_REFUSED})
    assert (answers(c), stored(c)) == ([], before)


# ---------------- The line in Messages ----------------

def pointed(c, role="trainer"):
    """The messages whose row says a lesson question is open to this reader."""
    return [row["id"] for row in ok(c.call("GET", "/messages", role=role)) if row.get("lesson_question_open")]


def link_keys(c, role="trainer"):
    """The stored links (which lesson, which allowance, how the asker is linked to the rider) any row shows."""
    return {key for row in ok(c.call("GET", "/messages", role=role)) for key in row} & {"lesson_question", "lesson_question_answer"}


def test_messages_points_to_lesson_questions_only_while_the_question_can_be_answered_there(on, monkeypatch):
    c = on
    purchase, lesson = used(c)
    question = asked(c, lesson, purchase)
    assert (pointed(c), [q[0] for q in open_for(c)], link_keys(c)) == ([question], [question], set())
    monkeypatch.setenv("COMMS_FEATURES", "")
    assert pointed(c) == []  # off: there is no list to point to
    monkeypatch.setenv("COMMS_FEATURES", "lesson_questions")
    assert answer(c, question).status_code == 200
    assert (pointed(c), open_for(c), link_keys(c)) == ([], [], set())

    second = login(c, "second", "trainer")
    later = asked(c, lesson, purchase, body="Who taught it?")
    assert pointed(c) == [later]
    covered = c.call("POST", f"/lessons/{lesson}/substitute", {"substitute_trainer_id": second, "reason": "Synthetic cover"})
    assert covered.status_code == 200, covered.text
    assert (pointed(c), pointed(c, "second"), open_for(c)) == ([], [], [])
