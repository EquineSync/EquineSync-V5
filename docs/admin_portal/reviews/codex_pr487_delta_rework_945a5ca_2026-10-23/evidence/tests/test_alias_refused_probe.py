import json
from pathlib import Path
from bson import ObjectId
from audit_test_support import fake_audit_store
from test_equinesync_admin_console import _db, _client, SUPER
from core.editor_commands import COLLECTION
import core.admin_editor_commands as integration


def test_refused_alias_intent_stays_pending_after_store_recovery(monkeypatch):
    store = fake_audit_store(monkeypatch)
    db = _db()
    oid = ObjectId()
    row = {'_id':oid, 'id':'review-alias-ticket', 'status':'new', 'internal_notes':[]}
    db.support_tickets.rows.append(row)
    c = _client(db, SUPER)
    source = c.get('/api/editor-sources/admin_support_editor', params={'subject_id':f'st_{oid}'})
    assert source.status_code == 200, source.text
    envelope = {'request_id':'review-alias-request', 'base_version':source.json()['source_version'],
                'context':{'subject_id':f'st_{oid}', 'source_version':'everyday-editor:v1', 'record_id':'status'},
                'data':{'status':'in_progress'}}
    original = store.insert_one
    async def refuse(doc):
        raise RuntimeError('review refusing audit intent')
    monkeypatch.setattr(store,'insert_one',refuse)
    first = c.post('/api/editor-commands/admin_support_editor/status',json=envelope)
    monkeypatch.setattr(store,'insert_one',original)
    second = c.post('/api/editor-commands/admin_support_editor/status',json=envelope)
    receipt = c.get('/api/editor-commands/admin_support_editor/status/review-alias-request')
    prefix = Path(integration.__file__).parents[2].parent.name
    output={'source':integration.__file__,'first_status':first.status_code,'first':first.json(),
            'retry_status':second.status_code,'retry':second.json(),
            'receipt_status':receipt.status_code,'receipt':receipt.json(),
            'domain_status':row['status'],'outer_states':[r['state'] for r in db[COLLECTION].rows]}
    Path('/private/tmp/equinesync-pr487-945a5ca/evidence/tests',f'alias_refused_{prefix}.json').write_text(json.dumps(output,indent=2)+'\n')
    assert first.status_code == 503, first.text
    assert second.status_code == 200 and second.json()['state'] == 'pending', second.text
    assert receipt.status_code == 200 and receipt.json()['state'] == 'pending', receipt.text
    assert row['status'] == 'new'
