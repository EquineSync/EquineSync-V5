"""Group-only live-record filtering in discovery and transactional admission."""
import pytest
import test_lesson_group_openings as gt
from test_lesson_group_openings import db, _dates_now


@pytest.mark.parametrize('deleted_count', [1, 501])
@pytest.mark.parametrize('has_peer', [False, True])
def test_soft_deleted_lessons_do_not_hide_or_refuse_a_group_before_read_caps(client, db, deleted_count, has_peer):
    group = gt.ok(gt.make_group(client))
    if has_peer:
        gt.ok(gt.join(client, group))
    db.lessons.insert_many([
        {'id': f'deleted-private-{n:03}', 'barn_id': gt.BARN, 'rider_id': 'unrelated-rider',
         'trainer_id': 'trainer_g', 'start_time': gt.slot(), 'duration_min': 45,
         'deleted_at': gt.TODAY.isoformat()}
        for n in range(deleted_count)
    ])
    rider, user = ('r_b', 'rider_b') if has_peer else ('r_a', 'rider_a')
    assert gt.DAY3.isoformat() in {entry['date'] for entry in gt.dates(client, user=user)}
    result = gt.ok(gt.join(client, group, rider=rider, user=user))
    assert result['rider_id'] == rider
    assert gt.booked(db) == (['r_a', 'r_b'] if has_peer else ['r_a'])
    assert db.lesson_group_join_receipts.count_documents({}) == (2 if has_peer else 1)
    assert db.audit_log.count_documents({'action': 'lesson_group.joined'}) == (2 if has_peer else 1)


def test_a_live_private_lesson_still_hides_and_refuses_the_group(client, db):
    group = gt.ok(gt.make_group(client))
    gt.ok(gt.join(client, group))
    gt.lesson(db, 'live-private')
    assert gt.DAY3.isoformat() not in {entry['date'] for entry in gt.dates(client, user='rider_b')}
    refused = gt.join(client, group, rider='r_b', user='rider_b')
    assert refused.status_code == 409 and gt.code(refused) == 'trainer_busy', refused.text
    assert gt.booked(db) == ['r_a']
    assert db.lesson_group_join_receipts.count_documents({}) == 1
