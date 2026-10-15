"""Offline exact-function probe. No app import, network, database or credentials."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
SOURCE = ROOT / 'backend/core/platform_assist.py'
module = ast.parse(SOURCE.read_text())
names = {'TICKET_REQUESTER_FIELD', 'TICKET_REQUESTER_LEGACY_FIELDS', 'TICKET_REQUESTER_FIELDS', 'TICKET_LIMIT'}
body = [ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)]
for item in module.body:
    if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in item.targets):
        body.append(item)
    elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name in {'ticket_requester_id', 'tickets_for_user'}:
        body.append(item)
ns = {}
exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(SOURCE), 'exec'), ns)

class Cursor:
    def __init__(self, rows, log): self.rows, self.log = rows, log
    async def to_list(self, length):
        self.log['to_list_limit'] = length
        self.log['fetched_candidates'] = len(self.rows[:length])
        return self.rows[:length]

class Tickets:
    def __init__(self, rows): self.rows, self.log = rows, {}
    def find(self, query, projection):
        # Exact scalar string-ID cases; each Mongo OR match yields a document once.
        def matches(row):
            return any(all(row.get(k) == v for k, v in branch.items()) for branch in query['$or'])
        hits = [{k: v for k, v in row.items() if k != '_id'} for row in self.rows if matches(row)]
        self.log.update({'query': query, 'projection': projection, 'matching_candidates_total': len(hits)})
        return Cursor(hits, self.log)

TARGET = 'offline-user-a'
OTHER = 'offline-user-b'
async def run_case(name, rows):
    coll = Tickets(rows)
    result = await ns['tickets_for_user'](SimpleNamespace(support_tickets=coll), TARGET)
    expected = [row['id'] for row in rows if ns['ticket_requester_id'](row) == TARGET][:ns['TICKET_LIMIT']]
    observed = [row['id'] for row in result]
    return {'name': name, 'candidate_trace': coll.log, 'expected_matching_ticket_count': len(expected), 'actual_matching_ticket_count': len(observed), 'missing_ids': [v for v in expected if v not in observed], 'wrong_ids': [v for v in observed if v not in expected], 'actual_ids': observed, 'matches_expected': observed == expected}

async def main():
    controls = [
        {'id': 'canonical', 'submitter_user_id': TARGET},
        {'id': 'legacy_user', 'user_id': TARGET},
        {'id': 'legacy_creator', 'created_by_user_id': TARGET},
        {'id': 'legacy_requester', 'requester_user_id': TARGET},
        {'id': 'canonical_empty_legacy', 'submitter_user_id': '', 'user_id': TARGET},
        {'id': 'canonical_null_legacy', 'submitter_user_id': None, 'user_id': TARGET},
        {'id': 'multiple_same', 'submitter_user_id': TARGET, 'user_id': TARGET, 'created_by_user_id': TARGET},
        {'id': 'canonical_other', 'submitter_user_id': OTHER, 'user_id': TARGET},
        {'id': 'legacy_precedence_other', 'user_id': OTHER, 'requester_user_id': TARGET},
        {'id': 'unrelated', 'submitter_user_id': OTHER},
        {'id': 'missing_identity'},
    ]
    conflicts = [{'id': f'conflict-{i:03}', 'submitter_user_id': OTHER, 'user_id': TARGET} for i in range(200)]
    canonical = {'id': 'valid-canonical-after-conflicts', 'submitter_user_id': TARGET}
    legacy = {'id': 'valid-legacy-after-conflicts', 'requester_user_id': TARGET}
    valid = [{'id': f'valid-{i:03}', 'submitter_user_id': TARGET} for i in range(200)]
    cases = [await run_case('normal_canonical_legacy_conflicts_controls', controls),
             await run_case('200_conflicts_before_valid_canonical_and_legacy', conflicts + [canonical, legacy]),
             await run_case('one_conflict_before_200_valid', conflicts[:1] + valid),
             await run_case('200_valid_without_conflicts', valid)]
    assert cases[0]['matches_expected'] and cases[3]['matches_expected']
    assert cases[1]['actual_matching_ticket_count'] == 0 and cases[1]['expected_matching_ticket_count'] == 2
    assert cases[2]['actual_matching_ticket_count'] == 199 and cases[2]['expected_matching_ticket_count'] == 200
    for case in cases: assert case['wrong_ids'] == []
    Path(__file__).with_name('ticket_scope_probe.json').write_text(json.dumps({'method': __doc__, 'cases': cases}, indent=2) + '\n')
    print(json.dumps([{'name': c['name'], 'expected': c['expected_matching_ticket_count'], 'actual': c['actual_matching_ticket_count']} for c in cases]))

asyncio.run(main())
