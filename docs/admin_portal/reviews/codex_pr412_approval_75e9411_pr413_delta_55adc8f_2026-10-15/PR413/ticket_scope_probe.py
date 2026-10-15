"""Offline exact-function delta probe; no app imports, providers or databases."""
import ast
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
PATH = 'backend/core/platform_assist.py'
BASE = '1da92b93ebc9c71fb6d7448fcaa6c65bef3c392e'
HEAD = '55adc8f5777dbb8b5ba7e73cd849f3da79f890a3'
assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() == HEAD
current = ast.parse((ROOT / PATH).read_text())
prior = ast.parse(subprocess.check_output(['git', 'show', f'{BASE}:{PATH}'], cwd=ROOT, text=True))
def named(tree, name):
    return next(x for x in tree.body if getattr(x, 'name', None) == name or isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in x.targets))
unchanged_names = ['TICKET_REQUESTER_FIELD', 'TICKET_REQUESTER_LEGACY_FIELDS', 'TICKET_REQUESTER_FIELDS', 'TICKET_LIMIT', 'ticket_requester_id', 'account_view', 'scrub', 'ACCOUNT_PROJECTION', 'SUMMARY_PROJECTION', '_is_minor_data', 'record_access']
unchanged = {name: ast.dump(named(prior, name)) == ast.dump(named(current, name)) for name in unchanged_names}
assert all(unchanged.values())
find_calls = [next(n for n in ast.walk(named(t, 'tickets_for_user')) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'find') for t in (prior, current)]
assert ast.dump(find_calls[0]) == ast.dump(find_calls[1])
names = unchanged_names[:4] + ['ticket_requester_id', 'tickets_for_user']
body = [ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + [named(current, name) for name in names]
ns = {}
exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(ROOT / PATH), 'exec'), ns)

class Cursor:
    def __init__(self, rows, log): self.rows, self.log, self.pos = rows, log, 0
    def __aiter__(self): return self
    async def __anext__(self):
        if self.pos >= len(self.rows):
            self.log['exhausted'] = True
            raise StopAsyncIteration
        row = self.rows[self.pos]
        self.pos += 1
        self.log['visited'] = self.pos
        return row

class Collection:
    def __init__(self, rows): self.rows, self.log = rows, {'visited': 0, 'exhausted': False}
    def find(self, query, projection):
        matches = [row for row in self.rows if any(all(row.get(k) == v for k, v in branch.items()) for branch in query['$or'])]
        self.log.update({'query': query, 'projection': projection, 'candidate_count': len(matches)})
        return Cursor([{k: v for k, v in row.items() if k != '_id'} for row in matches], self.log)

TARGET, OTHER = 'target-user', 'other-user'
def conflicts(n): return [{'id': f'conflict-{i}', 'submitter_user_id': OTHER, 'user_id': TARGET} for i in range(n)]
def eligible(n): return [{'_id': f'mongo-{i}', 'id': f'valid-{i}', 'submitter_user_id': TARGET} for i in range(n)]
async def run_case(name, rows):
    coll = Collection(rows)
    got = await ns['tickets_for_user'](SimpleNamespace(support_tickets=coll), TARGET)
    expected = [row['id'] for row in rows if ns['ticket_requester_id'](row) == TARGET][:200]
    ids = [row['id'] for row in got]
    assert ids == expected, (name, ids, expected)
    assert len(ids) == len(set(ids)) and all('_id' not in row for row in got)
    return {'name': name, 'expected_count': len(expected), 'actual_count': len(ids), 'ids': ids, 'trace': coll.log, 'passed': True}

async def run():
    suffix = [{'id': 'valid-canonical', 'submitter_user_id': TARGET}, {'id': 'valid-legacy', 'created_by_user_id': TARGET}]
    results = [await run_case(f'{n}_conflicts_then_canonical_and_legacy', conflicts(n) + suffix) for n in (199, 200, 201)]
    for nconflict, nvalid in ((1,200),(0,199),(0,200),(0,201)):
        results.append(await run_case(f'{nconflict}_conflicts_{nvalid}_valid', conflicts(nconflict) + eligible(nvalid)))
    controls = [
        {'id': 'canonical', 'submitter_user_id': TARGET},
        {'id': 'legacy-user', 'user_id': TARGET},
        {'id': 'legacy-creator', 'created_by_user_id': TARGET},
        {'id': 'legacy-requester', 'requester_user_id': TARGET},
        {'id': 'empty-fallback', 'submitter_user_id': '', 'user_id': TARGET},
        {'id': 'null-fallback', 'submitter_user_id': None, 'user_id': TARGET},
        {'id': 'multiple-same', 'submitter_user_id': TARGET, 'user_id': TARGET},
        {'id': 'canonical-other', 'submitter_user_id': OTHER, 'user_id': TARGET},
        {'id': 'legacy-precedence-other', 'user_id': OTHER, 'requester_user_id': TARGET},
        {'id': 'unrelated', 'submitter_user_id': OTHER}, {'id': 'missing-requester'}]
    results += [await run_case('precedence_fallback_controls', controls), await run_case('only_conflicts', conflicts(201)), await run_case('no_candidates', [])]
    assert results[6]['trace']['visited'] == 200 and not results[6]['trace']['exhausted']
    assert results[-2]['trace']['exhausted'] and results[-1]['trace']['exhausted']
    return results
cases = asyncio.run(run())
HERE = Path(__file__).parent
HERE.joinpath('ticket_scope_probe.json').write_text(json.dumps({'head': HEAD, 'method': __doc__, 'cases': cases}, indent=2) + '\n')
report = {
    'head': HEAD, 'comparison_base': BASE,
    'disposition': 'R-413-01_RESOLVED_NO_NEW_RUNTIME_FINDINGS', 'findings': [],
    'mechanism': 'Async scan adds only tickets whose resolved requester equals the account, and stops immediately after 200 eligible rows or cursor exhaustion.',
    'references': {'scan': 'backend/core/platform_assist.py:215-230', 'precedence': 'backend/core/platform_assist.py:200-212', 'account_scrub': 'backend/core/platform_assist.py:233-271'},
    'source_invariants': unchanged, 'find_filter_and_projection_ast_unchanged': True,
    'offline_validation': {'case_count': len(cases), 'all_passed': True, 'cases': [{'name': c['name'], 'expected': c['expected_count'], 'actual': c['actual_count'], 'visited': c['trace']['visited'], 'exhausted': c['trace']['exhausted']} for c in cases]},
    'limits': ['AST-extracted exact functions with an in-memory query/projection-respecting async cursor; no full app imports or external connections.', 'Parent runs actual MongoDB suites; this subreview did not rerun them.', 'Existing unsorted selection and pagination scope are unchanged.', 'Runtime review does not authorize integration: PR413 remains held for rebase onto corrected PR412 and final-head review.', 'No repository edits, staging, vault, provider calls or GitHub mutations.'],
    'probe_files': ['ticket_scope_probe.py', 'ticket_scope_probe.json']
}
HERE.joinpath('code_review.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({'disposition': report['disposition'], 'offline_cases': len(cases), 'unchanged_source_invariants': len(unchanged)}))
