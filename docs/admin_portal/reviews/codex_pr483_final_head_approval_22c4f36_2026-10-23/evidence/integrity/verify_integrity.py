from pathlib import Path
import subprocess,json,hashlib,difflib
root=Path('/private/tmp/equinesync-pr483-22c4f36/source')
old='58e73c2f447bdbd9ed3e58269ffcec0c2d74b72e'
head='22c4f36e63e34788466f0fa8911b20c453465abf'
merge='a8b8e26'
out=Path(__file__).resolve().parent

def git(*args): return subprocess.check_output(['git',*args],cwd=root).decode()
def files(a,b,*paths): return git('diff','--name-only',a,b,'--',*paths).splitlines()
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
assert git('rev-parse','HEAD').strip()==head
merge_tree=git('rev-parse',merge+'^{tree}').strip()
assert merge_tree.startswith('cba8663'),merge_tree
expected=git('merge-tree','--write-tree',old,'d741fb2').strip()
assert expected==merge_tree,(expected,merge_tree)
pack_rel='docs/admin_portal/reviews/codex_pr483_approval_58e73c2_2026-10-22/'
pack=root/pack_rel
resident=Path('/private/tmp/equinesync-pr483-58e73c2/review_pack')
pack_files=sorted(str(p.relative_to(pack)) for p in pack.rglob('*') if p.is_file())
resident_files=sorted(str(p.relative_to(resident)) for p in resident.rglob('*') if p.is_file())
assert len(pack_files)==17 and pack_files==resident_files
sums={}
for line in (pack/'SHA256SUMS').read_text().splitlines():
    h,p=line.split(None,1);p=p.lstrip('* ')
    assert sha(pack/p)==h,(p,'checksum')
    sums[p]=h
assert len(sums)==16
assert all((pack/f).read_bytes()==(resident/f).read_bytes() for f in pack_files)
authored=['docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md','docs/admin_portal/HANDOFF.md']
final_delta=files(merge,head)
assert set(final_delta)==set(authored+[pack_rel+f for f in pack_files]),final_delta
old_delta=files(old,head)
inherited=['backend/core/recovery_care_editors.py','backend/tests/conftest.py','backend/tests/test_care_authority_contract.py','backend/tests/test_dunning_test_environment.py']
assert set(old_delta)==set(final_delta+inherited)
pinned=['docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv','backend/tests/test_permission_matrix_records.py','docs/admin_portal/APG_DECISION_LOG.md','docs/admin_portal/decisions','docs/admin_portal/APG_BACKLOG.csv','docs/admin_portal/APG_GATE_REGISTER.csv']
assert not files(old,head,*pinned)
assert set(files(old,head,'docs/admin_portal/reviews'))=={pack_rel+f for f in pack_files}
md_rel=authored[0]
md=(root/md_rel).read_text();old_md=git('show',old+':'+md_rel)
assert md.split('## What P01-H must change')[0]==old_md.split('## What P01-H must change')[0]
assert md.split('The tests APG-00 named')[1]==old_md.split('The tests APG-00 named')[1]
section=md.split('## What P01-H must change')[1].split('The tests APG-00 named')[0]
rows=[x for x in section.splitlines() if x.startswith('|')][2:]
counts=[int(x.strip().split('|')[-2].strip()) for x in rows]
assert sum(counts[:-1])==61 and counts[-1]==2,(counts,sum(counts))
old_handoff=git('show',old+':docs/admin_portal/HANDOFF.md')
handoff=(root/authored[1]).read_text()
changed=[i for i,(a,b) in enumerate(zip(old_handoff.splitlines(),handoff.splitlines()),1) if a!=b]
assert len(old_handoff.splitlines())==len(handoff.splitlines()) and changed==[5],changed
ops=[]
a=old_handoff.splitlines()[4];b=handoff.splitlines()[4]
for tag,i1,i2,j1,j2 in difflib.SequenceMatcher(None,a,b,autojunk=False).get_opcodes():
 if tag!='equal': ops.append({'tag':tag,'old':a[i1:i2],'new':b[j1:j2]})
whitespace=subprocess.run(['git','-c','core.whitespace=cr-at-eol','diff','--check',merge,head,'--','.',':!docs/admin_portal/reviews'],cwd=root,text=True,capture_output=True)
assert whitespace.returncode==0,whitespace.stdout+whitespace.stderr
inherited_whitespace=subprocess.run(['git','-c','core.whitespace=cr-at-eol','diff','--check',old,head,'--',*inherited],cwd=root,text=True,capture_output=True)
report={'head':head,'head_tree':git('rev-parse','HEAD^{tree}').strip(),'bare_merge_commit':git('rev-parse',merge).strip(),'bare_merge_tree':merge_tree,'independent_merge_tree':expected,'preview_tree_matches':True,'final_commit_changed_files':final_delta,'inherited_main_files':inherited,'approval_pack_member_count':len(pack_files),'approval_pack_checksums_verified':len(sums),'approval_pack_equals_resident':True,'unchanged_pinned_paths':pinned,'earlier_archives_unchanged':True,'matrix_rules_findings_unchanged':True,'matrix_table_role_gate_counts':counts[:-1],'role_gate_total':sum(counts[:-1]),'scope_update_count':counts[-1],'handoff_changed_lines':changed,'handoff_textual_delta':ops,'authored_whitespace_returncode':0,'inherited_main_whitespace':inherited_whitespace.stdout.strip(),'limitations':'No runtime integration, staging, provider or production tests. Shared conftest excluded from isolated doc/invariant tests.'}
(out/'integrity.json').write_text(json.dumps(report,indent=2)+'\n')
(out/'authored_delta.diff').write_text(git('diff','--unified=0',old,head,'--',*authored))
print(json.dumps({k:v for k,v in report.items() if k not in ('final_commit_changed_files','handoff_textual_delta','unchanged_pinned_paths')},indent=2))
