"""Synthetic route regressions for the source-matched family workflow audit.

Most cases use in-process fakes; one mounted case uses synthetic fixtures in
an isolated loopback MongoDB. No provider, message, payment or AI model is used.
"""
from copy import deepcopy

import pytest

from routes.backlog import _classify_arena_conflicts
from test_rf9_trainer_operating_center import _client, _real_trainer
from test_training_share_with_owner import _FakeDB, _Collection, _app, TRAINER, OWNER


def test_shared_training_uses_the_same_owner_allowlist_on_both_read_paths():
    db = _FakeDB()
    db.owners = _Collection([])
    own = db.training.rows[0]
    own.update(rating=8, homework="Practise transitions", guardian_guard_state_token="private-guard-state")
    assert _app(db, TRAINER).post('/api/training/t-own/share', json={'owner_visible': True}).status_code == 200
    owner = _app(db, OWNER)
    summary = owner.get('/api/horse-ledger/horse-1/owner-summary').json()['training_summary']['recent_training'][0]
    ordinary = owner.get('/api/training')
    assert ordinary.status_code == 200
    assert ordinary.json() == [summary]
    assert summary['exercises'] == 'Transitions' and summary['rating'] == 8
    assert summary['homework'] == 'Practise transitions'
    assert 'Staff-only critique' not in ordinary.text and 'private-guard-state' not in ordinary.text
    staff = _app(db, TRAINER).get('/api/training').json()
    assert next(row for row in staff if row['id'] == 't-own')['notes'] == 'Staff-only critique must not leak'


def block(identity, start='10:00', end='11:00', count=2, **changes):
    return {'id': identity, 'data': {'arena_name': 'Indoor', 'date': '2026-11-02',
        'start_time': start, 'end_time': end, 'booking_mode': 'shared_arena',
        'status': 'reserved', 'capacity_count': count, 'capacity_limit': 4, **changes}}


def proposed(start='10:00', end='11:00', count=2, **changes):
    return block('proposed', start, end, count, **changes)['data']


@pytest.mark.parametrize('count,held', [(2, False), (3, True)])
def test_shared_arena_counts_existing_and_new_occupancy(count, held):
    result = _classify_arena_conflicts(proposed(count=count), [block('existing')])
    assert result['requires_review'] is held


def test_capacity_uses_peak_simultaneous_occupancy_not_sum_of_touching_intervals():
    existing = [block('first', '10:00', '10:30'), block('second', '10:30', '11:00')]
    result = _classify_arena_conflicts(proposed(), existing)
    assert not result['requires_review']
    # A third booking crosses that boundary, so the maximum really exceeds four.
    existing.append(block('crossing', '10:20', '10:40', 1))
    assert _classify_arena_conflicts(proposed(), existing)['requires_review']


@pytest.mark.parametrize('change', [{'data_status': 'cancelled'}, {'data_status': 'canceled'},
                                   {'top_status': 'cancelled'}, {'archived_at': '2026-10-19T00:00:00Z'}])
def test_cancelled_and_archived_rows_do_not_use_capacity(change):
    row = block('inactive', count=4)
    if 'data_status' in change: row['data']['status'] = change['data_status']
    if 'top_status' in change: row['status'] = change['top_status']
    if 'archived_at' in change: row['archived_at'] = change['archived_at']
    assert not _classify_arena_conflicts(proposed(), [row])['requires_review']


def test_arena_capacity_is_scoped_to_date_arena_and_half_open_interval():
    rows = [block('other-arena', count=4, arena_name='Outdoor'),
            block('other-date', count=4, date='2026-11-03'), block('adjacent', '11:00', '12:00', 4)]
    assert not _classify_arena_conflicts(proposed(), rows)['requires_review']


def test_edit_does_not_count_its_own_previous_reservation():
    row = block('editing', count=4)
    assert not _classify_arena_conflicts(proposed(count=4), [row], exclude_record_id='editing')['requires_review']


def test_capacity_uses_current_stricter_limit_and_does_not_assume_missing_counts():
    assert _classify_arena_conflicts(proposed(count=1, capacity_limit=10), [block('existing', count=4)])['requires_review']
    missing = block('unknown')
    del missing['data']['capacity_count']
    assert _classify_arena_conflicts(proposed(), [missing])['requires_review']


@pytest.mark.parametrize('count', [True, 1.5, 'unknown', '\u00b2'])
def test_invalid_existing_count_is_held_for_review_instead_of_assumed_zero(count):
    assert _classify_arena_conflicts(proposed(), [block('invalid', count=count)])['requires_review']


def test_existing_explicit_overlap_and_reasoned_override_contract_is_preserved():
    existing = [block('existing', count=2)]
    assert _classify_arena_conflicts(proposed(booking_mode='exclusive', count=1), existing)['requires_review']
    result = _classify_arena_conflicts(proposed(count=3, conflict_override_reason='Manager reviewed the recorded conflict'), existing)
    assert result['state'] == 'override_accepted'


def test_mounted_arena_create_holds_over_capacity_and_admits_a_fitting_share(client, isolated_app_database):
    from test_gate6_wave1_authority_controls import _seed_admin, _arena_payload
    headers = _seed_admin(isolated_app_database)
    path = '/api/feature-modules/arena-schedule/records'
    first = client.post(path, headers=headers, json=_arena_payload(
        title='First shared booking', booking_mode='shared_arena', capacity_count=2, capacity_limit=4))
    assert first.status_code == 200, first.text
    before = isolated_app_database.arena_schedule_blocks.count_documents({})
    held = client.post(path, headers=headers, json=_arena_payload(
        title='Would exceed capacity', booking_mode='shared_arena', capacity_count=3, capacity_limit=4))
    assert held.status_code == 409, held.text
    assert held.json()['detail']['capacity']['peak_count'] == 5
    assert isolated_app_database.arena_schedule_blocks.count_documents({}) == before
    fits = client.post(path, headers=headers, json=_arena_payload(
        title='Fits capacity', booking_mode='shared_arena', capacity_count=2, capacity_limit=4))
    assert fits.status_code == 200, fits.text
    assert fits.json()['data']['conflict_details']['capacity']['peak_count'] == 4


TRAINER_ACTOR = {'id': 'trainer-1', 'barn_id': 'barn-1', 'role': 'trainer', 'full_name': 'Avery Trainer'}


@pytest.mark.parametrize('changes', [{'start_time': 'not-a-date'}, {'start_time': '2026-11-02'},
    {'start_time': '2026-11-02T25:00:00Z'}, {'duration_min': 0}, {'duration_min': -30},
    {'duration_min': 481}, {'duration_min': True}, {'duration_min': 1.5}])
def test_create_lesson_rejects_invalid_interval_before_inserting(changes):
    client, db = _client(TRAINER_ACTOR)
    before = deepcopy(db.lessons.rows)
    result = client.post('/api/lessons', json={'rider_id': 'rider-1', 'horse_id': 'horse-1',
        'start_time': '2026-11-02T10:00:00Z', **changes})
    assert result.status_code == 422
    assert db.lessons.rows == before


@pytest.mark.parametrize('start', ['2026-11-02T10:00:00Z', '2026-11-02T10:00:00-06:00', '2026-11-02T10:00:00'])
@pytest.mark.parametrize('duration', [1, 480])
def test_create_lesson_preserves_valid_existing_timestamp_forms_and_duration_bounds(start, duration, client, isolated_app_database):
    db = isolated_app_database
    result = client.post('/api/lessons', headers=_real_trainer(db), json={'rider_id': 'rider-1', 'start_time': start, 'duration_min': duration})
    assert result.status_code == 200, result.text
    row = db.lessons.find_one({'id': result.json()['id']})
    assert row['start_time'] == start
    assert row['duration_min'] == duration


@pytest.mark.parametrize('changes', [{'start_time': 'not-a-date'}, {'start_time': '2026-11-02'},
    {'duration_min': 0}, {'duration_min': -30}, {'duration_min': 481}, {'duration_min': True}])
def test_reschedule_uses_same_interval_validation_without_changing_current_record(changes):
    client, db = _client(TRAINER_ACTOR)
    before = deepcopy(db.lessons.rows)
    result = client.post('/api/lessons/lesson-own/reschedule', json={'start_time': '2026-11-02T10:00:00Z', **changes})
    assert result.status_code == 422
    assert db.lessons.rows == before
