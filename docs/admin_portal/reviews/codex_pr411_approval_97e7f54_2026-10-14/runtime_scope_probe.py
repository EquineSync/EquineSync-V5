"""Offline review probe: AST-extracted current functions, in-memory projected rows only."""
import ast
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
BASE = 'f226afef315aae2880cf2aa38f492222137d8df9'
HEAD = '97e7f54819e0b11bcf1eef46f8f2de8630e3518e'
HLG = 'backend/core/horse_ledger_grants.py'
ASSIST = 'backend/core/platform_assist.py'

def tree(path, revision=None):
    source = subprocess.check_output(['git', 'show', f'{revision}:{path}'], cwd=ROOT, text=True) if revision else (ROOT / path).read_text()
    return ast.parse(source)

def node(path, name, revision=None):
    for x in tree(path, revision).body:
        if getattr(x, 'name', None) == name:
            return x
        if isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in x.targets):
            return x
    raise KeyError((path, name))

def val(path, name):
    x = node(path, name).value
    return ast.literal_eval(x.args[0] if isinstance(x, ast.Call) else x)

def load_functions(path, names, ns):
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)] + [node(path, n) for n in names], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(ROOT / path), 'exec'), ns)

ns = {
    'fd08': SimpleNamespace(**{n: val('backend/core/leasee_grants.py', n) for n in ('OWNER_FIELDS', 'OWNER_LIST_FIELDS')}),
    'USER_SUMMARY_FIELDS': val(ASSIST, 'USER_SUMMARY_FIELDS'),
    'ACCOUNT_STANDING_REMEDY': val(HLG, 'ACCOUNT_STANDING_REMEDY'),
    **{n: val('backend/core/account_memberships.py', n) for n in ('MEMBERSHIP_COLLECTION', 'ACCOUNT_TYPE_INDIVIDUAL_OWNER')},
}
load_functions(HLG, ['_role', '_horse_owner_id', 'horse_owner_user', 'owner_account_standing'], ns)
load_functions(ASSIST, ['_is_minor_data', '_summary'], ns)
for path, names in [(ASSIST, ['_is_minor_data', '_summary', 'horse_view', 'record_access']), (HLG, ['_horse_owner_id', 'owner_account_standing', 'request_removal', 'new_removal_request', 'removal_view'])]:
    for name in names:
        assert ast.dump(node(path, name)) == ast.dump(node(path, name, BASE)), (path, name)

class Rows:
    def __init__(self, rows): self.rows = rows
    async def to_list(self, limit): return self.rows[:limit]

class DB:
    def __init__(self, owner, memberships=()):
        self.owner = owner
        self.memberships = list(memberships)
        self.users = self
        self.reads = []
    async def find_one(self, query, projection):
        self.reads.append({'filter': query, 'projection': projection})
        if not self.owner or query.get('id') != self.owner.get('id'): return None
        return {k: self.owner[k] for k,v in projection.items() if v == 1 and k in self.owner}
    def __getitem__(self, name):
        assert name == ns['MEMBERSHIP_COLLECTION']
        return self
    def find(self, query, projection):
        return Rows([x for x in self.memberships if x.get('user_id') == query.get('user_id')])

async def probe():
    forbidden = (val('backend/core/helpers.py', 'USER_SECRET_FIELDS') | val(ASSIST, 'SENSITIVE_KEYS')) - {'_id'}
    statuses = [('minor_13_to_17', True), ('under_13', True), ('unknown', True), ('UNKNOWN', True), ('adult', False), ('Adult', False), (None, False), ('', False), ('   ', False), ('<absent>', False)]
    results = []
    for status, expected in statuses:
        owner = {'id': 'offline-owner', 'role': 'horse_owner', 'barn_id': 'offline-barn', 'full_name': 'Offline Owner', 'email': 'owner@fixtures.invalid', **{f: 'SECRET_SENTINEL' for f in forbidden}}
        if status != '<absent>': owner['minor_status'] = status
        db = DB(owner)
        projected = await ns['horse_owner_user'](db, {'primary_owner_id': 'offline-owner'})
        assert ns['_is_minor_data'](projected) is expected
        assert not forbidden.intersection(projected)
        assert 'minor_status' not in ns['_summary'](projected)
        assert 'SECRET_SENTINEL' not in repr(ns['_summary'](projected))
        assert set(db.reads[0]['projection']) == {'_id', 'id', 'role', 'barn_id', 'email', 'full_name', 'minor_status'}
        results.append({'status': status, 'classification': expected, 'owner_dto_excludes_status': True, 'query_excludes_secret_fields': True})
    no_owner_db = DB(None)
    assert await ns['horse_owner_user'](no_owner_db, {'id': 'no-owner'}) is None
    assert no_owner_db.reads == []
    assert await ns['horse_owner_user'](no_owner_db, {'owner_user_id': 'missing'}) is None
    assert ns['_is_minor_data'](None) is False
    standing_scenarios = [
        ('standalone', {'id': 'u', 'role': 'horse_owner'}, [], False),
        ('individual_membership', {'id': 'u', 'role': 'horse_owner', 'barn_id': 'b'}, [{'user_id': 'u', 'account_type': 'individual_owner'}], False),
        ('other_active_membership', {'id': 'u', 'role': 'horse_owner', 'barn_id': 'b'}, [{'user_id': 'u', 'barn_id': 'other', 'membership_status': 'active'}], False),
        ('other_inactive_membership', {'id': 'u', 'role': 'horse_owner', 'barn_id': 'b'}, [{'user_id': 'u', 'barn_id': 'other', 'membership_status': 'inactive'}], True),
        ('same_barn', {'id': 'u', 'role': 'horse_owner', 'barn_id': 'b'}, [{'user_id': 'u', 'barn_id': 'b'}], True),
        ('no_memberships', {'id': 'u', 'role': 'trainer', 'barn_id': 'b'}, [], True),
    ]
    standings = []
    for label, owner, memberships, expected in standing_scenarios:
        baseline = await ns['owner_account_standing'](DB(owner, memberships), owner, 'b')
        assert baseline['dependent_on_facility'] is expected
        for status, _ in statuses:
            variant = {**owner, 'minor_status': status}
            assert await ns['owner_account_standing'](DB(variant, memberships), variant, 'b') == baseline
        standings.append({'scenario': label, 'dependent_on_facility': expected, 'unchanged_for_all_statuses': True})
    return results, standings

classifications, standings = asyncio.run(probe())
report = {
    'head': HEAD, 'base': BASE,
    'decision': 'APPROVE_WITHIN_RUNTIME_REVIEW_SCOPE', 'actionable_findings': [],
    'method': 'Source trace, base/head AST comparisons, selected exact function bodies executed offline with projection-respecting in-memory DB fakes. No full module imports, application startup, conftest, external connections, credentials or repository edits.',
    'runtime_delta': {'path': HLG, 'lines': [579, 582], 'change': 'Adds only minor_status to existing inclusion projection; selector and owner resolution unchanged.'},
    'callers': [
        {'path': ASSIST, 'lines': [238, 266], 'flow': 'horse_view -> horse_owner_user -> _is_minor_data -> includes_minor_data; owner response passes through _summary and scrub.'},
        {'path': HLG, 'lines': [624, 643], 'flow': 'request_removal -> horse_owner_user -> owner_account_standing; only standing enters saved removal request/audit, never raw owner or minor_status.'}
    ],
    'classification_policy': {'unchanged_at_base': True, 'references': ['backend/core/platform_assist.py:105-107', 'backend/core/minor_safety.py:19-28'], 'cases': classifications},
    'owner_response': {'status_not_in_owner_dto': True, 'references': ['backend/core/platform_assist.py:123-146', 'backend/core/platform_assist.py:252-265']},
    'audit_flow': {'same_flag_forwarded_to_metadata': True, 'references': ['backend/routes/admin_portal/assist.py:56-67', 'backend/core/platform_assist.py:110-118'], 'limit': 'Source trace verifies classification forwarded to audit writer; no claim of durable audit persistence.'},
    'standing_policy': {'unchanged_at_base': True, 'references': ['backend/core/horse_ledger_grants.py:543-562', 'backend/core/horse_ledger_grants.py:585-643', 'backend/routes/horse_ledger_grants.py:336-349'], 'cases': standings},
    'other_boundaries': ['Approved owner selection and single-owner classification remain unchanged.', 'No new permission/reason behavior or frontend code.', 'Absent owner/no owner id remains None and false classification.'],
    'tests_limit': 'Parent independently runs focused regression. This subreview did not run pytest, MongoDB, staging or provider commands.'
}
Path(__file__).with_name('code_review.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({'decision': report['decision'], 'classification_cases': len(classifications), 'standing_scenarios': len(standings), 'standing_status_comparisons': len(standings)*len(classifications), 'findings': 0}))
