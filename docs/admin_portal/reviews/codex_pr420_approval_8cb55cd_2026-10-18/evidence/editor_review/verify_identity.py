"""Read-only immutable Git-object identity checks for the PR420 editor overlap."""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

REPO = Path('/Users/rianray/EquineSync-V5')
OUT = Path(__file__).resolve().parent
OLD_BASE = 'd9b00bf39f48f499bfff5544c597d6c385a0a635'
OLD_HEAD = 'b13a08bd6c34b803526f643dd299df1834448031'
BASE = 'd93b6448bfac8cf84a5bf74ae2d78936a88944ed'
HEAD = '8cb55cd4e5708449669a081ec59c133d6befb643'
PREVIEW = '579e110e015277c6a331cf63eee64c9bea78d110'
FILE = 'backend/core/editor_commands.py'

def git(*args, input=None):
    return subprocess.check_output(['git', '-C', str(REPO), *args], input=input)

def names(base, head):
    return set(git('diff', '--name-only', base, head).decode().splitlines())

def patch_id(base, head):
    patch = git('diff', base, head, '--', FILE)
    return git('patch-id', '--stable', input=patch).decode().split()[0]

blobs = {key: git('show', f'{ref}:{FILE}') for key, ref in [
    ('old_base', OLD_BASE), ('old_head', OLD_HEAD), ('base', BASE), ('head', HEAD), ('preview', PREVIEW)]}
with tempfile.TemporaryDirectory(prefix='pr420-editor-merge-') as temporary:
    files = []
    for key in ('base', 'old_base', 'old_head'):
        path = Path(temporary, key + '.py')
        path.write_bytes(blobs[key])
        files.append(str(path))
    merged = subprocess.run(['git', 'merge-file', '-p', *files], capture_output=True)

prior_patch = patch_id(OLD_BASE, OLD_HEAD)
current_patch = patch_id(BASE, HEAD)
main_patch = patch_id(OLD_BASE, BASE)
replayed_main_patch = patch_id(OLD_HEAD, HEAD)
result = {
    'old_base': OLD_BASE, 'old_head': OLD_HEAD, 'base': BASE, 'head': HEAD,
    'head_tree': git('rev-parse', HEAD + '^{tree}').decode().strip(),
    'previously_tested_preview_tree': PREVIEW,
    'path': FILE,
    'merge_base': git('merge-base', BASE, HEAD).decode().strip(),
    'authored_overlaps_with_new_main': sorted(names(OLD_BASE, OLD_HEAD) & names(OLD_BASE, BASE)),
    'blob_sha256': {key: hashlib.sha256(value).hexdigest() for key, value in blobs.items()},
    'prior_pr_patch_id': prior_patch,
    'current_pr_patch_id': current_patch,
    'pr_patch_identical': prior_patch == current_patch,
    'main_patch_id': main_patch,
    'replayed_main_patch_id': replayed_main_patch,
    'main_patch_identical': main_patch == replayed_main_patch,
    'independent_merge_file_exit': merged.returncode,
    'independent_three_way_merge_equals_head': merged.stdout == blobs['head'],
    'old_head_equals_previous_preview_editor_blob': blobs['old_head'] == blobs['preview'],
    'application_tests_run_by_this_subreview': False,
}
assert result['merge_base'] == BASE
assert result['authored_overlaps_with_new_main'] == [FILE]
assert result['pr_patch_identical'] and result['main_patch_identical']
assert merged.returncode == 0 and result['independent_three_way_merge_equals_head']
assert result['old_head_equals_previous_preview_editor_blob']
(OUT / 'source_identity.json').write_text(json.dumps(result, indent=2) + '\n')
(OUT / 'pr_editor_delta.patch').write_bytes(git('diff', BASE, HEAD, '--', FILE))
(OUT / 'main_editor_delta.patch').write_bytes(git('diff', OLD_BASE, BASE, '--', FILE))
print(json.dumps(result, indent=2))
