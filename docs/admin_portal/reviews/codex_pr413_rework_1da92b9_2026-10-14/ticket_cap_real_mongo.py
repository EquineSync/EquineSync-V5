"""Reproduce candidate-cap starvation using actual account_view and local MongoDB."""
import asyncio
import json
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from motor.motor_asyncio import AsyncIOMotorClient
from core import platform_assist as assist

HERE = Path(__file__).resolve().parent
ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
TARGET, OTHER = 'codex-p413-target', 'codex-p413-other'


async def main():
    client = AsyncIOMotorClient('mongodb://127.0.0.1:27017/?serverSelectionTimeoutMS=5000')
    name = 'equinesync_test_codex_p413_cap_' + uuid.uuid4().hex
    db = client[name]
    result = {'started_utc': datetime.now(timezone.utc).isoformat(),
              'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
              'scope': 'Local MongoDB only, synthetic UUID database, actual account_view; no app server or provider',
              'mongo_version': (await client.server_info())['version'], 'cases': []}
    try:
        await db.users.insert_one({'id': TARGET, 'full_name': 'Synthetic target', 'role': 'owner'})
        for conflicts, eligible in [(199, 1), (200, 1), (201, 1), (1, 200), (0, 201)]:
            await db.support_tickets.delete_many({})
            rows = [{'id': f'conflict-{i}', 'submitter_user_id': OTHER, 'user_id': TARGET}
                    for i in range(conflicts)]
            rows += [{'id': f'valid-{i}', 'submitter_user_id': TARGET} for i in range(eligible)]
            await db.support_tickets.insert_many(rows, ordered=True)
            candidates = await db.support_tickets.find(
                {'$or': [{f: TARGET} for f in assist.TICKET_REQUESTER_FIELDS]}, {'_id': 0}
            ).to_list(None)
            view = await assist.account_view(db, TARGET)
            returned = view['support_tickets']
            owned = [t for t in candidates if assist.ticket_requester_id(t) == TARGET]
            case = {'conflicting_candidates': conflicts, 'eligible_tickets': len(owned),
                    'candidate_count': len(candidates),
                    'first_candidate_ids': [t['id'] for t in candidates[:3]],
                    'last_candidate_ids': [t['id'] for t in candidates[-3:]],
                    'expected_return_count': min(len(owned), assist.TICKET_LIMIT),
                    'observed_return_count': len(returned),
                    'returned_ids': [t['id'] for t in returned],
                    'wrong_owner_returned': any(assist.ticket_requester_id(t) != TARGET for t in returned),
                    'mongo_ids_excluded': all('_id' not in t for t in returned)}
            result['cases'].append(case)
        assert [c['observed_return_count'] for c in result['cases']] == [1, 0, 0, 199, 200]
        assert all(not c['wrong_owner_returned'] and c['mongo_ids_excluded'] for c in result['cases'])
        result['counterexample_confirmed'] = True
    finally:
        await client.drop_database(name)
        result['synthetic_database_removed'] = name not in await client.list_database_names()
        client.close()
        result['finished_utc'] = datetime.now(timezone.utc).isoformat()
        HERE.joinpath('ticket_cap_real_mongo.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'cases': [{k: c[k] for k in ('conflicting_candidates', 'eligible_tickets',
                       'expected_return_count', 'observed_return_count')} for c in result['cases']],
                       'synthetic_database_removed': result['synthetic_database_removed']}))


asyncio.run(main())
