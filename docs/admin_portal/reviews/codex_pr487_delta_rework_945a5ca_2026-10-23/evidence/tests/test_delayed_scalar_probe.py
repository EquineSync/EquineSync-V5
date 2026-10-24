import asyncio
import copy
import json
from pathlib import Path
from bson import ObjectId
from pymongo.errors import AutoReconnect
from audit_test_support import fake_audit_store
from test_equinesync_admin_console import _db, _client, SUPER


def test_delayed_status_write_can_override_a_later_action(monkeypatch):
    store = fake_audit_store(monkeypatch)
    db = _db()
    oid = ObjectId()
    row = {'_id':oid, 'id':'review-ticket', 'status':'new', 'internal_notes':[]}
    db.support_tickets.rows.append(row)
    real = db.support_tickets.update_one
    delayed = []

    async def delay_once(*args, **kwargs):
        if not delayed:
            delayed.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
            raise AutoReconnect('independent review delayed request')
        return await real(*args, **kwargs)
    monkeypatch.setattr(db.support_tickets,'update_one', delay_once)
    c = _client(db, SUPER)
    url = f'/api/admin/portal/support/st_{oid}/status'
    first = c.post(url,headers={'Idempotency-Key':'review-key-a'},json={'status':'in_progress'})
    retry = c.post(url,headers={'Idempotency-Key':'review-key-a'},json={'status':'in_progress'})
    later = c.post(url,headers={'Idempotency-Key':'review-key-b'},json={'status':'resolved'})
    before_late = row['status']
    args, kwargs=delayed[0]
    result=asyncio.run(real(*args,**kwargs))
    proof={
        'first_status':first.status_code,'first_detail':first.json(),
        'retry_status':retry.status_code,'retry_body':retry.json(),
        'later_status':later.status_code,'later_body':later.json(),
        'before_late_delivery':before_late,'after_late_delivery':row['status'],
        'delayed_filter': {str(k):str(v) for k,v in args[0].items()},
        'late_update_matched':result.matched_count,
    }
    Path('/private/tmp/equinesync-pr487-945a5ca/evidence/tests/delayed_scalar_proof.json').write_text(json.dumps(proof,indent=2)+'\n')
    assert first.status_code == 503, first.text
    assert retry.status_code == 200, retry.text
    assert later.status_code == 200, later.text
    assert before_late == 'resolved'
    # Positive reproduction: an old write is accepted and rewinds later state.
    assert result.matched_count == 1 and row['status'] == 'in_progress'
