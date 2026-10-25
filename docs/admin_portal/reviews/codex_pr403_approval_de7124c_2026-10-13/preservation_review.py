"""Read-only preservation checks for PR403. No tests, connections or repository writes."""
from pathlib import Path
import hashlib
import json
import re
import subprocess
import zipfile

ROOT = Path('/Users/rianray/EquineSync-V5/.claude/worktrees/admin-apg00')
BASE = '6a5c336b8159aa18b2423ce87c7a3f7486c72196'
HEAD = 'de7124c54b4c968863e46661467e4edadaae3783'
APPROVED = 'e21aed4713e487fb20984214952c57a6521f4f62'
PREFIX = 'docs/admin_portal'
NEW_PACK = ROOT / PREFIX / 'reviews/codex_pr402_7d125f6_2026-10-13'
ZIP = Path('/Users/rianray/Documents/Codex/2026-10-13/hel/outputs/EquineSync_PR402_Codex_Review_7d125f6_Pack_2026-10-13.zip')

def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)

def sha(data):
    return hashlib.sha256(data).hexdigest()

assert git('rev-parse', 'HEAD').decode().strip() == HEAD
runtime_delta = git('diff', '--name-only', APPROVED, HEAD, '--', 'backend', 'frontend').decode().splitlines()
assert runtime_delta == [], runtime_delta
manifests = []
for p in sorted((ROOT / PREFIX / 'evidence/P01-A').glob('P01-A_STAGING_MANIFEST_*.json')):
    rel = p.relative_to(ROOT).as_posix()
    assert p.read_bytes() == git('show', f'{BASE}:{rel}')
    manifests.append({'file': rel, 'sha256': sha(p.read_bytes()), 'unchanged_from_base': True})
assert len(manifests) == 3

all_sums = []
for checksum in sorted((ROOT / PREFIX).rglob('SHA256SUMS.txt')):
    entries = []
    for line in checksum.read_text().splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r'([0-9a-f]{64})\s+\*?(.+)', line)
        assert match, (str(checksum), line)
        expected, rel = match.groups()
        target = checksum.parent / rel
        got = sha(target.read_bytes())
        assert got == expected, str(target)
        entries.append({'file': rel, 'sha256': got})
    all_sums.append({'manifest': checksum.relative_to(ROOT).as_posix(), 'verified_entries': len(entries), 'entries': entries})

prior_files = git('ls-tree', '-r', '--name-only', BASE, '--', PREFIX + '/pack_2026-10-13', PREFIX + '/reviews', PREFIX + '/evidence/P01-A/session_helpers').decode().splitlines()
for rel in prior_files:
    assert (ROOT / rel).read_bytes() == git('show', f'{BASE}:{rel}'), rel

zip_entries = []
with zipfile.ZipFile(ZIP) as z:
    assert z.testzip() is None
    names = [n for n in z.namelist() if not n.endswith('/')]
    actual_names = [p.relative_to(NEW_PACK).as_posix() for p in NEW_PACK.rglob('*') if p.is_file()]
    assert sorted(names) == sorted(actual_names)
    for name in names:
        payload = z.read(name)
        assert payload == (NEW_PACK / name).read_bytes(), name
        zip_entries.append({'file': name, 'sha256': sha(payload), 'same_as_original_zip_member': True})
for name in ('EquineSync_PR402_Codex_Review_7d125f6_2026-10-13.md', 'Claude_Code_PR402_7d125f6_Records_Followup_2026-10-13.md', 'EquineSync_PR402_Codex_Review_7d125f6_Evidence_2026-10-13.json'):
    assert (NEW_PACK / name).read_bytes() == (ZIP.parent / name).read_bytes(), name

report = {
    'reviewed_head': HEAD, 'base': BASE,
    'scope': 'Offline file hashes, Git snapshots, ZIP membership and source reading only; no tests or remote calls.',
    'runtime_and_tests_changed_since_approved_e21aed4': runtime_delta,
    'staging_manifests': manifests,
    'checksum_manifests': all_sums,
    'checksum_manifest_count': len(all_sums),
    'checksum_entry_count': sum(x['verified_entries'] for x in all_sums),
    'preexisting_pack_review_helper_files_unchanged_from_base': len(prior_files),
    'new_pack_zip': str(ZIP), 'new_pack_zip_sha256': sha(ZIP.read_bytes()),
    'new_pack_members': zip_entries, 'new_pack_member_count': len(zip_entries),
    'new_pack_membership_exact': True,
    'N-E02': {'status': 'resolved', 'evidence': 'P01-A_STAGING_SPECIMENS_2026-10-13.md:20-21 explicitly states underlying 401 cause not established. Earlier vault-item use against financial-assurance staging is grounded in backend/scripts/stead_gate_d_capture.py:14,158.'},
    'N-E03': {'status': 'resolved', 'evidence': 'P01-A_STAGING_SPECIMENS_2026-10-13.md:13-14 distinguishes the capture launcher, provisioning/audit/bootstrap helpers, read-only Render lookup and superseded log helper; source at 7d125f6 unchanged and not executed; archiving expressly is not reuse approval.'},
    'findings_in_assigned_scope': [],
}
out = Path(__file__).with_suffix('.json')
out.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({k: report[k] for k in ('reviewed_head', 'runtime_and_tests_changed_since_approved_e21aed4', 'checksum_manifest_count', 'checksum_entry_count', 'preexisting_pack_review_helper_files_unchanged_from_base', 'new_pack_member_count', 'new_pack_membership_exact', 'N-E02', 'N-E03', 'findings_in_assigned_scope')}, indent=2))
