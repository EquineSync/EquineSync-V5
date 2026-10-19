"""Read-only PR457 delta verification against locally available Git objects/artifacts."""
from pathlib import Path
import ast, csv, hashlib, io, json, subprocess, zipfile
from collections import Counter

REPO=Path('/Users/rianray/EquineSync-V5')
ROOT=Path('/tmp/equinesync-pr457-78c3ab7')
SOURCE=ROOT/'source'
EVIDENCE=ROOT/'review_pack/evidence'
OUTPUTS=Path('/Users/rianray/Documents/Codex/2026-10-13/hel/outputs')
OLD='1d31fa204f4ee5bdcb780a8c67119ce517cf725c'
OLD_BASE='f1490cfae604912636d7c4ea3e43b6d68e1c1deb'
HEAD='78c3ab7c9a4469dfb5cd435398ac30fe1ef74f04'
BASE='f9d2eff26ee2c2f9bae75912f20705c0582264cb'
FIRST='9d0ed71f8b35bf6481a5f547d878b7ab3a0fa831'
def git(*a):return subprocess.check_output(['git',*a],cwd=REPO)
def sha(b):return hashlib.sha256(b).hexdigest()
def patch_id(b):return subprocess.check_output(['git','patch-id','--stable'],input=b).decode().split()[0]
def csv_bytes(b,key):return {r[key]:r for r in csv.DictReader(io.StringIO(b.decode('utf-8-sig')))}
report={}
assert git('rev-parse',HEAD+'^').decode().strip()==FIRST
assert git('rev-parse',FIRST+'^').decode().strip()==BASE
main_paths=set(git('diff','--name-only',OLD_BASE,BASE).decode().splitlines())
pr_paths=set(git('diff','--name-only',BASE,HEAD).decode().splitlines())
assert not main_paths & pr_paths
assert all(p.startswith('docs/admin_portal/') for p in pr_paths)
assert git('diff',BASE,HEAD,'--','backend','frontend')==b''
assert patch_id(git('diff',OLD_BASE,OLD))==patch_id(git('diff',BASE,FIRST))
assert git('diff',OLD,FIRST,'--','docs/admin_portal')==b''
report['identity']={'head':HEAD,'base':BASE,'parent':FIRST,'tree':git('rev-parse',HEAD+'^{tree}').decode().strip(),'first_commit_matches_prior_review_patch_id':patch_id(git('diff',OLD_BASE,OLD)),'first_commit_admin_records_identical_to_prior_head':True,'main_new_paths':sorted(main_paths),'pr_paths':sorted(pr_paths),'overlap':[],'records_only':True}
report['packs']={}
for label,rel,resident,zipname,expected in [
 ('decisions','decisions/founder_decisions_2026-10-18','/tmp/equinesync-founder-decisions-20261018/approved_packet','EquineSync_Founder_Decisions_Approved_Pack_2026-10-18.zip',9),
 ('pr420_approval','reviews/codex_pr420_approval_8cb55cd_2026-10-18','/tmp/equinesync-pr420-8cb55cd/review_pack','EquineSync_PR420_Codex_Approval_8cb55cd_2026-10-18.zip',32),
 ('pr457_rework','reviews/codex_pr457_rework_1d31fa2_2026-10-19','/tmp/equinesync-pr457-1d31fa2/review_pack','EquineSync_PR457_Codex_Review_1d31fa2_2026-10-19.zip',16),
]:
 p=SOURCE/'docs/admin_portal'/rel
 files={f.relative_to(p).as_posix():sha(f.read_bytes()) for f in p.rglob('*') if f.is_file()}
 sums={}
 for l in (p/'SHA256SUMS').read_text().splitlines():
  h,n=l.split(None,1);n=n.lstrip('* ').strip();sums[n]=h;assert files[n]==h
 assert len(sums)==expected and set(files)==set(sums)|{'SHA256SUMS'}
 q=Path(resident);assert files=={f.relative_to(q).as_posix():sha(f.read_bytes()) for f in q.rglob('*') if f.is_file()}
 with zipfile.ZipFile(OUTPUTS/zipname) as z:
  assert z.testzip() is None
  assert files=={n:sha(z.read(n)) for n in z.namelist() if not n.endswith('/')}
 if label!='pr457_rework':assert git('diff',OLD,HEAD,'--','docs/admin_portal/'+rel)==b''
 report['packs'][label]={'checksums':expected,'members':len(files),'manifest_valid':True,'resident_identical':True,'zip_identical':True}
p=SOURCE/'docs/admin_portal'
b=csv_bytes((p/'APG_BACKLOG.csv').read_bytes(),'task_id');g=csv_bytes((p/'APG_GATE_REGISTER.csv').read_bytes(),'gate_id')
old_g=csv_bytes(git('show',OLD+':docs/admin_portal/APG_GATE_REGISTER.csv'),'gate_id')
assert len(b)==54
membership=Counter((gid,tid) for gid,row in g.items() for tid in row['task_ids'].split(';'))
assert set(membership)=={(r['gate_id'],tid) for tid,r in b.items()}
assert all(n==1 for n in membership.values())
gate_changes={}
for gid,row in g.items():
 cols=[k for k,v in row.items() if v!=old_g[gid][k]]
 if cols:gate_changes[gid]=cols
assert set(gate_changes)=={'APG-03','APG-06'}
assert all(set(cols)=={'task_ids','required_deliverables'} for cols in gate_changes.values())
report['R-457-01']={'result':'RESOLVED','backlog_tasks':54,'all_listed_once_in_assigned_gate':True,'gate_changed_columns':gate_changes,'gate_states_review_acceptance_release_cells_unchanged':True}
repro=subprocess.run(['python3','/tmp/equinesync-pr457-1d31fa2/review_pack/verify_gate_membership.py',str(SOURCE)],capture_output=True,text=True)
assert repro.returncode==0
report['prior_failing_reproducer']={'exit_code':repro.returncode,'result':json.loads(repro.stdout)}
assert (p/'APG_BACKLOG.csv').read_bytes().count(b'\n')==(p/'APG_BACKLOG.csv').read_bytes().count(b'\r\n')
assert (p/'APG_GATE_REGISTER.csv').read_bytes().count(b'\n')==(p/'APG_GATE_REGISTER.csv').read_bytes().count(b'\r\n')
w=subprocess.run(['git','-c','core.whitespace=cr-at-eol','diff','--check',BASE,HEAD,'--','.',':!docs/admin_portal/reviews'],cwd=REPO,capture_output=True,text=True)
assert w.returncode==0
report['whitespace']={'authored_exit_code':0,'csv_crlf_preserved':True}
log=(p/'APG_DECISION_LOG.md').read_text();prev=git('show',OLD+':docs/admin_portal/APG_DECISION_LOG.md').decode()
for d in ['D-01','D-01b','D-01c','D-02','D-03','D-04','D-05','D-06','D-08','D-08a','D-09']:
 prefix=f'| **{d} '
 assert next(l for l in log.splitlines() if l.startswith(prefix))==next(l for l in prev.splitlines() if l.startswith(prefix)),d
assert 'preferring a new linked grant to rewriting the revocation' in log
assert 'new linked grant preferred to rewriting the revocation' in b['ADM-053']['acceptance_criteria']
report['policy_preservation']={'accepted_rows_unchanged_except_D14_preference_clarification':True,'D09_remains_partial':True,'D14_preference_restored_in_log_and_backlog':True}
sets={}
for n in ast.parse((SOURCE/'backend/core/audit_policy.py').read_text()).body:
 name=n.target.id if isinstance(n,ast.AnnAssign) and isinstance(n.target,ast.Name) else n.targets[0].id if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) else None
 if name in ['UNRESOLVED','OUTSIDE_P01E_ROUTERS']:sets[name]=set(ast.literal_eval(n.value.args[0]))
dec=p/'decisions/founder_decisions_2026-10-18'
rows=list(csv.DictReader((dec/'audit_route_classifications_approved.csv').open()));outside=list(csv.DictReader((dec/'outside_p01e_followups.csv').open()))
assert {(r['method'],r['path']) for r in rows}==sets['UNRESOLVED']
assert {(r['method'],r['path']) for r in outside}==sets['OUTSIDE_P01E_ROUTERS']
counts=dict(Counter(r['approved_audit_class'] for r in rows));assert counts=={'ROUTINE_READ':3,'FAIL_CLOSED_READ':45,'FAIL_CLOSED_ACTION':29}
report['route_inventory']={'77_exact_membership':True,'outside_5_exact_membership':True,'class_counts':counts}
(EVIDENCE/'delta_verification.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='identity'},indent=2))
print('Identity PASS:',len(main_paths),'new main paths;',len(pr_paths),'PR paths; no overlap.')
