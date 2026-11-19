"""Reviewed scheduling handoff; confirmation never moves a lesson or sends mail.

The immutable, author-scoped proposal is an operational agreement record, not
an applied schedule. Current authority is checked on every read. Draft inputs
stay in the existing encrypted input-recovery store; no retention is invented.

Apply (FF-38-R007, AI package T4, founder A23), behind
``AI_FEATURES=assistant_lesson_schedule``: the lesson's own trainer applies a
held proposal with one confirmation. The whole context is rechecked
(core/lesson_conflicts via the domain context) and the move is refused while any
guardian, arena or participant blocker stands; there is no override on this
path. The move is the scheduling route's own write, recorded as AI-proposed and
trainer-applied. Nothing is sent and the arena booking is not moved.

Options: up to OPTIONS_MAX other times for the same proposal, taken only from the
trainer's own published openings (core/lesson_openings: a running date, no
blackout, nobody's standing commitment, the trainer free) and each passed through
the same recheck with no blocker. An option is a ready selection for /context and
/confirm, never a move. The suggested message text is for the trainer to edit and
send through the existing message compose; nothing here sends.
"""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError
from core.ai_workflows import current_actor
from core.permissions import require_permission
from core.tenancy import barn_filter, resolve_barn_id
from core import barn_grants

SCHEMA = 'schedule-change:v1'
COLLECTION = 'lesson_change_proposals'
PRIVATE = {'Cache-Control': 'private, no-store', 'Vary': 'Authorization, X-Active-Barn'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str).encode()).hexdigest()


def fail(message, status=409):
    raise HTTPException(status, {'code': 'schedule_change_unavailable', 'message': message}, headers=PRIVATE)


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_id: str = Field(min_length=1, max_length=100)
    lesson_id: str = Field(min_length=1, max_length=100)
    candidate_index: int = Field(strict=True, ge=0, le=99)
    proposed_date: str
    proposed_time: str
    duration_min: int = Field(strict=True, ge=1, le=480)
    arena_name: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator('proposed_date')
    @classmethod
    def valid_date(cls, value):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            raise ValueError('Use YYYY-MM-DD.') from None
        if parsed.isoformat() != value: raise ValueError('Use YYYY-MM-DD.')
        return value

    @field_validator('proposed_time')
    @classmethod
    def valid_time(cls, value):
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            raise ValueError('Use local HH:MM.') from None
        if parsed.strftime('%H:%M') != value: raise ValueError('Use local HH:MM.')
        return value

    @field_validator('arena_name', 'reason')
    @classmethod
    def not_blank(cls, value):
        if not value.strip(): raise ValueError('A reviewed value is required.')
        return value.strip()


class Apply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    context_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm_apply: bool = Field(strict=True)


OPTIONS_MAX = 3
OPTIONS_DAYS = 14
OPTIONS_CHECKED = 12  # occurrences fully rechecked per request
OPTIONS_READ = 40  # occurrences read at all per request, so one request stays bounded
STALE_APPLYING = timedelta(minutes=5)  # a claim older than this, with no move recorded, is released
PASSED = 'proposed_time_passed'
AGREEMENT = 'scheduling_agreement_required'  # applying is that agreement, by the trainer
APPLY_BASIS = 'ai_proposed_trainer_applied'


def apply_enabled():
    from core import ai_features
    return ai_features.enabled(ai_features.ASSISTANT_LESSON_SCHEDULE)


class Confirm(Selection):
    request_id: str = Field(min_length=8, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    expected_output_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    context_version: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm_review: bool = Field(strict=True)


async def authorize(db, user, lesson_id=None):
    actor = await current_actor(db, user)
    require_permission(actor, 'training:write')
    if lesson_id is None: return actor, None
    query = barn_filter(actor, {'id': lesson_id})
    if actor.get('role') == 'trainer':
        ids = [actor['id']] + await barn_grants.cover_grantor_ids(db, actor)
        query['$or'] = [{'trainer_id': {'$in': ids}}, {'trainer_user_id': {'$in': ids}}]
    lesson = await db.lessons.find_one(query, {'_id': 0})
    if not lesson: fail('This lesson is unavailable in your current scheduling scope.', 404)
    return actor, lesson


def arena_request(body):
    start = datetime.combine(date.fromisoformat(body.proposed_date), time.fromisoformat(body.proposed_time))
    end = start + timedelta(minutes=body.duration_min)
    if end.date() != start.date(): fail('Review a change within one local arena day.', 422)
    return {'date': body.proposed_date, 'start_time': body.proposed_time, 'end_time': end.strftime('%H:%M'),
            'arena_name': body.arena_name, 'booking_mode': 'exclusive'}


def candidate_projection(candidate):
    if not isinstance(candidate, dict): fail('The selected schedule candidate is unavailable.', 422)
    # Model values are evidence, never authority or executable parameters.
    return {k: deepcopy(candidate.get(k)) for k in ('date', 'start_time', 'duration', 'rider', 'horse', 'trainer', 'location', 'conflicts_or_capacity_notes')}


class Proposals:
    def __init__(self, db, domain_context, apply_move=None):
        self.db, self.domain_context, self.apply_move = db, domain_context, apply_move

    async def job(self, actor, job_id):
        from routes.ai_assistant import _output_version
        from core.ai_original_sources import _removed
        query = {'id': job_id, 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor), 'source_type': 'lesson_schedule'}
        job = await self.db.ai_draft_jobs.find_one(query, {'_id': 0})
        if not job or _removed(job) or job.get('review_status') == 'rejected' or job.get('status') not in {'draft_ready', 'draft_needs_manual_review'}:
            fail('This private schedule extraction is unavailable.', 404)
        source = await self.db.ai_draft_sources.find_one({'id': job.get('source_id'), 'user_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0})
        if not source or _removed(source) or source.get('status') not in {'uploaded', 'inline_ready'} or source.get('source_type') != 'lesson_schedule' or source.get('sha256') != job.get('source_sha256'):
            fail('The retained schedule source changed or is unavailable.', 404)
        return job, source, _output_version(job)

    async def sources(self, user):
        actor, _ = await authorize(self.db, user)
        rows = await self.db.ai_draft_jobs.find({'user_id': actor['id'], 'barn_id': resolve_barn_id(actor), 'source_type': 'lesson_schedule', 'deleted_at': None,
            'status': {'$in': ['draft_ready', 'draft_needs_manual_review']}}, {'_id': 0}).sort('created_at', -1).limit(30).to_list(30)
        result = []
        for row in rows:
            try: job, _, version = await self.job(actor, row['id'])
            except HTTPException as exc:
                if exc.status_code == 404: continue
                raise
            candidates = (job.get('draft_result') or {}).get('draft_schedule_candidates') or []
            result.append({'id': job['id'], 'output_version': version, 'created_at': job.get('created_at'),
                'candidates': [candidate_projection(c) for c in candidates[:100]]})
        await authorize(self.db, user)
        return {'jobs': result}

    async def context(self, user, body):
        actor, lesson = await authorize(self.db, user, body.lesson_id)
        if lesson.get('status') in {'cancelled', 'completed'} or lesson.get('cancelled') or lesson.get('completed'):
            fail('This lesson cannot be proposed for rescheduling.')
        job, source, output_version = await self.job(actor, body.job_id)
        candidates = (job.get('draft_result') or {}).get('draft_schedule_candidates') or []
        if body.candidate_index >= len(candidates): fail('Select an existing schedule candidate.', 422)
        candidate = candidate_projection(candidates[body.candidate_index])
        domain = await self.domain_context(actor, lesson, arena_request(body))
        selection = Selection.model_validate(body.model_dump(include=set(Selection.model_fields))).model_dump()
        bound = {'actor_id': actor['id'], 'role': actor['role'], 'barn_id': resolve_barn_id(actor), 'lesson': lesson,
            'source': source, 'output_version': output_version, 'domain': domain['version_material'], 'selection': selection}
        _, latest_lesson = await authorize(self.db, user, body.lesson_id)
        latest_job, latest_source, latest_version = await self.job(actor, body.job_id)
        if latest_lesson != lesson or latest_job != job or latest_source != source or latest_version != output_version:
            fail('The schedule or source changed. Reload the proposal before confirming.')
        return {'context_version': digest(bound), 'output_version': output_version, 'candidate': candidate,
            'lesson': {k: lesson.get(k) for k in ('id', 'start_time', 'duration_min', 'rider_id', 'horse_id')},
            'selection': selection, 'guardian': domain['guardian'], 'arena': domain['arena'], 'participants': domain.get('participants'),
            'blockers': ['scheduling_agreement_required'] + domain['blockers'],
            'communications': {'status': 'not_approved', 'guardian_review_required': True, 'recipient_review_required': True, 'content_review_required': True, 'send_allowed': False},
            'calendar_changed': False, 'effect': 'pending_scheduling_agreement_only'}

    def key(self, actor, request_id):
        return 'sc_' + digest([resolve_barn_id(actor), actor['id'], request_id])

    async def receipt(self, user, request_id):
        actor, _ = await authorize(self.db, user)
        row = await self.db[COLLECTION].find_one({'_id': self.key(actor, request_id), 'actor_id': actor['id'], 'barn_id': resolve_barn_id(actor)})
        if not row: fail('The original proposal receipt is not available. Retain the original request.', 404)
        await authorize(self.db, user, row['lesson_id'])
        return {k: deepcopy(v) for k, v in row.items() if k not in {'_id', 'body_hash'}}

    async def confirm(self, user, body):
        actor, _ = await authorize(self.db, user, body.lesson_id)
        query = {'_id': self.key(actor, body.request_id)}
        previous = await self.db[COLLECTION].find_one(query)
        body_hash = digest(body.model_dump())
        if previous:
            if previous.get('body_hash') != body_hash: fail('This request already belongs to different reviewed input.')
            return await self.receipt(user, body.request_id)
        if body.confirm_review is not True: fail('Review the exact proposed change before confirming.', 422)
        state, message = 'held_for_agreement', 'Reviewed proposal retained for scheduling agreement.'
        try:
            view = await self.context(user, body)
            if body.context_version != view['context_version'] or body.expected_output_version != view['output_version']:
                fail('The source, schedule or agreement state changed. Review its current version.')
            # A second current read narrows the review race. This held proposal
            # is not an atomic approval over external guardian/arena writers.
            again = await self.context(user, body)
            if again != view: fail('The scheduling context changed before confirmation.')
        except HTTPException as exc:
            if exc.status_code not in {404, 409, 422}: raise
            # Record only a definite pre-effect source rejection. Never infer
            # this disposition from a timeout, failed insert or unknown receipt.
            await authorize(self.db, user, body.lesson_id)
            state, message = 'rejected', 'The source or agreement context changed. Reload and review before making another proposal.'
            view = {'selection': Selection.model_validate(body.model_dump(include=set(Selection.model_fields))).model_dump(),
                'context_version': body.context_version, 'output_version': body.expected_output_version,
                'blockers': ['current_review_required'], 'effect': 'rejected_without_schedule_change'}
        row = {'_id': query['_id'], 'id': query['_id'], 'request_id': body.request_id, 'body_hash': body_hash,
            'actor_id': actor['id'], 'barn_id': resolve_barn_id(actor), 'lesson_id': body.lesson_id,
            'state': state, 'message': message, 'created_at': datetime.now(timezone.utc).isoformat(),
            'reviewed_context': view, 'calendar_changed': False, 'messages_sent': False}
        try: await self.db[COLLECTION].insert_one(row)
        except DuplicateKeyError:
            previous = await self.db[COLLECTION].find_one(query)
            if not previous or previous.get('body_hash') != body_hash: fail('The original request needs reconciliation.')
        return await self.receipt(user, body.request_id)

    async def recent(self, user):
        actor, _ = await authorize(self.db, user)
        rows = await self.db[COLLECTION].find({'actor_id': actor['id'], 'barn_id': resolve_barn_id(actor)}, {'_id': 0, 'body_hash': 0}).sort('created_at', -1).limit(30).to_list(30)
        result = []
        for row in rows:
            try:
                await authorize(self.db, user, row['lesson_id'])
                current = await self.context(user, Selection.model_validate(row['reviewed_context']['selection']))
                row['current_context'] = current
                row['source_current'] = current['context_version'] == row['reviewed_context']['context_version']
            except HTTPException as exc:
                if exc.status_code in {401, 403}: raise
                # Do not release inaccessible lesson records through history.
                try: await authorize(self.db, user, row['lesson_id'])
                except HTTPException: continue
                row['source_current'] = False
                row['current_context'] = None
            result.append(row)
        await authorize(self.db, user)
        return {'proposals': result}

    async def _applicable(self, user, proposal_id):
        """The held proposal and its lesson, for the lesson's own (teaching) trainer only."""
        from core.schedule_participant_availability import effective_participants
        if not apply_enabled():
            fail('Not found.', 404)
        actor, _ = await authorize(self.db, user)
        if actor.get('role') != 'trainer':
            fail("Applying a proposal is for the lesson's own trainer.", 403)
        row = await self.db[COLLECTION].find_one({'_id': proposal_id, 'actor_id': actor['id'], 'barn_id': resolve_barn_id(actor)})
        if not row:
            fail('This proposal is unavailable.', 404)
        lesson = await self.db.lessons.find_one(barn_filter(actor, {'id': row['lesson_id']}), {'_id': 0})
        # Never another trainer's lesson: not a covered trainer's, not one a substitute now teaches.
        if not lesson or effective_participants(lesson).get('trainer') != actor['id']:
            fail('This lesson is unavailable in your current scheduling scope.', 404)
        return actor, row, lesson

    async def _current(self, user, row):
        view = await self.context(user, Selection.model_validate(row['reviewed_context']['selection']))
        return view, [b for b in view['blockers'] if b != AGREEMENT]

    async def _moved_by(self, row):
        """Did this proposal move its lesson? The lesson's own history records the proposal id."""
        lesson = await self.db.lessons.find_one({'id': row['lesson_id'], 'barn_id': row['barn_id']}, {'_id': 0, 'reschedule_history': 1})
        for entry in reversed((lesson or {}).get('reschedule_history') or []):
            if ((entry or {}).get('provenance') or {}).get('proposal_id') == row['id']:
                return entry
        return None

    async def _finish(self, row, actor_id, context_version, start_time):
        await self.db[COLLECTION].update_one({'_id': row['_id'], 'state': {'$in': ['applying', 'held_for_agreement']}}, {'$set': {
            'state': 'applied', 'applied_at': datetime.now(timezone.utc).isoformat(), 'applied_by': actor_id,
            'applied_context_version': context_version, 'applied_start_time': start_time,
            'calendar_changed': True, 'basis': APPLY_BASIS}, '$unset': {'applying_at': ''}})

    async def _settle(self, row):
        """An interrupted apply: finish it if the lesson moved, release a stale claim if it did not."""
        if row.get('state') != 'applying':
            return row
        moved = await self._moved_by(row)
        if moved:
            await self._finish(row, row.get('applying_by'), row.get('applying_context_version'), moved.get('to'))
        elif datetime.fromisoformat(row.get('applying_at') or '1970-01-01T00:00:00+00:00') < datetime.now(timezone.utc) - STALE_APPLYING:
            await self.db[COLLECTION].update_one({'_id': row['_id'], 'state': 'applying'},
                                                 {'$set': {'state': 'held_for_agreement'}, '$unset': {'applying_at': ''}})
        else:
            return row
        return await self.db[COLLECTION].find_one({'_id': row['_id']})

    async def _proposed_start(self, actor, selection):
        """The proposed barn-local time as UTC ISO, refused when it does not exist (a clock change) or has passed."""
        from core.barn_clock import barn_zone
        zone = await barn_zone(self.db, resolve_barn_id(actor))
        wall = datetime.combine(date.fromisoformat(selection['proposed_date']), time.fromisoformat(selection['proposed_time']))
        start = wall.replace(tzinfo=zone).astimezone(timezone.utc)
        if start.astimezone(zone).replace(tzinfo=None) != wall:
            fail('That local time does not exist on that day (the clocks change). Choose another time.', 422)
        return start

    async def apply_view(self, user, proposal_id):
        actor, row, lesson = await self._applicable(user, proposal_id)
        row = await self._settle(row)
        if row['state'] == 'applied':
            return {'proposal_id': row['id'], 'state': 'applied', 'applied_start_time': row.get('applied_start_time'),
                    'blockers': [], 'can_apply': False, 'arena_booking_moved': False}
        view, blockers = await self._current(user, row)
        if view['output_version'] != row['reviewed_context'].get('output_version'):
            blockers = blockers + ['current_review_required']  # the AI output changed: a fresh proposal is needed
        if (await self._proposed_start(actor, view['selection'])) <= datetime.now(timezone.utc):
            blockers = blockers + [PASSED]
        return {'proposal_id': row['id'], 'state': row['state'], 'context_version': view['context_version'],
                'selection': view['selection'], 'lesson': view['lesson'], 'guardian': view['guardian'], 'arena': view['arena'],
                'participants': view.get('participants'), 'blockers': blockers,
                'can_apply': row['state'] == 'held_for_agreement' and not blockers, 'arena_booking_moved': False}

    async def apply(self, user, proposal_id, body, request):
        actor, row, lesson = await self._applicable(user, proposal_id)
        row = await self._settle(row)
        if row['state'] == 'applied':
            if row.get('applied_context_version') == body.context_version:
                return {'proposal': await self.receipt(user, row['request_id']), 'replayed': True, 'arena_booking_moved': False}
            fail('This proposal was already applied.')
        if row['state'] != 'held_for_agreement':
            fail('Only a held proposal can be applied.')
        if body.confirm_apply is not True:
            fail('Confirm the exact change before applying it.', 422)
        view, blockers = await self._current(user, row)
        if view['context_version'] != body.context_version:
            fail('The lesson, schedule or agreement state changed. Review the current proposal before applying.')
        if view['output_version'] != row['reviewed_context'].get('output_version'):
            blockers = blockers + ['current_review_required']
        selection = view['selection']
        start = await self._proposed_start(actor, selection)
        if start <= datetime.now(timezone.utc):
            blockers = blockers + [PASSED]
        if blockers:
            raise HTTPException(409, {'code': 'schedule_conflict_review_required', 'blockers': blockers,
                                      'guardian': view['guardian'], 'arena': view['arena'],
                                      'participants': view.get('participants'),
                                      'message': 'Resolve every conflict before applying. This path has no override.'}, headers=PRIVATE)
        start_time = start.isoformat()
        # Claim the proposal before the move, so a second press cannot move the lesson twice.
        claimed = await self.db[COLLECTION].update_one({'_id': row['_id'], 'state': 'held_for_agreement'},
                                                       {'$set': {'state': 'applying', 'applying_at': datetime.now(timezone.utc).isoformat(),
                                                                 'applying_by': actor['id'], 'applying_context_version': view['context_version']}})
        if not claimed.matched_count:
            fail('This proposal changed. Review it before applying.')
        provenance = {'basis': APPLY_BASIS, 'proposal_id': row['id'], 'job_id': selection['job_id'],
                      'output_version': view['output_version'], 'context_version': view['context_version']}
        try:
            moved = await self.apply_move(actor, lesson, start_time=start_time, duration_min=selection['duration_min'],
                                          reason=selection['reason'], request=request, provenance=provenance)
        except BaseException:
            # Release the claim only if the lesson did not move; once it moved, this proposal is applied
            # whatever failed after the write (an event or audit insert), so it can never apply twice.
            if await self._moved_by(row):
                await self._finish(row, actor['id'], view['context_version'], start_time)
            else:
                await self.db[COLLECTION].update_one({'_id': row['_id'], 'state': 'applying'},
                                                     {'$set': {'state': 'held_for_agreement'}, '$unset': {'applying_at': ''}})
            raise
        await self._finish(row, actor['id'], view['context_version'], start_time)
        return {'proposal': await self.receipt(user, row['request_id']), 'lesson': {k: moved.get(k) for k in ('id', 'start_time', 'duration_min')},
                'arena_booking_moved': False, 'messages_sent': False}

    async def options(self, user, proposal_id):
        from core import lesson_openings
        from core.barn_clock import barn_zone
        actor, row, lesson = await self._applicable(user, proposal_id)
        if row['state'] != 'held_for_agreement':
            fail('Other times are offered only for a held proposal.')
        selection = row['reviewed_context']['selection']
        barn_id = resolve_barn_id(actor)
        zone = await barn_zone(self.db, barn_id)
        now = datetime.now(timezone.utc)
        today = now.astimezone(zone).date()
        # A private move cannot admit a group; exclude groups before the bounded read.
        openings = await self.db[lesson_openings.OPENINGS].find(
            {'barn_id': barn_id, 'trainer_user_id': actor['id'], 'status': 'active',
             'group': {'$ne': True}, 'duration_min': {'$gte': selection['duration_min']}},
            {'_id': 0}).sort('id', 1).to_list(100)
        dates = []
        for opening in openings:
            first = today + timedelta(days=(opening['weekday'] - today.weekday()) % 7)
            dates += [(first + timedelta(days=7 * week), opening) for week in range(OPTIONS_DAYS // 7 + 1)
                      if first + timedelta(days=7 * week) <= today + timedelta(days=OPTIONS_DAYS)]
        dates.sort(key=lambda pair: (pair[0], pair[1]['start'], pair[1]['id']))
        found, checked, read, seen = [], 0, 0, {(selection['proposed_date'], selection['proposed_time'])}  # never the proposal itself
        for day, opening in dates:
            if len(found) >= OPTIONS_MAX or checked >= OPTIONS_CHECKED or read >= OPTIONS_READ:
                break
            if (day.isoformat(), opening['start']) in seen:
                continue  # one option per time, however many openings share it
            read += 1
            slot = await lesson_openings.occurrence(self.db, opening, day.isoformat())
            if (not slot['runs'] or slot['blackout'] or slot['holders'] or slot['trainer_busy']
                    or slot['start'] < now + timedelta(hours=opening.get('notice_hours') or 0)):
                continue
            checked += 1
            choice = Selection.model_validate({**selection, 'proposed_date': day.isoformat(), 'proposed_time': opening['start']})
            try:
                arena = arena_request(choice)
            except HTTPException:
                continue
            domain = await self.domain_context(actor, lesson, arena)
            if domain['blockers']:
                continue
            seen.add((day.isoformat(), opening['start']))  # taken only once offered, so a twin opening still gets its turn
            found.append({'selection': choice.model_dump(), 'opening_id': opening['id'],
                          'start_time': slot['start'].astimezone(zone).isoformat(), 'guardian': domain['guardian'],
                          'arena': domain['arena']})
        lines = [f"- {datetime.fromisoformat(o['start_time']).strftime('%A %-d %B, %H:%M')}" for o in found]
        return {'proposal_id': row['id'], 'options': found, 'checked': checked, 'days': OPTIONS_DAYS,
                'barn_timezone': getattr(zone, 'key', None),
                'message_suggestion': ('Could we move the lesson to one of these times?\n' + '\n'.join(lines)) if found else None,
                'communications': {'send_allowed': False, 'recipient_review_required': True, 'content_review_required': True},
                'calendar_changed': False}
