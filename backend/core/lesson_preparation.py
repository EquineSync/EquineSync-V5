"""Source-attributed participant preparation, without model calls or writes.

This narrow lane reuses the existing participant/guardian relationship rules.
It deliberately does not call the lesson workspace's financial-allowance reads.
"""
from datetime import datetime, timezone

from fastapi import HTTPException

from core import training_features
from core.own_lessons import visible_riders
from core.tenancy import barn_filter


FIELDS = ('id', 'rider_id', 'start_time', 'duration_min', 'trainer_name',
          'horse_name', 'location_name', 'completed', 'cancelled', 'status',
          'deleted_at', 'updated_at')
PROJECTION = {'_id': 0, **{field: 1 for field in FIELDS}}


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


async def preparation(db, user, lesson_id):
    riders = await visible_riders(db, user)
    allowed = {row['id']: row for row in riders}
    query = barn_filter(user, {'id': lesson_id, 'rider_id': {'$in': list(allowed)}})
    row = await db.lessons.find_one(query, PROJECTION)
    if not row or row.get('deleted_at'):
        raise HTTPException(404, 'Lesson preparation is unavailable')
    # Recheck both current relationship and exact selected source. Revocation
    # or an edit during the read cannot release the former preparation.
    current = {r['id']: r for r in await visible_riders(db, user)}
    latest = await db.lessons.find_one(query, PROJECTION)
    if row['rider_id'] not in current:
        raise HTTPException(404, 'Lesson preparation is unavailable')
    if latest != row:
        raise HTTPException(409, 'The lesson changed. Refresh lessons before preparing.')

    cancelled = row.get('cancelled') or row.get('status') == 'cancelled'
    completed = row.get('completed') or row.get('status') == 'completed'
    status = 'cancelled' if cancelled else 'completed' if completed else 'scheduled'
    facts = {
        'rider_name': _text(current[row['rider_id']].get('full_name')) or 'Rider',
        'start_time': _time(row.get('start_time')),
        'duration_min': row.get('duration_min') if type(row.get('duration_min')) is int and row['duration_min'] > 0 else None,
        'trainer_name': _text(row.get('trainer_name')),
        'horse_name': _text(row.get('horse_name')),
        'location_name': _text(row.get('location_name')),
        'status': status,
    }
    questions = []
    for field, question in (
        ('start_time', 'Confirm the lesson time with your trainer.'),
        ('duration_min', 'Confirm the lesson duration with your trainer.'),
        ('trainer_name', 'Confirm who is teaching this lesson.'),
        ('horse_name', 'Confirm your horse with your trainer; no horse is chosen here.'),
        ('location_name', 'Confirm where to meet your trainer.'),
    ):
        if facts[field] is None:
            questions.append({'field': field, 'text': question})
    available = status == 'scheduled'
    result = {'preparation': {
        'lesson_id': lesson_id, 'available': available,
        'method': 'recorded_lesson_checklist', 'read_only': True,
        'source': {'kind': 'lesson', 'label': 'Recorded lesson schedule',
                   'recorded_as_of': _time(row.get('updated_at')),
                   'checked_at': datetime.now(timezone.utc).isoformat()},
        'facts': facts,
        'questions': questions if available else [],
        'checklist': [
            'Review the recorded time and meeting place.',
            'Bring questions about your last lesson or homework to your trainer.',
            'Ask your trainer about required equipment and any current restrictions before riding.',
        ] if available else [],
        'message': ('This checklist uses the recorded schedule. It is not an AI assessment, a riding clearance or a change to your lesson.'
                    if available else 'This lesson is recorded as ' + status + '. Choose a scheduled lesson for preparation.'),
    }}
    if available and training_features.enabled(training_features.PRACTICE):
        result['preparation'].update(await _shared_sources(db, user, current[row['rider_id']], facts, questions))
    return result


# The participant checklist questions, asked of the trainer instead.
TRAINER_QUESTIONS = {
    'start_time': 'What time is the lesson?',
    'duration_min': 'How long is the lesson?',
    'trainer_name': 'Who is teaching the lesson?',
    'horse_name': 'Which horse will be ridden?',
    'location_name': 'Where should we meet you?',
}
DRAFT_ITEMS = 5
FEEDBACK_ITEMS = 10


async def _own_minor_login(db, user, rider):
    """True when the reader is the minor rider themself (the refusal practice gives them)."""
    from core import practice_assignments as practice
    if not await practice._is_minor(db, user, rider):
        return False
    own = {str(user['student_profile_id'])} if user.get('student_profile_id') else set()
    own |= {str(sp['id']) for sp in await db.student_profiles.find(
        barn_filter(user, {'linked_user_id': user.get('id')}), {'_id': 0, 'id': 1}).to_list(50)}
    return str(rider.get('student_profile_id') or '') in own


async def _shared_sources(db, user, rider, facts, questions):
    """FF-16-R004: what the trainer shared for this rider, each with its source and version.

    The practice family view decides access, so a minor's own login gets no trainer
    text here either: their guardian keeps the practice list (FF-16-R007). Any other
    refusal is not ours to soften and propagates.
    """
    from core import practice_assignments as practice
    gaps = ['No lesson goals are recorded for riders in EquineSync. Ask your trainer what this lesson will work on.']
    try:
        view = await practice.family_view(db, user, rider['id'])
    except HTTPException as exc:
        if exc.status_code != 403 or not await _own_minor_login(db, user, rider):
            raise
        return {'shared_sources': {'homework': [], 'feedback': [], 'gaps': [
            'Your guardian keeps your practice list and asks your trainer for you.', *gaps]},
            'ask_trainer': {'available': False, 'reason': 'guardian_asks'}}
    homework = [{'text': item['text'],
                 'source': {'kind': 'practice_item', 'id': item['id'], 'text_version': item.get('text_version'),
                            'updated_at': item.get('updated_at')}} for item in view['items']]
    answered = [report for report in view['self_reports'] if report.get('response')]
    feedback = [{'text': report['response']['text'], 'responded_at': report['response'].get('responded_at'),
                 'source': {'kind': 'practice_response', 'report_id': report['id'], 'item_id': report['item_id'],
                            'item_version': report['item_version'], 'item_changed_since': report['item_changed_since']}}
                for report in answered[:FEEDBACK_ITEMS]]
    if not homework:
        gaps.append('Your trainer has not added practice items for this rider.')
    if not feedback:
        gaps.append('There is no shared trainer feedback on practice reports yet.')
    if len(answered) > FEEDBACK_ITEMS:
        gaps.append(f'Only the {FEEDBACK_ITEMS} most recent shared responses are listed.')
    guardian = await practice._is_minor(db, user, rider)
    whose = f"{facts['rider_name']}'s" if guardian else 'my'
    day = f" on {facts['start_time'][:10]}" if facts.get('start_time') else ''
    lines = [f'Questions about {whose} lesson{day}:']
    lines += [f"- {TRAINER_QUESTIONS.get(q['field'], q['text'])}" for q in questions]
    for item in homework[:DRAFT_ITEMS]:
        version = item['source']['text_version']
        lines.append(f"- About {whose} practice item \"{item['text']}\"" + (f' (version {version})' if version else '') + ':')
    if len(homework) > DRAFT_ITEMS:
        left = len(homework) - DRAFT_ITEMS
        lines.append(f"- ({left} more practice {'item is' if left == 1 else 'items are'} not listed here.)")
    return {'shared_sources': {'homework': homework, 'feedback': feedback, 'gaps': gaps},
            'ask_trainer': {'available': True, 'draft': '\n'.join(lines), 'sent': False,
                            # A label for the Messages screen: the thread itself is chosen and checked there.
                            'thread': 'guardian' if guardian else 'rider',
                            'note': (f"Review this and send it from Messages, in {facts['rider_name']}'s guardian thread. "
                                     if guardian else 'Review this and send it from Messages. ') + 'Nothing is sent from here.'}}
