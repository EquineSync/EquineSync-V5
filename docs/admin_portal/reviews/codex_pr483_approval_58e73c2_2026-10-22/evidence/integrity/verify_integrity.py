"""Read-only exact-head PR483 delta integrity checks; no source mutations."""
import csv
import hashlib
import io
import json
import pathlib
import subprocess

ROOT = pathlib.Path('/private/tmp/equinesync-pr483-58e73c2/source')
OUT = pathlib.Path('/private/tmp/equinesync-pr483-58e73c2/evidence/integrity')
BASE = '20694cc666d688a18b74f831e23b05bcd94884c3'
HEAD = '58e73c2f447bdbd9ed3e58269ffcec0c2d74b72e'
PACK = 'docs/admin_portal/reviews/codex_pr483_rework_52bd8fb_2026-10-22'
RESIDENT = pathlib.Path('/private/tmp/equinesync-pr483-52bd8fb/review_pack')

def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args])

def rows(b):
    return list(csv.DictReader(io.StringIO(b.decode('utf-8-sig'), newline='')))

def sha(b):
    return hashlib.sha256(b).hexdigest()

def fmt(b):
    return {'utf8_bom': b.startswith(b'\xef\xbb\xbf'), 'crlf_count': b.count(b'\r\n'), 'lf_count': b.count(b'\n')}

assert git('rev-parse', 'HEAD').decode().strip() == HEAD
assert git('rev-parse', 'HEAD^').decode().strip() == BASE
changed = git('diff', '--name-only', BASE, HEAD).decode().splitlines()
authored = [p for p in changed if not p.startswith('docs/admin_portal/reviews/')]
pack = ROOT / PACK
allfiles = sorted(str(p.relative_to(pack)) for p in pack.rglob('*') if p.is_file())
residentfiles = sorted(str(p.relative_to(RESIDENT)) for p in RESIDENT.rglob('*') if p.is_file())
assert allfiles == residentfiles
entries = []
for line in (pack / 'SHA256SUMS').read_text().splitlines():
    if not line.strip():
        continue
    want, name = line.split(maxsplit=1)
    name = name.lstrip('*')
    got = sha((pack / name).read_bytes())
    assert got == want, (name, want, got)
    entries.append({'file': name, 'sha256': got})
byte_matches = {p: (pack / p).read_bytes() == (RESIDENT / p).read_bytes() for p in allfiles}
assert all(byte_matches.values())
assert len(allfiles) == 17 and len(entries) == 16
assert set(allfiles) == {'SHA256SUMS', *(entry['file'] for entry in entries)}
prior_archives_delta = [p for p in changed if p.startswith('docs/admin_portal/reviews/') and not p.startswith(PACK + '/')]
assert not prior_archives_delta
runtime_delta = git('diff', '--name-only', BASE, HEAD, '--', 'backend', 'frontend').decode().splitlines()
assert runtime_delta == ['backend/tests/test_permission_matrix_records.py']
immutable = [
    'docs/admin_portal/APG_DECISION_LOG.md',
    'docs/admin_portal/APG_GATE_REGISTER.csv',
    'docs/admin_portal/APG-00_ROUTE_ROLE_ACTION_MATRIX.csv',
    'docs/admin_portal/decisions',
]
assert not git('diff', '--name-only', BASE, HEAD, '--', *immutable)
whitespace = subprocess.run(['git', '-C', str(ROOT), '-c', 'core.whitespace=cr-at-eol', 'diff', '--check', BASE, HEAD, '--', '.', ':!docs/admin_portal/reviews'], capture_output=True, text=True)
assert whitespace.returncode == 0, whitespace.stdout + whitespace.stderr
matrix_b = (ROOT / 'docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv').read_bytes()
matrix = rows(matrix_b)
assert len(matrix) == 136 and all(len(x) == 16 and None not in x for x in matrix)
keys = [(x['method'], x['path']) for x in matrix]
assert len(keys) == len(set(keys))
assert fmt(matrix_b) == {'utf8_bom': False, 'crlf_count': 0, 'lf_count': 137}
backlog_path = 'docs/admin_portal/APG_BACKLOG.csv'
bb = (ROOT / backlog_path).read_bytes()
backlog = rows(bb)
old = rows(git('show', BASE + ':' + backlog_path))
assert len(backlog) == 54 and all(len(x) == 27 and None not in x for x in backlog)
old_by = {x['task_id']: x for x in old}
by = {x['task_id']: x for x in backlog}
assert len(by) == 54 and set(by) == set(old_by)
backlog_delta = {k: {f: {'old': old_by[k][f], 'new': by[k][f]} for f in by[k] if by[k][f] != old_by[k][f]} for k in by if by[k] != old_by[k]}
assert set(backlog_delta) == {'ADM-005', 'ADM-006'}
assert all(set(x) == {'status'} for x in backlog_delta.values())
gb = (ROOT / 'docs/admin_portal/APG_GATE_REGISTER.csv').read_bytes()
gates = rows(gb)
assert len(gates) == 10 and all(len(x) == 26 and None not in x for x in gates)
gate_by = {x['gate_id']: x for x in gates}
assert len(gate_by) == 10
for task in backlog:
    assert task['task_id'] in {x.strip() for x in gate_by[task['gate_id']]['task_ids'].split(';')}, task['task_id']
assert fmt(bb) == {'utf8_bom': True, 'crlf_count': 55, 'lf_count': 55}
assert fmt(gb) == {'utf8_bom': True, 'crlf_count': 11, 'lf_count': 11}
result = {
    'head': HEAD, 'parent': BASE, 'tree': git('rev-parse', 'HEAD^{tree}').decode().strip(),
    'tracked_source_clean': not git('status', '--porcelain', '--untracked-files=no'),
    'changed_files': len(changed), 'authored_files': authored,
    'runtime_changes': [], 'test_addition': runtime_delta,
    'accepted_decisions_and_D08a_table_unchanged': True, 'unchanged_scope': immutable,
    'all_prior_review_archives_unchanged': True,
    'authored_whitespace_exit': whitespace.returncode,
    'stored_pack': {'members': len(allfiles), 'checksums_verified': len(entries), 'manifest': entries, 'resident_file_bytes_match': byte_matches},
    'matrix': {'rows': len(matrix), 'columns': 16, 'unique_method_path': len(set(keys)), 'format': fmt(matrix_b)},
    'backlog': {'rows': 54, 'columns': 27, 'unique_ids': 54, 'delta': backlog_delta, 'format': fmt(bb)},
    'gate_register': {'rows': 10, 'columns': 26, 'unique_ids': 10, 'membership_valid': True, 'format': fmt(gb)},
}
(OUT / 'integrity.json').write_text(json.dumps(result, indent=2) + '\n')
(OUT / 'authored.diff').write_bytes(git('diff', '--no-ext-diff', BASE, HEAD, '--', '.', ':!docs/admin_portal/reviews'))
print(json.dumps({k: result[k] for k in ['head', 'parent', 'tree', 'tracked_source_clean', 'changed_files', 'authored_files', 'runtime_changes', 'authored_whitespace_exit']}, indent=2))
print('PASS: new pack 16/16 checksums and 17/17 resident byte matches; prior archives and decision sources unchanged; 136 unique matrix rows; 54 backlog tasks and 10 gates with full membership; only ADM-005 / ADM-006 status cells changed.')
