"""Classification, no-content inventory and durable key rotation boundaries."""
import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import input_recovery as recovery
from core import recovery_disposition as disposition
from routes.retention import build_router
from test_input_recovery import Db, client, open_draft, encrypted, put
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)
from audit_test_support import fake_audit_store  # noqa: E402


@pytest.fixture(autouse=True)
def _acknowledging_audit_store(monkeypatch):
    """D-08a (G1c): the recovery inventory is a fail-closed read; its access row must be acknowledged before the answer leaves, so the fake
    app gets an in-memory acknowledging audit store. The read is refused with 503 otherwise."""
    return fake_audit_store(monkeypatch)


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("INPUT_RECOVERY_ENABLED", "true")
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", disposition.POLICY_ID)
    monkeypatch.setenv("INPUT_RECOVERY_ACTIVE_KEY_ID", "old")
    monkeypatch.setenv("INPUT_RECOVERY_KEYRING_JSON", json.dumps({"old": recovery.b64(bytes(range(32)))}))


def test_policy_requires_real_approved_mapping_and_test_id_cannot_activate_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    assert disposition.resolve_policy(disposition.POLICY_ID)["classification_approved"] is True
    for value in ["", "made-up-approved", disposition.TEST_POLICY_ID]:
        monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", value)
        with pytest.raises(Exception) as exc:
            recovery.configuration()
        assert exc.value.status_code == 503


def test_pending_apply_retains_private_recovery_and_policy_mismatch_withholds_keys(monkeypatch):
    c, db, _ = client()
    opened = open_draft(c, "billing_payer_change")
    payload = {"form": {"source_assignment_id": "old", "target_assignment_id": "new", "effective_date": "2026-10-15", "items": []}, "pendingApply": {"preview_id": "p1"}}
    assert put(c, opened, encrypted(opened, payload)).status_code == 200
    row = db.private_input_recovery.rows[0]
    assert row['lifecycle']['unresolved_command'] is True
    assert "old" not in json.dumps(row['lifecycle'])
    assert c.delete(f'/api/recovery-drafts/{opened["draft_id"]}', params={"expected_revision": 1}).status_code == 409
    monkeypatch.setenv("INPUT_RECOVERY_RETENTION_POLICY_ID", disposition.TEST_POLICY_ID)
    result = c.get(f'/api/recovery-drafts/{opened["draft_id"]}')
    assert result.status_code == 409 and 'key_b64' not in result.text
    assert db.private_input_recovery.rows[0]['snapshot']


def test_classification_respects_holds_ids_and_no_guessed_expiry():
    now = datetime(2026, 10, 14, tzinfo=timezone.utc)
    row = {"draft_id": "d1", "user_id": "u", "barn_id": "barn", "state": "discarded", "retention_policy_id": disposition.POLICY_ID,
           "discarded_at": (now-timedelta(days=31)).isoformat(), "lifecycle": disposition.lifecycle_metadata({"form": {"notes": "not in report"}})}
    assert disposition.classify(row, [], now=now) == 'disposition_coordination_required'
    for scope in [{"record_id": "d1", "collection": recovery.COLLECTION}, {"user_id": "u"}, {"barn_id": "barn"}]:
        hold = {"status": "active", "scope": scope}
        assert disposition.classify(row, [hold], now=now) == 'legal_hold'
    assert disposition.classify({**row, "discarded_at": (now-timedelta(days=29)).isoformat()}, [], now=now) == 'soft_delete_window'
    assert disposition.classify({**row, "discarded_at": "invalid"}, [], now=now) == 'invalid_discard_timestamp'
    for payload, result in [({"_recovery_completed": True}, 'retain_active_or_late_branch'), ({"pendingCreate": {"id": "c"}}, 'unresolved_command'), ({"attachment": {"source_id": "source"}}, 'source_dependency_requires_review')]:
        assert disposition.classify({**row, "state": "active", "lifecycle": disposition.lifecycle_metadata(payload)}, [], now=now) == result


class Cursor:
    def __init__(self, rows): self.rows = deepcopy(rows)
    def sort(self, field, direction):
        self.rows.sort(key=lambda r: r.get(field, ""), reverse=direction<0)
        return self
    async def to_list(self, n): return self.rows[:n]


def install_find(db):
    for name in [recovery.COLLECTION, 'legal_holds']:
        collection = db[name]
        collection.find = lambda query=None, *args, _collection=collection, **kwargs: Cursor([r for r in _collection.rows if all((r.get(k, "") > v["$gt"] if isinstance(v, dict) and "$gt" in v else r.get(k) == v) for k, v in (query or {}).items())])


def test_inventory_is_read_only_content_free_and_founder_only():
    c, db, _ = client()
    opened = open_draft(c)
    assert put(c, opened, encrypted(opened, {"form": {"notes": "SECRET_PRIVATE_CANARY"}})).status_code == 200
    install_find(db)
    before = deepcopy(db.private_input_recovery.rows)
    report = asyncio.run(disposition.inventory(db))
    assert report['deleted'] == 0 and report['deletion_available'] is False
    assert 'key_b64' not in json.dumps(report) and 'SECRET_PRIVATE_CANARY' not in json.dumps(report)
    assert before == db.private_input_recovery.rows
    actor = {"id": "operator", "role": "admin", "barn_id": "barn", "_privileged_session": proven_verdict()}  # P01-D
    app = FastAPI(); app.include_router(build_router(db=db, get_current_user=lambda: actor), prefix='/api')
    api = TestClient(app)
    for role in [None, 'platform_admin', 'support_admin', 'read_only_auditor']:
        actor['platform_role'] = role
        assert api.get('/api/admin/retention/recovery/inventory').status_code == 403
        assert api.post('/api/admin/retention/recovery/rewrap', json={'apply': False}).status_code == 403
    actor['platform_role'] = 'super_admin'
    assert api.get('/api/admin/retention/recovery/inventory').status_code == 200
    assert api.get('/api/admin/retention/recovery/inventory?limit=0').status_code == 422


def test_rotation_preserves_exact_snapshot_key_and_concurrent_edits(monkeypatch):
    c, db, _ = client()
    opened = open_draft(c)
    assert put(c, opened, encrypted(opened, {"form": {"notes": "recover me"}})).status_code == 200
    install_find(db)
    before = deepcopy(db.private_input_recovery.rows[0])
    old_master = bytes(range(32)); new_master = bytes(reversed(range(32)))
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'new')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'old': recovery.b64(old_master), 'new': recovery.b64(new_master)}))
    preview = asyncio.run(disposition.rewrap_batch(db))
    assert preview['counts'] == {'would_rewrap': 1}
    assert db.private_input_recovery.rows[0] == before
    applied = asyncio.run(disposition.rewrap_batch(db, apply=True))
    assert applied['counts'] == {'rewrapped': 1} and applied['keys_retired'] == 0
    after = db.private_input_recovery.rows[0]
    assert after['snapshot'] == before['snapshot'] and after['revision'] == before['revision']
    assert recovery._unwrap(after, {'new': new_master}) == recovery._unwrap(before, {'old': old_master})
    assert c.get(f'/api/recovery-drafts/{opened["draft_id"]}').json()['key_b64'] == opened['key_b64']
    assert asyncio.run(disposition.rewrap_batch(db, apply=True))['counts'] == {'already_current': 1}
    db.private_input_recovery.rows[0] = deepcopy(before)
    update = db.private_input_recovery.update_one
    async def racing(query, change):
        db.private_input_recovery.rows[0]['revision'] += 1
        return await update(query, change)
    db.private_input_recovery.update_one = racing
    assert asyncio.run(disposition.rewrap_batch(db, apply=True))['counts'] == {'changed_during_rotation': 1}
    assert db.private_input_recovery.rows[0]['wrapped_key'] == before['wrapped_key']


def test_rotation_missing_keys_and_legal_holds_leave_rows_untouched(monkeypatch):
    c, db, _ = client(); opened = open_draft(c); install_find(db)
    before = deepcopy(db.private_input_recovery.rows)
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'new')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'new': recovery.b64(bytes(reversed(range(32))))}))
    assert asyncio.run(disposition.rewrap_batch(db, apply=True))['counts'] == {'key_unavailable': 1}
    db.legal_holds.rows.append({'status': 'active', 'scope': {'record_id': opened['draft_id']}})
    assert asyncio.run(disposition.rewrap_batch(db, apply=True))['counts'] == {'held': 1}
    assert before == db.private_input_recovery.rows


def test_inventory_pages_past_current_or_held_prefix_and_never_ignores_old_hold():
    db = Db(); install_find(db)
    for index in range(5):
        db.private_input_recovery.rows.append({"draft_id": f"d{index}", "state": "active", "user_id": "u", "retention_policy_id": disposition.POLICY_ID, "lifecycle": disposition.lifecycle_metadata({})})
    db.legal_holds.rows.extend({"status": "active", "scope": {"record_id": f"other-{i}"}} for i in range(600))
    db.legal_holds.rows.append({"status": "active", "scope": {"record_id": "d4"}})
    first = asyncio.run(disposition.inventory(db, limit=2))
    second = asyncio.run(disposition.inventory(db, limit=2, after=first['next_after']))
    third = asyncio.run(disposition.inventory(db, limit=2, after=second['next_after']))
    assert [first['examined'], second['examined'], third['examined']] == [2, 2, 1]
    assert third['dispositions'] == {'legal_hold': 1} and third['next_after'] is None
    rotation = asyncio.run(disposition.rewrap_batch(db, apply=True, limit=1, after='d3'))
    assert rotation['counts'] == {'held': 1}
    before = deepcopy(db.private_input_recovery.rows)
    db.legal_holds.rows.extend({"status": "active", "scope": {"user_id": f"other-{i}"}} for i in range(4400))
    with pytest.raises(Exception) as failure:
        asyncio.run(disposition.rewrap_batch(db, apply=True))
    assert failure.value.status_code == 503
    assert before == db.private_input_recovery.rows


def test_rotation_begins_once_just_before_its_first_row_write_and_never_when_nothing_is_written(monkeypatch):
    """G7: the action runner's ``begin`` marks where a failure stops meaning that nothing changed."""
    c, db, _ = client()
    for notes in ("first", "second"):
        opened = open_draft(c)
        assert put(c, opened, encrypted(opened, {"form": {"notes": notes}})).status_code == 200
        db.private_input_recovery.rows[-1]["scope_key"] = f"g7-{notes}"  # two drafts, so two writes
    install_find(db)
    monkeypatch.setenv('INPUT_RECOVERY_ACTIVE_KEY_ID', 'new')
    monkeypatch.setenv('INPUT_RECOVERY_KEYRING_JSON', json.dumps({'old': recovery.b64(bytes(range(32))), 'new': recovery.b64(bytes(reversed(range(32))))}))
    events = []
    update = db.private_input_recovery.update_one

    async def writing(query, change):
        events.append("write")
        return await update(query, change)
    db.private_input_recovery.update_one = writing

    async def begin():
        events.append("begin")
    assert asyncio.run(disposition.rewrap_batch(db, begin=begin))['counts'] == {'would_rewrap': 2}
    assert events == []  # a dry run writes nothing and never begins
    assert asyncio.run(disposition.rewrap_batch(db, apply=True, begin=begin))['counts'] == {'rewrapped': 2}
    assert events == ["begin", "write", "write"]
    events.clear()
    assert asyncio.run(disposition.rewrap_batch(db, apply=True, begin=begin))['counts'] == {'already_current': 2}
    assert events == []  # nothing to rewrap: nothing begun
