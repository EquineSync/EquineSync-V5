"""FF-14-R010 (b, c): Ask Trainer about one use of a lesson credit or allowance, and the trainer's answer.

Behind ``COMMS_FEATURES=lesson_questions``: off, every route here answers 404 and My Lessons adds nothing.

A question is about one use the reader sees now on My Lessons (core/own_lessons, FF-14-R010 a) or on the page of an
agreement they pay for (core/agreement_payer, FF-14-R010 c), read again at send time, and goes only to that lesson's
trainer: the substitute when there is one, else its trainer, read from the lesson and never from the client, while they
are a current trainer of the barn with a current facility membership as a trainer (the answer's sender check needs it).
Who may ask, read at send time:
- the rider's own login (their student profile is theirs) or the rider's adult account link, the two ways My Lessons
  shows a rider to themselves, when the login and every record of the rider are adult. They write directly and no
  guardian is copied (21 Dec 2026: at 18 a guardian is no longer party to messages between the rider and the trainer).
- a verified guardian of a minor rider of known age (the same links My Lessons reads), whose link carries the
  communication authority the send's guardian gate needs. The question names the minor's student profile, and it and
  its answer carry every other guardian a message naming that minor must have (``_other_guardians``): the participant
  inbox and the bell show such a message to nobody, the asker included, unless they are all on it.
- the person who pays for the agreement the use was counted on, while they pay and the rider is an adult on every
  record (agreement_payer.pays_for). They write directly, the rider isn't copied and the question names no profile, so
  neither sees the other's. Once they stop paying, their open question leaves the trainer's list and takes no answer.
A minor, or anyone whose age is unknown, never asks: the control isn't offered and the send is refused. Nobody
else asks, a package's buyer included: My Lessons doesn't show them an adult rider's single uses, and the send refuses
them. A lesson's own trainer isn't asked by themselves.

Both the question and the answer are ordinary roots written by compose_message through send_message_once, so every
minor, guardian, safeguarding, block and sender-policy gate runs unchanged. Ask Trainer adds no gate of its own:
before the send it asks the shared contact check Messages uses (message_recipients.preview_contact, which reads the
restriction, block and minor gates without writing), and the send repeats them. A refusal at either is this page's one
sentence; one at the send keeps what its gate wrote. A contact restriction keeps a trainer from the minor, who is
never a party here, so one naming the lesson's trainer stops neither the guardian's question nor its answer. My Lessons
offers the control by the asker rule, the lesson's trainer and the send's guardian gate (links and ages only), so it
never shows whether a block stands. Two additive keys link them:
``lesson_question`` on the question and ``lesson_question_answer`` on the answer (an older app shows both as ordinary
conversations). A trainer can't reply inside a family's conversation (participant_inbox allows participants only), so
they answer from the question on their Lessons page. A question takes one answer, from the addressed trainer, which
makes it Answered. A use reads as open while any question its reader asked about it waits for its trainer. A question
stays open while an incomplete link to another child would refuse its answer, which goes through once that link is put
right. Once the addressed trainer no longer teaches the lesson or is no longer a current trainer here, the question
reads as not answered, and Ask Trainer reaches the lesson's current trainer.
A refusal is one sentence that gives no reason.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from core import barn_clock, barn_scope, comms_features
from core.tenancy import barn_filter, resolve_barn_id

QUESTION, ANSWER = 'lesson_question', 'lesson_question_answer'
# Stored so both sides read it, as an owner's conversation is (core/owner_conversations).
VISIBILITY = 'owner_visible'
REFUSED = "This question can't be sent here. Your draft is kept."
ANSWER_REFUSED = "This answer can't be sent here. Your draft is kept."
PRIVATE = {'Cache-Control': 'no-store, private'}
OPEN, ANSWERED, NOT_ANSWERED = 'open', 'answered', 'not_answered'
PAYER = 'payer'
RELATIONS = frozenset({'rider', 'guardian', PAYER})


def enabled() -> bool:
    return comms_features.enabled(comms_features.LESSON_QUESTIONS)


def _off() -> None:
    if not enabled():
        raise HTTPException(404, 'Not found', headers=PRIVATE)


def _refuse(text: str = REFUSED, status: int = 403):
    raise HTTPException(status, text, headers=PRIVATE)


def _ids(values) -> List[str]:
    return sorted({str(value) for value in values if value})


def teacher(lesson: Dict[str, Any]) -> Optional[str]:
    """Who teaches the lesson now: the substitute when there is one, else its trainer."""
    found = lesson.get('substitute_trainer_id') or lesson.get('trainer_id') or lesson.get('trainer_user_id')
    return found if isinstance(found, str) and found else None


def subject_for(lesson: Dict[str, Any], zone) -> str:
    """The lesson's start on the barn's clock, as the lesson notices write it."""
    try:
        moment = datetime.fromisoformat(str(lesson.get('start_time')).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return 'Question about a lesson'
    moment = moment.astimezone(zone) if moment.tzinfo and zone else moment
    return 'Question about the lesson on ' + moment.strftime('%a %d %b, %H:%M')


async def _current_teacher(db, user, lesson) -> Optional[Dict[str, Any]]:
    """The lesson's trainer while they are a current trainer here and could answer, else None. My Lessons' check
    (own_lessons._trainer_current) reads a trainer at their own barn from their user record; the answer's sender check
    (message_recipients.require_actor) also needs a current facility membership as a trainer. Both are asked, so a
    question never goes to a trainer who can't answer it, nor to its own asker."""
    from core import own_lessons
    from core.message_recipients import current_facility_memberships
    trainer_id = teacher(lesson)
    if not trainer_id or trainer_id == user.get('id') or not await own_lessons._trainer_current(db, user, trainer_id):
        return None
    person = await db.users.find_one({'id': trainer_id}, {'_id': 0})
    if not person:
        return None
    current = await current_facility_memberships(db, person, resolve_barn_id(user))
    return person if any(membership.get('role') == 'trainer' for membership in current) else None


async def _guardian_of(db, user, profile: Dict[str, Any]) -> bool:
    """Whether ``user`` is a verified guardian of this minor by the links My Lessons reads for a guardian (the same link
    restrictions, consent and lesson participation scope as core/own_lessons.visible_riders), whose link also carries
    the communication authority the send's guardian gate needs (minor_communication's messaging workflow), for a minor
    of known age (that gate refuses an unknown one). A question also needs the use on the reader's My Lessons, so this
    only ever narrows who may ask."""
    from core import own_lessons
    from core.minor_safety import (AUTHORITY_SCOPE_COMMUNICATION, AUTHORITY_SCOPE_LESSON_PARTICIPATION,
                                   MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN, WORKFLOW_LESSON_READY, WORKFLOW_MESSAGING,
                                   _link_failure_reason, load_verified_guardian_linked_students, minor_status_for_student)
    barn_id = resolve_barn_id(user)
    now = datetime.now(timezone.utc)
    needs = ((WORKFLOW_LESSON_READY, AUTHORITY_SCOPE_LESSON_PARTICIPATION), (WORKFLOW_MESSAGING, AUTHORITY_SCOPE_COMMUNICATION))
    for pair in await load_verified_guardian_linked_students(db, barn_id=barn_id, guardian_user_id=user['id']):
        student, link = pair['student'], pair['guardian_link']
        if (student.get('id') == profile.get('id') and own_lessons._available(student)
                and minor_status_for_student(student) not in (MINOR_STATUS_ADULT, MINOR_STATUS_UNKNOWN)
                and link.get('consent_status') == 'granted'
                and not any(_link_failure_reason(link, student=student, barn_id=barn_id, workflow=workflow,
                                                 required_scope=scope, as_of=now) for workflow, scope in needs)):
            return True
    return False


async def asker(db, user, rider: Dict[str, Any], allowance_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """How ``user`` may ask about a lesson of ``rider`` counted on this allowance, or None:
    ``{'relation': 'rider' | 'guardian' | 'payer', 'student_profile_id': the profile the question names}``. The rider's
    own login and a minor's guardian come first; paying is a ground only for an agreement that covers this adult rider."""
    from core import rider_access
    from core.minor_safety import minor_status_for_student
    uid = user.get('id')
    fresh = await db.users.find_one({'id': uid}, {'_id': 0}) if uid else None
    if not fresh:
        return None
    profile = None
    if rider.get('student_profile_id'):
        profile = await db.student_profiles.find_one(barn_filter(user, {'id': rider['student_profile_id']}), {'_id': 0})
    adult_rider = await rider_access.adult_on_every_record(db, rider)
    own = rider.get('account_user_id') == uid or (profile is not None and (
        profile.get('linked_user_id') == uid or fresh.get('student_profile_id') == profile.get('id')))
    if own:
        # The rider's own login: never a minor's, and an unknown age isn't adult.
        if (minor_status_for_student(fresh) == 'adult' and adult_rider
                and (profile is None or minor_status_for_student(profile) == 'adult')):
            return {'relation': 'rider', 'student_profile_id': profile.get('id') if profile else None}
        return None
    if profile is not None and minor_status_for_student(profile) != 'adult' and await _guardian_of(db, user, profile):
        return {'relation': 'guardian', 'student_profile_id': profile['id']}
    from core import agreement_payer
    if await agreement_payer.pays_for(db, user, allowance_id, rider):
        return {'relation': PAYER, 'student_profile_id': None}
    return None


def _stands(question: Dict[str, Any], who: Optional[Dict[str, Any]]) -> bool:
    """Whether its asker could still ask on the ground they asked on. Otherwise the trainer can't answer it
    (``_asker_now``), so it isn't called open and doesn't hold back a new one."""
    return bool(who) and who['relation'] == question[QUESTION].get('relation')


async def _other_guardians(db, barn_id: str, who: Dict[str, Any], asker_id: Any) -> List[str]:
    """The guardians besides the asker whom a message naming this minor must carry: those participant_inbox.authorize_row
    requires before it shows one (every guardian qualified to message for them, less any withheld by a protected report).
    Read now, so an answer carries who they are when it is sent. None for an adult rider. None either when the asker is
    themselves withheld: with nobody else the sender chose, the send refuses an answer to them and keeps its safeguarding
    record, where another guardian on it would be sent the answer in their place."""
    if who['relation'] != 'guardian':
        return []
    from core.minor_safety import WORKFLOW_MESSAGING, guardian_minor_workflow_gate, load_guardian_minor_authority_rows
    from core.safeguarding import guardian_notice_exceptions
    minor_id = who['student_profile_id']
    student = await db.student_profiles.find_one({'id': minor_id, 'barn_id': barn_id}, {'_id': 0})
    links, consents = await load_guardian_minor_authority_rows(db, barn_id=barn_id, student_profile_ids=[minor_id],
                                                               workflow=WORKFLOW_MESSAGING)
    gate = guardian_minor_workflow_gate(workflow=WORKFLOW_MESSAGING, students=[student] if student else [],
                                        guardian_links=links, workflow_consents=consents, barn_id=barn_id,
                                        consent_required=False, action='read')
    required = set(gate['qualifying_guardian_user_ids']) - await guardian_notice_exceptions(db, minor_id)
    return _ids(required - {asker_id}) if asker_id in required else []


async def _gate_allows(db, user, who: Dict[str, Any], trainer_id: str, others: List[str]) -> bool:
    """Whether the send would pass its age and guardian rules now. Both people must read as adults by the recipient rules
    (their own records in any barn), as the contact check needs. The guardian gate reads every minor linked to anyone on
    the message, so another child's incomplete link refuses the send too; the contact check asks it about these two
    alone and the send with the ``others`` it carries, so both are asked. Links and ages only: nothing here says whether
    a block, a contact restriction or a report stands."""
    from core import minor_communication as minors
    pair = _ids([user.get('id'), trainer_id])
    if await minors.resolve_minor_recipients(db, barn_id=resolve_barn_id(user), user_ids=pair):
        return False
    for copied in ([], others) if others else ([],):
        gate = await minors.message_guardian_minor_safeguarding_gate(db=db, actor_user=user, message={
            'to_user_id': trainer_id, 'participant_user_ids': _ids([*pair, *copied]),
            'guardian_user_ids': copied, 'student_profile_id': who['student_profile_id']})
        if gate['decision'] != 'allow':
            return False
    return True


def _use_in(row: Optional[Dict[str, Any]], lesson_id: str) -> Optional[Dict[str, Any]]:
    return next((use for use in (row or {}).get('uses') or []
                 if isinstance(use.get('lesson'), dict) and use['lesson'].get('id') == lesson_id), None)


async def _shown_use(db, user, allowance_id: str, lesson_id: str):
    """The use as My Lessons, or the page of an agreement they pay for, shows it to this reader now, with its row,
    lesson and rider; else refused."""
    from core import agreement_payer
    from core.own_lessons import workspace
    try:
        view = await workspace(db, user)
    except HTTPException:
        view = {'allowances': []}   # My Lessons isn't for them; they may still pay for the agreement
    row = next((r for r in view['allowances'] if r.get('id') == allowance_id), None)
    use = _use_in(row, lesson_id)
    if use is None and allowance_id.startswith(agreement_payer.ALLOWANCE):
        paid = await agreement_payer.shown(db, user, allowance_id[len(agreement_payer.ALLOWANCE):])
        row = paid[0] if paid else None
        use = _use_in(row, lesson_id)
    lesson = await db.lessons.find_one(barn_filter(user, {'id': lesson_id}), {'_id': 0}) if use else None
    rider = await db.riders.find_one(barn_filter(user, {'id': lesson.get('rider_id')}), {'_id': 0}) if lesson else None
    if not rider or lesson.get('deleted_at'):
        _refuse()
    return row, use, lesson, rider


async def _compose(db, user, doc, request, *, new_id, refusal):
    from core.provider_messaging import NO_ELIGIBLE_RECIPIENT, compose_message  # call time: harnesses stub core modules
    try:
        return await compose_message(db, user, doc, request, new_id=new_id)
    except HTTPException as error:
        code = error.detail.get('code') if isinstance(error.detail, dict) else None
        # A gate refused it: one sentence, no reason (the gate kept its own record). "No one you chose can receive this"
        # is one too: other words, or another status, would tell the trainer a guardian is withheld (HLF-115).
        if error.status_code in (403, 409) or code == NO_ELIGIBLE_RECIPIENT['code']:
            _refuse(refusal)
        raise


class QuestionIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: StrictStr = Field(min_length=6, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    allowance_id: StrictStr = Field(min_length=1, max_length=140)
    lesson_id: StrictStr = Field(min_length=1, max_length=100)
    body: StrictStr = Field(min_length=1, max_length=4000)


class AnswerIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: StrictStr = Field(min_length=6, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    body: StrictStr = Field(min_length=1, max_length=4000)


async def ask(db, user, payload: Dict[str, Any], request) -> Dict[str, Any]:
    _off()
    if not payload['body'].strip():
        raise HTTPException(422, 'Add your question before sending.', headers=PRIVATE)
    from core import message_recipients as contacts
    from core.communication_commands import send_message_once
    from core.helpers import new_id

    async def compose(db_, user_, doc, request_, *, new_id):
        row, use, lesson, rider = await _shown_use(db_, user_, doc['allowance_id'], doc['lesson_id'])
        who = await asker(db_, user_, rider, row['id'])
        trainer = await _current_teacher(db_, user_, lesson)
        if who is None or trainer is None:
            _refuse()
        others = await _other_guardians(db_, resolve_barn_id(user_), who, user_['id'])
        if not await _gate_allows(db_, user_, who, str(trainer['id']), others):
            _refuse()
        earlier, settled = await _own(db_, user_, [lesson['id']])
        if _waits(earlier.get((row['id'], lesson['id'])), settled, who, str(trainer['id'])):
            _refuse()  # one open question about a use at a time, as the page offers it
        contact = await contacts.preview_contact(db_, user_, trainer, 'trainer', None)
        if contact is None:
            _refuse()
        zone = await barn_clock.barn_zone(db_, resolve_barn_id(user_))
        message = {'send_command_key': doc.get('send_command_key'), 'to_user_id': str(trainer['id']), 'to_role': None,
                   'participant_user_ids': _ids([*contact['recipient_ids'], *others]),
                   'guardian_user_ids': _ids([*contact['guardian_user_ids'], *others]),
                   'student_profile_id': who['student_profile_id'],
                   'student_profile_ids': _ids([*contact['student_profile_ids'], who['student_profile_id']]),
                   'subject': subject_for(lesson, zone), 'body': doc['body'], 'visibility': VISIBILITY,
                   QUESTION: {'lesson_id': lesson['id'], 'allowance_id': row['id'], 'use_kind': use.get('kind'),
                              'relation': who['relation']}}
        return await _compose(db_, user_, message, request_, new_id=new_id, refusal=REFUSED)
    return await send_message_once(db, user, dict(payload), request, new_id=new_id, compose=compose)


async def _addressed(db, user, question_id: str):
    """A question addressed to this trainer, in this barn, and its lesson, which they still teach; else refused."""
    from core.message_recipients import require_actor
    try:
        await require_actor(db, user)
    except HTTPException:
        _refuse(ANSWER_REFUSED)
    question = await db.messages.find_one({'id': question_id, 'barn_id': resolve_barn_id(user),
                                           'to_user_id': user.get('id'), QUESTION + '.lesson_id': {'$type': 'string'}},
                                          {'_id': 0})
    if not question or barn_scope.role_of(user) != 'trainer':
        _refuse(ANSWER_REFUSED, 404)
    lesson = await db.lessons.find_one(barn_filter(user, {'id': question[QUESTION]['lesson_id']}), {'_id': 0})
    if not lesson or lesson.get('deleted_at') or teacher(lesson) != user.get('id'):
        _refuse(ANSWER_REFUSED)
    return question, lesson


async def _asker_now(db, barn_id: str, question: Dict[str, Any], lesson: Dict[str, Any]):
    """Who asked and how they may ask now (``asker``), while they are still a member here and would still be the asker for
    this lesson's rider on the ground they asked on; else (None, None). A guardian whose link ended, or whose rider
    turned 18, no longer gets messages about them, whoever pays; a payer's question stands only while they pay."""
    from core.billing_responsibility import member_in_context
    from core.message_recipients import current_facility_memberships
    person = await db.users.find_one({'id': question.get('from_user_id')}, {'_id': 0})
    rider = await db.riders.find_one({'id': lesson.get('rider_id'), 'barn_id': barn_id}, {'_id': 0})
    if not person or not rider or not await current_facility_memberships(db, person, barn_id):
        return None, None
    try:
        here = await member_in_context(db, {'barn_id': barn_id}, person['id'])   # their role in this barn
    except HTTPException:
        return None, None
    who = await asker(db, here, rider, question[QUESTION].get('allowance_id'))
    return (person, who) if _stands(question, who) else (None, None)


async def answer(db, user, question_id: str, payload: Dict[str, Any], request) -> Dict[str, Any]:
    _off()
    if not payload['body'].strip():
        raise HTTPException(422, 'Add your answer before sending.', headers=PRIVATE)
    from core import message_recipients as contacts
    from core.communication_commands import send_message_once
    from core.helpers import new_id
    from core.minor_sender_policy import may_message_minors

    async def compose(db_, user_, doc, request_, *, new_id):
        question, lesson = await _addressed(db_, user_, doc['question_id'])
        person, who = await _asker_now(db_, resolve_barn_id(user_), question, lesson)
        relation = question[QUESTION].get('relation')
        if not person or relation not in RELATIONS or await _answered(db_, resolve_barn_id(user_), [question]):
            _refuse(ANSWER_REFUSED)
        minors_allowed = await may_message_minors(db_, resolve_barn_id(user_), user_)
        contact = await contacts.preview_contact(db_, user_, person, relation, None, minors_allowed=minors_allowed)
        if contact is None:
            _refuse(ANSWER_REFUSED)
        named = question.get('student_profile_id')
        others = await _other_guardians(db_, resolve_barn_id(user_), who, person['id'])
        message = {'send_command_key': doc.get('send_command_key'), 'to_user_id': str(person['id']), 'to_role': None,
                   'participant_user_ids': _ids([*contact['recipient_ids'], *others]),
                   'guardian_user_ids': _ids([*contact['guardian_user_ids'], *others]),
                   'student_profile_id': named, 'student_profile_ids': _ids([*contact['student_profile_ids'], named]),
                   'subject': 'Answer: ' + str(question.get('subject') or 'Question about a lesson'),
                   'body': doc['body'], 'visibility': VISIBILITY,
                   ANSWER: {'question_id': question['id'], 'lesson_id': question[QUESTION]['lesson_id']}}
        return await _compose(db_, user_, message, request_, new_id=new_id, refusal=ANSWER_REFUSED)
    # The question is part of the command, so a request id already used for another question is refused.
    return await send_message_once(db, user, {**payload, 'question_id': question_id}, request, new_id=new_id, compose=compose)


async def _answered(db, barn_id: str, questions: List[Dict[str, Any]]) -> set:
    """The questions with an answer from the trainer each was addressed to."""
    if not questions:
        return set()
    to = {q['id']: q.get('to_user_id') for q in questions}
    found = await db.messages.find({'barn_id': barn_id, ANSWER + '.question_id': {'$in': sorted(to)}},
                                   {'_id': 0, 'from_user_id': 1, ANSWER: 1}).to_list(None)
    return {row[ANSWER]['question_id'] for row in found
            if to.get(row[ANSWER].get('question_id')) == row.get('from_user_id')}


async def _lessons(db, user, lesson_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    if not lesson_ids:
        return {}
    rows = await db.lessons.find(barn_filter(user, {'id': {'$in': lesson_ids}}), {'_id': 0}).to_list(None)
    return {row['id']: row for row in rows}


async def _own(db, user, lesson_ids: List[str]):
    """The reader's own questions about each use, by (allowance, lesson), oldest first, and the ids of those answered."""
    barn_id = resolve_barn_id(user)
    asked = await db.messages.find(
        {'barn_id': barn_id, 'from_user_id': user['id'], QUESTION + '.lesson_id': {'$in': lesson_ids}},
        {'_id': 0, 'id': 1, 'to_user_id': 1, 'created_at': 1, QUESTION: 1}).to_list(None)
    uses: Dict[Any, List[Dict[str, Any]]] = {}
    for q in sorted(asked, key=lambda q: str(q.get('created_at') or '')):
        uses.setdefault((q[QUESTION].get('allowance_id'), q[QUESTION].get('lesson_id')), []).append(q)
    return uses, await _answered(db, barn_id, asked)


def _waits(questions: Optional[List[Dict[str, Any]]], answered: set, who: Optional[Dict[str, Any]], trainer_id: str) -> bool:
    """Whether one of these waits for this trainer's answer. Every question counts, not only the latest: a lesson can go
    back to the trainer asked first after its substitute was asked too, and two sent at the same moment both count."""
    return any(q['id'] not in answered and q.get('to_user_id') == trainer_id and _stands(q, who) for q in questions or [])


async def mark_uses(db, user, allowances: List[Dict[str, Any]]) -> None:
    """My Lessons and an agreement's payer page: each use this reader asked about says it is open while any question of
    theirs waits for its trainer, else its latest question's state (``question``), and a use they may ask about now says
    so (``can_ask``). Only the reader's own questions are read."""
    if not enabled():
        return
    shown = [(row, use) for row in allowances for use in row.get('uses') or [] if isinstance(use.get('lesson'), dict)]
    lesson_ids = _ids(use['lesson'].get('id') for _row, use in shown)
    if not lesson_ids or not user.get('id'):
        return
    lessons = await _lessons(db, user, lesson_ids)
    asked, answered = await _own(db, user, lesson_ids)
    teachers: Dict[str, bool] = {}
    riders: Dict[str, Any] = {}
    passes: Dict[Any, bool] = {}
    for row, use in shown:
        lesson = lessons.get(use['lesson'].get('id'))
        if not lesson or lesson.get('deleted_at'):
            continue
        trainer_id = teacher(lesson)
        if trainer_id not in teachers:
            teachers[trainer_id] = await _current_teacher(db, user, lesson) is not None
        here = teachers[trainer_id]
        key = (lesson.get('rider_id'), row['id'])   # paying is a ground for one agreement's uses only
        if key not in riders:
            rider = await db.riders.find_one(barn_filter(user, {'id': lesson.get('rider_id')}), {'_id': 0})
            riders[key] = rider and await asker(db, user, rider, row['id'])
        own = asked.get((row['id'], lesson['id'])) or []
        state = None
        if here and _waits(own, answered, riders[key], trainer_id):
            state = OPEN
        elif own and own[-1]['id'] in answered:
            state = ANSWERED
        elif own and _stands(own[-1], riders[key]):
            state = NOT_ANSWERED
        if state:
            use['question'] = state
        if here and riders[key] and state != OPEN:
            if (key, trainer_id) not in passes:
                others = await _other_guardians(db, resolve_barn_id(user), riders[key], user['id'])
                passes[key, trainer_id] = await _gate_allows(db, user, riders[key], trainer_id, others)
            if passes[key, trainer_id]:
                use['can_ask'] = True


async def _still_open(db, user, asked: List[Dict[str, Any]]) -> List[Any]:
    """(question, lesson) for each of these questions this trainer can still answer: not answered, about a lesson they
    still teach, from someone who would still be its asker."""
    barn_id = resolve_barn_id(user)
    answered = await _answered(db, barn_id, asked)
    lessons = await _lessons(db, user, _ids(q[QUESTION]['lesson_id'] for q in asked))
    askers: Dict[Any, bool] = {}  # by the ground asked on too: someone may ask as a guardian, then as the adult rider
    out = []
    for q in asked:
        lesson = lessons.get(q[QUESTION]['lesson_id'])
        if q['id'] in answered or not lesson or lesson.get('deleted_at') or teacher(lesson) != user['id']:
            continue
        key = (q.get('from_user_id'), lesson.get('rider_id'), q[QUESTION].get('allowance_id'), q[QUESTION].get('relation'))
        if key not in askers:
            askers[key] = (await _asker_now(db, barn_id, q, lesson))[0] is not None
        if askers[key]:
            out.append((q, lesson))
    return out


async def annotate(db, user, rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """GET /messages: a question this trainer can still answer says ``lesson_question_open``, so Messages points to the
    Lessons page only while the question is on it. No other message says anything (the stored keys are never returned:
    minor_communication.message_response_projection)."""
    asked = [row for row in rows if row.get('to_user_id') == user.get('id') and isinstance(row.get(QUESTION), dict)
             and isinstance(row[QUESTION].get('lesson_id'), str)] if enabled() and barn_scope.role_of(user) == 'trainer' else []
    open_ids = {q['id'] for q, _lesson in await _still_open(db, user, asked)} if asked else set()
    for row, out in zip(rows, projected):
        if row.get('id') in open_ids:
            out[QUESTION + '_open'] = True
    return projected


async def open_for_trainer(db, user) -> List[Dict[str, Any]]:
    """The trainer's Lessons page: questions addressed to them that they can still answer, oldest first."""
    _off()
    from core.message_recipients import require_actor
    try:
        await require_actor(db, user)
    except HTTPException:
        raise HTTPException(404, 'Not found', headers=PRIVATE)
    if barn_scope.role_of(user) != 'trainer':
        return []
    barn_id = resolve_barn_id(user)
    addressed = {'barn_id': barn_id, 'to_user_id': user['id'], QUESTION + '.lesson_id': {'$type': 'string'}}
    rows = await db.messages.find(addressed,
                                  {'_id': 0}).sort('created_at', -1).to_list(200)  # the newest 200
    return [{'id': q['id'], 'lesson_id': lesson['id'], 'subject': q.get('subject'), 'body': q.get('body'),
             'asked_at': q.get('created_at'), 'asked_by': q.get('from_name') or 'Family member',
             'rider_name': lesson.get('rider_name'), 'relation': q[QUESTION].get('relation')}
            for q, lesson in await _still_open(db, user, list(reversed(rows)))]


def register_routes(router, db, get_current_user):
    @router.post('/my-lessons/questions')
    async def ask_trainer(body: QuestionIn, request: Request, user=Depends(get_current_user)):
        return JSONResponse(await ask(db, user, body.model_dump(), request), headers=PRIVATE)

    @router.get('/trainer/lesson-questions')
    async def lesson_questions(user=Depends(get_current_user)):
        return JSONResponse({'questions': await open_for_trainer(db, user)}, headers=PRIVATE)

    @router.post('/trainer/lesson-questions/{question_id}/answer')
    async def answer_question(question_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        return JSONResponse(await answer(db, user, question_id, body.model_dump(), request), headers=PRIVATE)
