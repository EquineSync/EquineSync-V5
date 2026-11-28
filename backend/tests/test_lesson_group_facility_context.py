"""Group authority uses existing canonical facility sources inside its transaction.

The current router's platform-only disabled gate remains unchanged. These
regressions cover the group transaction after that gate has already passed.
"""
import pytest

from core.tenancy import PRIMARY_BARN_ID
import test_lesson_group_legacy_context as lc

gt = lc.gt
db = lc.db
_dates_now = lc._dates_now
_primary_scope = lc._primary_scope


def _wizard_only(db):
    row = db.barns.find_one({"id": PRIMARY_BARN_ID}, {"_id": 0})
    assert row
    db.barn.insert_one(row)
    assert db.barns.delete_one({"id": PRIMARY_BARN_ID}).deleted_count == 1
    assert db.barns.count_documents({"id": PRIMARY_BARN_ID}) == 0


@pytest.mark.parametrize("phase", ["join", "replay"])
def test_a_wizard_only_facility_can_publish_join_and_replay_a_group_date(client, db, phase):
    rid = "wizard-only-" + phase
    opening = winner = None
    if phase == "replay":
        opening = gt.ok(gt.make_group(client))
        winner = gt.ok(lc._join(client, opening, rid))
    _wizard_only(db)
    if opening is None:
        # Publishing and discovery explicitly accept this supported legacy state.
        opening = gt.ok(gt.make_group(client))
    shown = gt.dates(client)
    assert any(row["opening_id"] == opening["id"] and row["date"] == gt.DAY3.isoformat() for row in shown)
    answer = lc._join(client, opening, rid)
    assert answer.status_code == 200, answer.text
    if winner is not None:
        assert answer.json() == winner
    lc._artifacts(db, 1, rid)
    assert db.barns.count_documents({"id": PRIMARY_BARN_ID}) == 0, "authority must not manufacture a platform barn"


@pytest.mark.parametrize("phase", ["join", "replay"])
def test_a_facility_disabled_after_the_router_gate_cannot_join_or_replay(client, db, monkeypatch, phase):
    from core import lesson_booking_writer, lesson_group_bookings as groups
    opening = gt.ok(gt.make_group(client))
    rid = "disabled-after-gate-" + phase
    if phase == "replay":
        gt.ok(lc._join(client, opening, rid))
    observed = []
    if phase == "join":
        original = lesson_booking_writer.book

        async def disable_after_gate(router, fields, request, user, also, **options):
            observed.append(True)
            db.barns.update_one({"id": PRIMARY_BARN_ID}, {"$set": {"status": "disabled"}})
            return await original(router, fields, request, user, also, **options)

        monkeypatch.setattr(lesson_booking_writer, "book", disable_after_gate)
    else:
        original = groups._receipt

        async def disable_after_receipt(db_arg, key, body_hash, session=None):
            result = await original(db_arg, key, body_hash, session=session)
            if session is None and key.get("request_id") == rid and not observed:
                assert result is not None, "replay must start from a committed receipt"
                observed.append(True)
                db.barns.update_one({"id": PRIMARY_BARN_ID}, {"$set": {"status": "disabled"}})
            return result

        monkeypatch.setattr(groups, "_receipt", disable_after_receipt)
    answer = lc._join(client, opening, rid)
    assert (answer.status_code, answer.json().get("detail")) == (404, "Rider not found"), answer.text
    assert observed == [True], "disable must occur after the route's facility gate passed"
    lc._artifacts(db, int(phase == "replay"), rid)


@pytest.mark.parametrize("phase", ["join", "replay"])
def test_a_committed_facility_disable_wins_over_an_older_join_or_replay_snapshot(client, db, monkeypatch, phase):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from core import lesson_group_bookings as groups

    opening = gt.ok(gt.make_group(client))
    rid = "disabled-snapshot-" + phase
    if phase == "replay":
        gt.ok(lc._join(client, opening, rid))
    reached, release = Event(), Event()
    paused = []
    original = groups._fence_source

    async def hold_before_facility_fence(db_arg, collection, query, session, seen):
        if collection == "barns" and query.get("id") == PRIMARY_BARN_ID and not paused:
            paused.append(True)
            # The family actor was already read/fenced in this transaction;
            # its snapshot predates the existing facility row's outside update.
            reached.set()
            assert await asyncio.to_thread(release.wait, 30), "facility disable never released the snapshot"
        return await original(db_arg, collection, query, session, seen)

    monkeypatch.setattr(groups, "_fence_source", hold_before_facility_fence)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(lc._join, client, opening, rid)
        try:
            assert reached.wait(30), "the transaction never reached its existing facility fence"
            changed = db.barns.update_one({"id": PRIMARY_BARN_ID}, {"$set": {"status": "disabled"}})
            assert changed.modified_count == 1
            assert db.barns.find_one({"id": PRIMARY_BARN_ID})["status"] == "disabled"
        finally:
            release.set()
        answer = pending.result(timeout=30)
    assert paused == [True]
    assert (answer.status_code, answer.json().get("detail")) == (404, "Rider not found"), answer.text
    lc._artifacts(db, int(phase == "replay"), rid)
