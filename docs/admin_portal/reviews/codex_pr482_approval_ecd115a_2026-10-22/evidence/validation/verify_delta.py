import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess

ROOT = Path('/private/tmp/equinesync-pr482-ecd115a')
SRC = ROOT / 'source'
OLD = '44db1b68b123351b40f7b5a012f9b01e75e2a263'
HEAD = 'ecd115ae5cb7124768218b83cec6bdbeefef52a3'
BASE = '314842eeaa7a92d60b8830b6de3047f4d1b8ccb8'

def git(*args):
    return subprocess.check_output(['git', '-C', str(SRC), *args])

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def verify_manifest(folder, filename='SHA256SUMS', resident=None):
    entries = []
    for line in (folder / filename).read_text().splitlines():
        digest, rel = line.split(None, 1)
        rel = rel.lstrip('*')
        p = (folder / rel).resolve()
        assert p.is_relative_to(folder.resolve())
        assert sha(p) == digest, rel
        entries.append(rel)
    files = sorted(str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file())
    result = {'manifest': str(folder.relative_to(SRC) / filename), 'verified': len(entries), 'members': len(files)}
    if resident:
        other = sorted(str(p.relative_to(resident)) for p in resident.rglob('*') if p.is_file())
        assert files == other
        assert all((folder / name).read_bytes() == (resident / name).read_bytes() for name in files)
        result['resident_members_identical'] = len(files)
    return result

assert git('rev-parse', 'HEAD').decode().strip() == HEAD
assert git('rev-parse', 'HEAD^').decode().strip() == OLD
assert git('merge-base', 'HEAD', BASE).decode().strip() == BASE
assert not git('status', '--porcelain')
assert not git('diff', '--name-only', BASE, HEAD, '--', 'backend', 'frontend')
delta = git('diff', '--name-only', OLD, HEAD).decode().splitlines()
maintained = [p for p in delta if '/reviews/' not in p]
expected = [
    'docs/admin_portal/APG_DECISION_LOG.md',
    'docs/admin_portal/HANDOFF.md',
    'docs/admin_portal/PACKET_P01-D_ADM-003.md',
    'docs/admin_portal/evidence/P01-D/P01-D_BUILD_RECORD_2026-10-19.md',
    'docs/admin_portal/evidence/P01-D/SHA256SUMS.txt',
]
assert sorted(maintained) == sorted(expected)
new_pack = 'docs/admin_portal/reviews/codex_pr482_rework_44db1b6_2026-10-22'
assert all(p in expected or p.startswith(new_pack + '/') for p in delta)
records = SRC / 'docs/admin_portal'
new_pack_check = verify_manifest(SRC / new_pack, resident=Path('/private/tmp/equinesync-pr482-44db1b6/review_pack'))
prior_packs = []
for name in ['codex_pr465_approval_c81f918_2026-10-21', 'codex_pr465_final_head_approval_d90c924_2026-10-21']:
    path = records / 'reviews' / name
    assert not git('diff', '--name-only', OLD, HEAD, '--', str(path.relative_to(SRC)))
    check = verify_manifest(path)
    check['unchanged_from_prior_head'] = True
    prior_packs.append(check)
build = verify_manifest(records / 'evidence/P01-D', 'SHA256SUMS.txt')

path = 'docs/admin_portal/APG_DECISION_LOG.md'
old_log = git('show', OLD + ':' + path).decode()
new_log = (SRC / path).read_text()
before = 'recovery by vault code (atomic claim bound to factor generation and session epoch)'
after = 'recovery by vault code, with atomic claims bound to the factor generation (the MFA sign-in claim also binds the session-epoch snapshot, while privileged access remains subject to the separate session / epoch checks),'
assert old_log.count(before) == 1
assert old_log.replace(before, after) == new_log

tables = {}
for filename in ['APG_BACKLOG.csv', 'APG_GATE_REGISTER.csv']:
    data = (records / filename).read_bytes()
    assert git('show', OLD + ':docs/admin_portal/' + filename) == data
    assert data.startswith(b'\xef\xbb\xbf')
    assert b'\n' not in data.replace(b'\r\n', b'')
    rows = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
    assert all(None not in row and None not in row.values() for row in rows)
    tables[filename] = rows
backlog = tables['APG_BACKLOG.csv']
gates = tables['APG_GATE_REGISTER.csv']
assert len(backlog) == 54 and len({r['task_id'] for r in backlog}) == 54
assert len(gates) == 10 and len({r['gate_id'] for r in gates}) == 10
by_gate = {r['gate_id']: r for r in gates}
for row in backlog:
    assert row['task_id'] in by_gate[row['gate_id']]['task_ids']
gate = by_gate['APG-01']
assert gate['gate_status'] == 'IN_PROGRESS'
assert gate['test_status'] == 'NOT_RUN'
assert 'NOT_RECORDED for the gate' in gate['founder_acceptance_status']
assert gate['release_authorization_status'] == 'NOT_RECORDED'

check = subprocess.run(['git', '-C', str(SRC), '-c', 'core.whitespace=cr-at-eol', 'diff', '--check', OLD, HEAD, '--', '.', ':!docs/admin_portal/reviews'], capture_output=True, text=True)
assert check.returncode == 0, check.stdout + check.stderr
(ROOT / 'evidence/validation/corrections.diff').write_bytes(git('diff', '--unified=1', OLD, HEAD, '--', *expected))
result = {
    'head': HEAD, 'head_tree': git('rev-parse', 'HEAD^{tree}').decode().strip(),
    'previous_reviewed_head': OLD, 'base': BASE,
    'runtime_diff_against_base_empty': True, 'source_clean': True,
    'changed_maintained_files': maintained,
    'new_stored_rework_pack': new_pack_check, 'prior_packs': prior_packs,
    'build_evidence_manifest': build,
    'decision_log_only_exact_r48202_replacement': True,
    'backlog_unchanged_rows_columns': [len(backlog), len(backlog[0])],
    'gate_register_unchanged_rows_columns': [len(gates), len(gates[0])],
    'csv_bom_crlf_and_membership_preserved': True,
    'apg01_gate_and_release_not_closed': True,
    'authored_delta_whitespace_clean': True,
}
(ROOT / 'evidence/validation/integrity.json').write_text(json.dumps(result, indent=2) + '\n')
print(json.dumps(result, indent=2))
