import os
import sys
from pathlib import Path
from types import SimpleNamespace
import json

BACKEND = Path('/tmp/equinesync-pr420-cfe76c4/source/backend')
sys.path[:0] = [str(BACKEND), str(BACKEND / 'tests')]
os.environ.setdefault('MONGO_URL', 'mongodb://127.0.0.1:27017/test')
os.environ.setdefault('DB_NAME', 'equinesync_test')
from test_admin_audit_durability_p01e import _db, _app, _AuditColl, SA
from core import audit, audit_policy


def test_routine_alerts_returns_customer_records_when_audit_is_down(monkeypatch):
    store = _AuditColl()
    store.fail = True
    monkeypatch.setattr(audit, 'db', SimpleNamespace(audit_log=store))
    audit.reset_health_for_tests()
    db = _db()
    # Existing fake does not implement aggregate; the denial-pattern dataset is empty.
    class EmptyCursor:
        async def to_list(self, length): return []
    db.audit_log.aggregate = lambda pipeline: EmptyCursor()
    db.users.rows.append({
        'id': 'cust_pending_123', 'role': 'horse_owner', 'barn_id': 'b1',
        'role_status': 'pending_review', 'created_at': '2020-01-01T00:00:00+00:00',
        'email': 'customer@fixtures.equinesync.invalid',
    })
    client = _app(db, SA, with_outside=False)
    client._transport.raise_server_exceptions = True
    response = client.get('/api/admin/portal/alerts')
    print('status=' + str(response.status_code))
    print('policy=' + audit_policy.classify('GET', '/api/admin/portal/alerts'))
    print('response=' + json.dumps(response.json(), sort_keys=True))
    print('audit_rows=' + str(len(store.rows)))
    print('audit_health=' + json.dumps(audit.health(), sort_keys=True))
    assert response.status_code == 200
    target = next(item for item in response.json()['items'] if item['key'] == 'pending_user_approval_stale')
    assert target['drill_in']['admin_ref'] == 'cust_pending_123'
    assert target['facility_id'] == 'b1'
    assert target['facility_name'] == 'Barn One'
    assert store.rows == []
    assert audit_policy.classify('GET', '/api/admin/portal/alerts') == 'routine_read'
