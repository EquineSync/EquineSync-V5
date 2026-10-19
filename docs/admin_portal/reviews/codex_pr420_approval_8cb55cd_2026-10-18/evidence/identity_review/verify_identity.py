#!/usr/bin/env python3
"""Read immutable Git blobs only; write evidence beside this script."""
import csv
import hashlib
import io
import json
import pathlib
import subprocess
import tempfile

REPO = pathlib.Path('/Users/rianray/EquineSync-V5')
OUT = pathlib.Path(__file__).resolve().parent
HEAD = '8cb55cd4e5708449669a081ec59c133d6befb643'
BASE = 'd93b6448bfac8cf84a5bf74ae2d78936a88944ed'
OLD_HEAD = 'b13a08bd6c34b803526f643dd299df1834448031'
OLD_BASE = 'd9b00bf39f48f499bfff5544c597d6c385a0a635'
PREVIEW = '579e110e015277c6a331cf63eee64c9bea78d110'
PREVIEW_BASE = 'a0753e50aa55ce61189acbab765622e96511e2c8'
OVERLAP = 'backend/core/editor_commands.py'

def git(*args, input=None):
    return subprocess.check_output(['git', '-C', str(REPO), *args], input=input)

def names(a, b):
    return set(git('diff', '--name-only', '-z', a, b).decode().strip('\0').split('\0')) - {''}

def tree(ref):
    entries = {}
    for record in git('ls-tree', '-r', '-z', '--full-tree', ref).split(b'\0'):
        if not record:
            continue
        meta, path = record.split(b'\t', 1)
        entries[path.decode()] = meta.decode()
    return entries

def blob(ref, path):
    return git('show', f'{ref}:{path}')

def patch_id(a, b, exclude=()):
    patch = git('diff', a, b, '--', '.', *[f':(exclude){p}' for p in exclude])
    return git('patch-id', '--stable', input=patch).decode().split()[0]

maps = {ref: tree(ref) for ref in (HEAD, BASE, OLD_HEAD, OLD_BASE, PREVIEW, PREVIEW_BASE)}
branch_paths = names(OLD_BASE, OLD_HEAD)
main_paths = names(OLD_BASE, BASE)
new_branch_paths = names(BASE, HEAD)
overlaps = branch_paths & main_paths
assert overlaps == {OVERLAP}, overlaps
assert branch_paths == new_branch_paths
nonoverlap_branch = sorted(branch_paths - overlaps)
nonoverlap_main = sorted(main_paths - overlaps)
assert all(maps[HEAD].get(p) == maps[OLD_HEAD].get(p) for p in nonoverlap_branch)
assert all(maps[HEAD].get(p) == maps[BASE].get(p) for p in nonoverlap_main)
whole_tree_expected = dict(maps[BASE])
for p in branch_paths - overlaps:
    if p in maps[OLD_HEAD]:
        whole_tree_expected[p] = maps[OLD_HEAD][p]
    else:
        whole_tree_expected.pop(p, None)
whole_tree_expected[OVERLAP] = maps[HEAD][OVERLAP]
assert whole_tree_expected == maps[HEAD]
with tempfile.TemporaryDirectory(prefix='pr420-identity-') as tmp:
    paths = [pathlib.Path(tmp) / n for n in ('old_head', 'old_base', 'new_base')]
    for p, ref in zip(paths, (OLD_HEAD, OLD_BASE, BASE)):
        p.write_bytes(blob(ref, OVERLAP))
    result = subprocess.run(['git', 'merge-file', '-p', *map(str, paths)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()
    assert result.stdout == blob(HEAD, OVERLAP)
    merge_hash = hashlib.sha256(result.stdout).hexdigest()

docs_tree = git('rev-parse', f'{HEAD}:docs/admin_portal').decode().strip()
old_docs_tree = git('rev-parse', f'{OLD_HEAD}:docs/admin_portal').decode().strip()
assert docs_tree == old_docs_tree
preview_delta = names(PREVIEW, HEAD)
preview_main_delta = names(PREVIEW_BASE, BASE)
assert preview_delta == preview_main_delta
assert all(maps[HEAD].get(p) == maps[BASE].get(p) for p in preview_delta - {OVERLAP})
assert patch_id(OLD_BASE, OLD_HEAD, (OVERLAP,)) == patch_id(BASE, HEAD, (OVERLAP,))
assert patch_id(PREVIEW_BASE, BASE, (OVERLAP,)) == patch_id(PREVIEW, HEAD, (OVERLAP,))

checks = subprocess.run(['git', '-C', str(REPO), '-c', 'core.whitespace=cr-at-eol', 'diff', '--check', BASE, HEAD, '--', '.', ':(exclude)docs/admin_portal/reviews'], capture_output=True, text=True)
assert checks.returncode == 0, checks.stdout + checks.stderr

pack_results = []
for manifest in sorted(p for p in branch_paths if p.startswith('docs/admin_portal/reviews/') and p.endswith('/SHA256SUMS')):
    parent = str(pathlib.PurePosixPath(manifest).parent)
    records = []
    for line in blob(HEAD, manifest).decode().splitlines():
        if not line.strip():
            continue
        expected, relative = line.split(maxsplit=1)
        relative = relative.lstrip('*')
        actual = hashlib.sha256(blob(HEAD, f'{parent}/{relative}')).hexdigest()
        assert expected == actual, (manifest, relative)
        records.append(relative)
    pack_results.append({'path': parent, 'verified_members': len(records), 'all_match': True})

backlog_path = 'docs/admin_portal/APG_BACKLOG.csv'
old_rows = list(csv.DictReader(io.StringIO(blob(BASE, backlog_path).decode())))
new_rows = list(csv.DictReader(io.StringIO(blob(HEAD, backlog_path).decode())))
assert len(old_rows) == len(new_rows)
assert list(old_rows[0]) == list(new_rows[0])
backlog_changes = []
for before, after in zip(old_rows, new_rows):
    changed = {key: {'before': before[key], 'after': after[key]} for key in before if before[key] != after[key]}
    if changed:
        backlog_changes.append({'task_id': next(iter(after.values())), 'cells': changed})
assert len(backlog_changes) == 1 and backlog_changes[0]['task_id'] == 'ADM-005'
for path in ('docs/admin_portal/APG_DECISION_LOG.md', 'docs/admin_portal/APG_GATE_REGISTER.csv'):
    assert blob(BASE, path) == blob(HEAD, path)

summary = {
    'head': HEAD, 'base': BASE, 'prior_head': OLD_HEAD, 'prior_base': OLD_BASE,
    'head_tree': git('rev-parse', f'{HEAD}^{{tree}}').decode().strip(),
    'merge_base': git('merge-base', BASE, HEAD).decode().strip(),
    'commits_on_base': git('log', '--format=%H %s', f'{BASE}..{HEAD}').decode().splitlines(),
    'branch_paths': len(branch_paths), 'new_main_paths': len(main_paths),
    'authored_overlaps': sorted(overlaps),
    'nonoverlap_branch_blobs_preserved': len(nonoverlap_branch),
    'nonoverlap_main_blobs_preserved': len(nonoverlap_main),
    'whole_tree_explained_by_base_plus_original_patch_except_verified_overlap': True,
    'merge_file_overlap_exit': result.returncode, 'merge_file_overlap_equals_head': True,
    'overlap_sha256': merge_hash,
    'branch_patch_id_excluding_overlap': patch_id(BASE, HEAD, (OVERLAP,)),
    'docs_admin_portal_tree': docs_tree, 'docs_subtree_equals_prior_head': True,
    'preview_tree': PREVIEW, 'preview_base': PREVIEW_BASE,
    'preview_delta_paths_count': len(preview_delta),
    'preview_delta_paths_equal_new_main_delta_paths': True,
    'preview_delta_nonoverlap_blobs_equal_new_main': True,
    'preview_delta_patch_id_excluding_overlap': patch_id(PREVIEW, HEAD, (OVERLAP,)),
    'authored_whitespace_exit': checks.returncode,
    'packs': pack_results,
    'backlog_rows': len(new_rows),
    'backlog_changed_rows': [r['task_id'] for r in backlog_changes],
    'backlog_changed_columns': list(backlog_changes[0]['cells']),
    'decision_and_gate_register_byte_identical_to_base': True,
    'test_evidence': 'No application tests run by this identity reviewer.',
}
assert summary['merge_base'] == BASE
(OUT / 'source_identity.json').write_text(json.dumps(summary, indent=2) + '\n')
(OUT / 'changed_paths.json').write_text(json.dumps({'branch': sorted(branch_paths), 'new_main': sorted(main_paths), 'preview_delta': sorted(preview_delta)}, indent=2) + '\n')
(OUT / 'backlog_cell_diff.json').write_text(json.dumps(backlog_changes, indent=2) + '\n')
(OUT / 'editor_overlap_main.patch').write_bytes(git('diff', OLD_BASE, BASE, '--', OVERLAP))
(OUT / 'editor_overlap_branch.patch').write_bytes(git('diff', BASE, HEAD, '--', OVERLAP))
print(json.dumps(summary, indent=2))
