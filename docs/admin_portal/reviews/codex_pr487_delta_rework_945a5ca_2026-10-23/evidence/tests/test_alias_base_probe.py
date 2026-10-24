import json
from pathlib import Path
from bson import ObjectId
from audit_test_support import fake_audit_store
from test_equinesync_admin_console import _db, _client, SUPER
from core.editor_commands import COLLECTION
import core.admin_editor_commands as integration
import test_owner_sees_everything as fake


def test_base_e19_alias_completes_when_audit_is_down(monkeypatch):
    # Extend only the fake query matcher to honor the real guard's exact-document CAS.
    real_matches=fake._matches
    def matches(doc,query):
        for key,value in (query or {}).items():
            if key=='$and':
                if not all(matches(doc,part) for part in value):return False
            elif key=='$expr':
                assert value['$eq'][0]=='$$ROOT'
                if doc != value['$eq'][1]['$literal']:return False
            elif not real_matches(doc,{key:value}):return False
        return True
    monkeypatch.setattr(fake,'_matches',matches)
    store=fake_audit_store(monkeypatch)
    db=_db();oid=ObjectId()
    row={'_id':oid,'id':'review-base-ticket','status':'new','internal_notes':[]}
    db.support_tickets.rows.append(row)
    c=_client(db,SUPER)
    source=c.get('/api/editor-sources/admin_support_editor',params={'subject_id':f'st_{oid}'})
    assert source.status_code==200,source.text
    body={'request_id':'review-base-request','base_version':source.json()['source_version'],
          'context':{'subject_id':f'st_{oid}','source_version':'everyday-editor:v1','record_id':'status'},
          'data':{'status':'in_progress'}}
    async def refuse(doc):raise RuntimeError('review refusing audit store')
    monkeypatch.setattr(store,'insert_one',refuse)
    first=c.post('/api/editor-commands/admin_support_editor/status',json=body)
    second=c.post('/api/editor-commands/admin_support_editor/status',json=body)
    proof={'source':integration.__file__,'first_status':first.status_code,'first':first.json(),
           'retry_status':second.status_code,'retry':second.json(),'domain_status':row['status'],
           'outer_states':[r['state'] for r in db[COLLECTION].rows]}
    Path('/private/tmp/equinesync-pr487-945a5ca/evidence/tests/alias_refused_base_e19b538.json').write_text(json.dumps(proof,indent=2)+'\n')
    assert first.status_code==200 and first.json()['state']=='completed',first.text
    assert second.status_code==200 and second.json()['state']=='completed',second.text
    assert row['status']=='in_progress'
