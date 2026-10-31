"""Historical AI exports remain read-only, private and complete through closure."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from test_input_recovery import config, encrypted
from test_private_attachments_custody import scenario, cipher
from routes.ai_assistant import _output_version


async def prepared_ai(c, db, actor, *, file=False):
    job = {'id': 'historical-job', 'user_id': actor['id'], 'barn_id': actor['barn_id'],
           'source_id': 'synthetic-source', 'source_sha256': 'a' * 64,
           'draft_result': {'draft_inventory_candidates': [{'item_name': 'Retained original feed', 'quantity': 2}]}}
    await db.ai_draft_jobs.insert_one(job)
    # Every real job has its source row; a draft whose source is missing reads as removed (FF-38-R014).
    await db.ai_draft_sources.insert_one({'id': 'synthetic-source', 'user_id': actor['id'], 'barn_id': actor['barn_id'],
                                          'status': 'inline_ready'})
    version = _output_version(job)
    opened = await c.post('/api/recovery-drafts/open', json={'adapter': 'ai_review', 'record_id': job['id'], 'source_version': version})
    assert opened.status_code == 200, opened.text
    opened = opened.json()
    payload = {'reviewNote': 'Private historical review note', 'candidateEdits': {'0': {'quantity': '2.5'}},
               'candidateDisposition': {'0': 'corrected'},
               'pendingSave': {'request_id': 'held-not-approved', 'expected_output_version': version}}
    path = '/api/recovery-drafts/' + opened['draft_id']
    response = await c.put(path, json=encrypted(opened, payload))
    assert response.status_code == 200, response.text
    attachment = None
    if file:
        attachment = str(uuid4())
        content = b'Original private source bytes'
        metadata = {'name': 'source.txt', 'type': 'text/plain', 'size': len(content),
                    'sha256': hashlib.sha256(content).hexdigest(), 'chunks': 1}
        file_path = path + '/attachments/' + attachment
        assert (await c.put(file_path, json=cipher(opened, attachment, 'manifest', json.dumps(metadata).encode()))).status_code == 200
        assert (await c.put(file_path + '/chunks/0', json=cipher(opened, attachment, '0', content))).status_code == 200
        assert (await c.post(file_path + '/complete')).status_code == 200
    await db.ai_draft_jobs.update_one({'id': job['id']}, {'$set': {'draft_result': {'draft_inventory_candidates': [{'item_name': 'Changed current feed', 'quantity': 3}]}}})
    return opened, path, attachment


def assert_private_history(value):
    assert value['read_only'] is True and value['unconfirmed'] is True
    assert value['historical'] is True and value['official_action'] is False
    assert value['input'] == {'reviewNote': 'Private historical review note', 'candidateEdits': {'0': {'quantity': '2.5'}}}
    assert value['original_output']['draft_result']['draft_inventory_candidates'][0]['quantity'] == 2
    assert value['source_version'] == value['original_output']['source_version']
    assert not any(secret in json.dumps(value) for secret in ('pendingSave', 'candidateDisposition', 'wrapped_key', 'key_b64', 'ciphertext_b64'))


def test_historical_catalogue_and_explicit_exports_include_originals_without_reopening_edits():
    async def run(c, db, actor):
        opened, path, attachment = await prepared_ai(c, db, actor, file=True)
        catalogue = (await c.get('/api/recovery-drafts/catalogue')).json()['items']
        item = next(row for row in catalogue if row['draft_id'] == opened['draft_id'])
        assert item['historical'] and item['read_only'] and item['unconfirmed'] and item['can_export']
        assert item['can_restore'] is False
        assert 'Private historical review note' not in json.dumps(catalogue)
        result = await c.get(path + '/export')
        assert result.status_code == 200 and result.headers['cache-control'] == 'no-store, private'
        assert_private_history(result.json())
        account = await c.get('/api/account/private-export')
        assert account.status_code == 200 and account.json()['withheld'] == 0
        assert_private_history(account.json()['drafts'][0])
        assert len(account.json()['drafts'][0]['attachments']) == 1
        assert (await c.get(path + '/attachments/' + attachment + '/export')).content == b'Original private source bytes'
        assert (await c.get(path)).status_code == 409
        assert (await c.put(path, json=encrypted(opened, {'reviewNote': 'stale'}, revision=1))).status_code == 409
        assert (await c.post(path + '/restore', json={'expected_revision': 1})).status_code == 409
        assert (await c.get(path + '/attachments/' + attachment + '/chunks/0')).status_code == 409
        assert (await c.post(path + '/attachments/' + attachment + '/complete')).status_code == 409
        for collection in ('inventory', 'tasks', 'invoices', 'ai_draft_reviews'):
            assert await db[collection].count_documents({}) == 0
    scenario(run)


def test_historical_export_and_attachment_export_recheck_authority_and_discard_window():
    async def run(c, db, actor):
        opened, path, attachment = await prepared_ai(c, db, actor, file=True)
        original = dict(actor)
        for changed, status in (({'id': 'other'}, 404), ({'barn_id': 'other'}, 404), ({'role': 'groom'}, 403), ({'account_status': 'deleted'}, 403)):
            actor.update(changed)
            for route in (path + '/export', path + '/attachments/' + attachment + '/export', '/api/account/private-export/' + opened['draft_id'] + '/attachments'):
                denied = await c.get(route)
                assert denied.status_code == status
                assert 'Private historical' not in denied.text and 'Retained original' not in denied.text
            assert (await c.get('/api/recovery-drafts/catalogue')).json()['items'] == []
            prepared = await c.post('/api/account/private-closure-export', json={})
            assert prepared.status_code == 200 and prepared.json()['draft_count'] == 0
            actor.clear(); actor.update(original)
        await db.private_input_recovery.update_one({'draft_id': opened['draft_id']}, {'$set': {'state': 'discarded', 'discarded_at': datetime.now(timezone.utc).isoformat()}})
        item = (await c.get('/api/recovery-drafts/catalogue', params={'state': 'discarded'})).json()['items'][0]
        assert item['can_export'] and not item['can_restore']
        assert (await c.get(path + '/export')).status_code == 200
        await db.private_input_recovery.update_one({'draft_id': opened['draft_id']}, {'$set': {'discarded_at': (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()}})
        assert (await c.get(path + '/export')).status_code == 409
        assert (await c.get(path + '/attachments/' + attachment + '/export')).status_code == 409
        assert (await c.post('/api/account/private-closure-export', json={})).json()['draft_count'] == 0
        assert await db.private_input_recovery.count_documents({}) == 1
    scenario(run)


def test_historical_closure_export_preserves_encrypted_original_and_excludes_pending_commands():
    async def run(c, db, actor):
        opened, path, attachment = await prepared_ai(c, db, actor, file=True)
        result = await c.post('/api/account/private-closure-export', json={})
        assert result.status_code == 200 and result.json()['draft_count'] == 1, result.text
        token = result.json()['recovery_code']
        archive = await db.private_recovery_closure_exports.find_one({})
        assert token not in str(archive)
        assert 'Retained original feed' not in str(archive) and 'Private historical review note' not in str(archive)
        assert archive['key_dependencies'] and archive['frozen'][0]['row']['ai_original_output']
        actor['account_status'] = 'deleted'
        await db.users.insert_one({**actor, 'deleted_at': datetime.now(timezone.utc).isoformat()})
        assert (await c.get(path + '/export')).status_code == 403
        downloaded = await c.post('/api/account/private-closure-export/download', json={'recovery_code': token})
        assert downloaded.status_code == 200 and downloaded.headers['cache-control'] == 'no-store, private'
        assert_private_history(downloaded.json()['drafts'][0])
        file_result = await c.post(f'/api/account/private-closure-export/{opened["draft_id"]}/{attachment}/download', json={'recovery_code': token})
        assert file_result.content == b'Original private source bytes'
        await db.users.update_one({'id': actor['id']}, {'$set': {'deleted_at': (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()}})
        assert (await c.post('/api/account/private-closure-export/download', json={'recovery_code': token})).status_code == 410
    scenario(run)


def test_historical_export_is_honest_for_legacy_output_and_rejects_corrupt_ciphertext():
    async def run(c, db, actor):
        opened, path, _ = await prepared_ai(c, db, actor)
        original = await db.private_input_recovery.find_one({'draft_id': opened['draft_id']})
        await db.private_input_recovery.update_one({'draft_id': opened['draft_id']}, {'$unset': {'ai_original_output': ''}})
        result = await c.get(path + '/export')
        assert result.status_code == 200 and result.json()['original_output_available'] is False
        assert result.json()['original_output'] is None and result.json()['input']['reviewNote'] == 'Private historical review note'
        envelope = {**original['ai_original_output'], 'ciphertext_b64': 'aW52YWxpZA=='}
        await db.private_input_recovery.update_one({'draft_id': opened['draft_id']}, {'$set': {'ai_original_output': envelope}})
        assert (await c.get(path + '/export')).status_code == 422
        assert (await c.post('/api/account/private-closure-export', json={})).status_code == 422
        assert await db.private_recovery_closure_exports.count_documents({}) == 0
    scenario(run)
