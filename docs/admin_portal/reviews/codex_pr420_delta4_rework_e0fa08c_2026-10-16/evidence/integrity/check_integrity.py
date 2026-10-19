from pathlib import Path
import csv,io,json,hashlib,subprocess
ROOT=Path('/tmp/equinesync-pr420-e0fa08c'); OUT=ROOT/'evidence/integrity'
REPO=Path('/Users/rianray/EquineSync-V5'); HEAD='e0fa08c6a7e9abd6818849f9d2fae26c36cd2d2a'
def git(*args): return subprocess.check_output(['git','-C',str(REPO),*args])
def sha(x): return hashlib.sha256(x).hexdigest()
def write(n,x): (OUT/n).write_text(json.dumps(x,indent=2)+'\n')
def patchid(x): return subprocess.check_output(['git','patch-id','--stable'],input=x).decode().split()[0]
old=git('diff','--binary','5612d7e','839c318'); new=git('diff','--binary','799ad7e',HEAD)
old_prior=git('diff','--binary','5612d7e','8e12688'); new_prior=git('diff','--binary','799ad7e','3bdaec1')
front=git('diff','--name-only','799ad7e',HEAD,'--','frontend').decode().splitlines()
policy='backend/core/audit_policy.py'
write('rebase_and_scope.json',{'head':HEAD,'base':git('rev-parse','799ad7e').decode().strip(),'patch_id_old':patchid(old),'patch_id_new':patchid(new),'binary_patch_equal':old==new,'old_patch_sha256':sha(old),'new_patch_sha256':sha(new),'prior_rebase_patch_id_old':patchid(old_prior),'prior_rebase_patch_id_new':patchid(new_prior),'prior_binary_patch_equal':old_prior==new_prior,'frontend':[{'path':p,'equal_to_b7d1026':git('show',f'b7d1026:{p}')==git('show',f'{HEAD}:{p}'),'sha256':sha(git('show',f'{HEAD}:{p}'))} for p in front],'audit_policy_equal_b7d1026':git('show',f'b7d1026:{policy}')==git('show',f'{HEAD}:{policy}'),'base_changed_files':git('diff','--name-only','5612d7e','799ad7e').decode().splitlines(),'current_rebase_overlaps':sorted(set(git('diff','--name-only','799ad7e','fd0b28a').decode().splitlines()) & set(git('diff','--name-only','799ad7e',HEAD).decode().splitlines()))})
original=Path('/tmp/equinesync-pr420-8e12688/review_pack'); stored=ROOT/'source/docs/admin_portal/reviews/codex_pr420_delta3_rework_8e12688_2026-10-16'
def inventory(root): return {str(p.relative_to(root)):sha(p.read_bytes()) for p in root.rglob('*') if p.is_file()}
a=inventory(original);b=inventory(stored)
manifest=[]
for line in (stored/'SHA256SUMS').read_text().splitlines():
    digest,name=line.split('  ',1);manifest.append({'path':name,'matches':b.get(name)==digest})
write('pack_integrity.json',{'original_resident_path':str(original),'stored_path':str(stored),'comparison_limit':'Compared resident original review_pack and its delivery_verification.json; did not rehydrate output ZIP.','delivery_verification':json.loads(Path('/tmp/equinesync-pr420-8e12688/delivery_verification.json').read_text()),'manifest_count':len(manifest),'stored_files_count':len(b),'resident_original_files_count':len(a),'manifest_results':manifest,'manifest_bytes_identical':(stored/'SHA256SUMS').read_bytes()==(original/'SHA256SUMS').read_bytes(),'stored_extras_outside_manifest_and_manifest_file':sorted(set(b)-{i['path'] for i in manifest}-{'SHA256SUMS'}),'extra_vs_resident_original':sorted(set(b)-set(a)),'missing_vs_resident_original':sorted(set(a)-set(b)),'different_bytes':sorted(k for k in a.keys()&b.keys() if a[k]!=b[k]),'review_matches_resident_sent_markdown':(stored/'REVIEW.md').read_bytes()==Path('/tmp/equinesync-pr420-8e12688/REVIEW.md').read_bytes(),'all_original_files':a,'all_stored_files':b})
p='docs/admin_portal/APG_BACKLOG.csv'
ca=list(csv.DictReader(io.StringIO(git('show',f'3bdaec1:{p}').decode())));cb=list(csv.DictReader(io.StringIO(git('show',f'{HEAD}:{p}').decode())))
changes=[]
for i,(a,b) in enumerate(zip(ca,cb)):
    if a!=b: changes.append({'row_index':i,'identity':list(a.items())[:2],'changed_cells':{k:{'old':a.get(k),'new':b.get(k)} for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}})
write('backlog_cell_diff.json',{'old_row_count':len(ca),'new_row_count':len(cb),'headers_equal':list(ca[0])==list(cb[0]),'changes':changes,'old_crlf':git('show',f'3bdaec1:{p}').count(b'\r\n'),'new_crlf':git('show',f'{HEAD}:{p}').count(b'\r\n')})
pack_result=json.loads((OUT/'pack_integrity.json').read_text())
print(json.dumps({'rebase_patch_ids':(patchid(old),patchid(new)),'frontend_files':front,'pack':{'manifest_count':pack_result['manifest_count'],'stored_count':pack_result['stored_files_count'],'original_count':pack_result['resident_original_files_count'],'mismatched':sum(not x['matches'] for x in pack_result['manifest_results']),'extras':pack_result['stored_extras_outside_manifest_and_manifest_file']},'csv_changed_rows':len(changes)},indent=2))
