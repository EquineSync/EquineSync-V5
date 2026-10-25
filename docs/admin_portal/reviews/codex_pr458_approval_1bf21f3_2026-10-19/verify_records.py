#!/usr/bin/env python3
"""Read-only verification of PR458 immutable Git records and stored artifacts."""
import csv
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

REPO = Path('/Users/rianray/EquineSync-V5')
HEAD = '1bf21f315d3119eee8a512bfa3a4b1b59ff371d0'
BASE = 'f2e898ffd6ba99a8ef45273b8f9bcc2cf5a8e6a0'
PACK = Path(__file__).resolve().parent
SOURCE = PACK.parent / 'source'

def git(*args):
    return subprocess.check_output(['git', '-C', str(REPO), *args])

def content(ref, path):
    return git('show', ref + ':' + path)

def rows(ref, path):
    return list(csv.DictReader(io.StringIO(content(ref, path).decode('utf-8-sig'))))

def checksums(folder):
    entries = []
    for line in (folder / 'SHA256SUMS').read_text().splitlines():
        expected, name = line.split(None, 1)
        name = name.lstrip('*')
        actual = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        assert actual == expected, name
        entries.append(name)
    return len(entries)

changed = git('diff', '--name-only', BASE, HEAD).decode().splitlines()
assert len(changed) == 25
assert all(p.startswith('docs/') for p in changed)
assert not git('diff', BASE, HEAD, '--', 'backend', 'frontend')
assert git('rev-parse', BASE + '^{tree}') == git('rev-parse', '78c3ab7^{tree}')
assert not git('diff', BASE, HEAD, '--', 'docs/admin_portal/APG_GATE_REGISTER.csv')
assert not git('diff', BASE, HEAD, '--', 'docs/admin_portal/decisions/founder_decisions_2026-10-18')

path = 'docs/admin_portal/APG_BACKLOG.csv'
before = rows(BASE, path)
after = rows(HEAD, path)
key = 'task_id'
assert len(before) == len(after) == 54
assert len({r[key] for r in after}) == 54
old = {r[key]: r for r in before}
delta = {r[key]: {k: {'before': old[r[key]][k], 'after': v}
                 for k, v in r.items() if old[r[key]][k] != v}
         for r in after if r != old[r[key]]}
assert set(delta) == {'ADM-005', 'ADM-021'}
(PACK / 'evidence/backlog_cell_delta.json').write_text(json.dumps(delta, indent=2) + '\n')
assert set(delta['ADM-005']) == {'status'}
assert set(delta['ADM-021']) == {'status'}
raw = content(HEAD, path)
assert raw.count(b'\r\n') == raw.count(b'\n')
gates = rows(HEAD, 'docs/admin_portal/APG_GATE_REGISTER.csv')
gate_lookup = {g['gate_id']: set(g['task_ids'].split(';')) for g in gates}
for row in after:
    assert row[key] in gate_lookup[row['gate_id']], row[key]

stored = SOURCE / 'docs/admin_portal/reviews/codex_pr457_approval_78c3ab7_2026-10-19'
count = checksums(stored)
resident = Path('/tmp/equinesync-pr457-78c3ab7/review_pack')
relative = {str(p.relative_to(stored)) for p in stored.rglob('*') if p.is_file()}
assert relative == {str(p.relative_to(resident)) for p in resident.rglob('*') if p.is_file()}
assert all((stored / p).read_bytes() == (resident / p).read_bytes() for p in relative)
zpath = Path('/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/EquineSync_PR457_Codex_Approval_78c3ab7_2026-10-19.zip')
zip_dataless = 'dataless' in subprocess.check_output(['ls', '-lO', str(zpath)], text=True)
if not zip_dataless:
    with zipfile.ZipFile(zpath) as z:
        assert z.testzip() is None
        members = {n for n in z.namelist() if not n.endswith('/')}
        assert members == relative
        assert all(z.read(p) == (stored / p).read_bytes() for p in members)
old_decisions = checksums(SOURCE / 'docs/admin_portal/decisions/founder_decisions_2026-10-18')

quote = 'Urgent requests outside coverage hours: respond within 2 hours of 8am, and non-urgent during the following business day.'
for p in ['docs/PILOT_SUPPORT_RUNBOOK.md', 'docs/admin_portal/APG_DECISION_LOG.md']:
    assert quote in content(HEAD, p).decode(), p
assert 'recorded verbatim in D-09' in next(r['status'] for r in after if r[key] == 'ADM-021')
for p in changed:
    if '/reviews/' not in p:
        assert not any(line.startswith(('<<<<<<< ', '=======', '>>>>>>> '))
                       for line in content(HEAD, p).decode().splitlines()), p
whitespace = subprocess.run(['git', '-C', str(REPO), '-c', 'core.whitespace=cr-at-eol',
                            'diff', '--check', BASE, HEAD, '--', '.',
                            ':!docs/admin_portal/reviews'], capture_output=True, text=True)
assert whitespace.returncode == 0, whitespace.stdout

result = {'head': HEAD, 'base': BASE, 'changed_files': len(changed),
          'authored_files': sum('/reviews/' not in p for p in changed),
          'runtime_diff_empty': True, 'prior_merge_tree_equal': True,
          'backlog_rows': len(after), 'gate_membership_valid': True,
          'backlog_delta_cells': {k: sorted(v) for k, v in delta.items()},
          'backlog_crlf_preserved': True, 'gate_register_unchanged': True,
          'previous_decisions_unchanged': True, 'decision_pack_checksums': old_decisions,
          'stored_approval_checksums': count, 'stored_approval_members': len(relative),
          'resident_pack_byte_identical': True,
          'delivered_zip_status': 'iCloud dataless placeholder; byte comparison not completed' if zip_dataless else 'all members byte identical',
          'out_of_hours_quote_exact_in_decision_log_and_runbook': True,
          'backlog_paraphrases_rule_and_references_verbatim_decision': True,
          'authored_whitespace_clean': True, 'authored_conflict_markers_absent': True}
(PACK / 'evidence/records_verification.json').write_text(json.dumps(result, indent=2) + '\n')
print(json.dumps(result, indent=2))
