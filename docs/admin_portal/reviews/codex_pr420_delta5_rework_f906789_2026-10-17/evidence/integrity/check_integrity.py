from pathlib import Path
import ast,csv,io,json,hashlib,re,subprocess
ROOT=Path('/tmp/equinesync-pr420-f906789'); OUT=ROOT/'evidence/integrity';REPO=Path('/Users/rianray/EquineSync-V5'); HEAD='f90678981fa43d7e9f7bde7a743207aa8a21e813'
def git(*args): return subprocess.check_output(['git','-C',str(REPO),*args])
def sha(x): return hashlib.sha256(x).hexdigest()
def write(n,x): (OUT/n).write_text(json.dumps(x,indent=2)+'\n')
def patchid(x): return subprocess.check_output(['git','patch-id','--stable'],input=x).decode().split()[0]
def names(a,b):return git('diff','--name-only',a,b).decode().splitlines()
def diff(a,b,*paths):return git('diff','--binary',a,b,'--',*(paths or ['.']))
def noindex(x):return b'\n'.join(l for l in x.split(b'\n') if not l.startswith(b'index '))
hook='frontend/src/hooks/useRegisteredEditor.js'
old=diff('799ad7e','e0fa08c','.',':!'+hook);new=diff('fd0b28a','09fe0a6','.',':!'+hook)
old2=diff('fd0b28a','0440521');new2=diff('a97a1c0',HEAD)
branchset=set(names('a97a1c0',HEAD));main437=set(names('fd0b28a','a97a1c0'))
write('rebase_proofs.json',{'head':HEAD,'base':git('rev-parse','a97a1c0').decode().strip(),'first_rebase':{'old':'799ad7e..e0fa08c','new':'fd0b28a..09fe0a6','excluded':[hook],'old_patch_id':patchid(old),'new_patch_id':patchid(new),'binary_patch_equal':old==new,'patch_equal_ignoring_index_lines':noindex(old)==noindex(new)},'second_rebase':{'old':'fd0b28a..0440521','new':'a97a1c0..f906789','old_patch_id':patchid(old2),'new_patch_id':patchid(new2),'binary_patch_equal':old2==new2,'old_patch_sha256':sha(old2),'new_patch_sha256':sha(new2)},'main_437':{'commit_count':int(git('rev-list','--count','fd0b28a..a97a1c0')),'files_changed_count':len(main437),'overlap_with_branch':sorted(main437&branchset)},'branch_frontend_files':sorted(p for p in branchset if p.startswith('frontend/')),'runtime_this_round':names('09fe0a6','0440521'),'audit_policy_equal_e0fa08c':git('show','e0fa08c:backend/core/audit_policy.py')==git('show',HEAD+':backend/core/audit_policy.py'),'brand_scripts_equal_e0fa08c':{p:git('show','e0fa08c:'+p)==git('show',HEAD+':'+p) for p in ['scripts/check_brand_spelling.py','scripts/tests/test_brand_spelling.py']}})
original=Path('/tmp/equinesync-pr420-e0fa08c/review_pack');stored=ROOT/'source/docs/admin_portal/reviews/codex_pr420_delta4_rework_e0fa08c_2026-10-16'
def inventory(root):return {str(p.relative_to(root)):sha(p.read_bytes()) for p in root.rglob('*') if p.is_file()}
a=inventory(original);b=inventory(stored);manifest=[]
for line in (stored/'SHA256SUMS').read_text().splitlines():
 digest,name=line.split('  ',1);manifest.append({'path':name,'matches':b.get(name)==digest})
write('pack_integrity.json',{'original_resident_path':str(original),'stored_path':str(stored),'comparison_limit':'Compared resident original review_pack and delivery_verification.json; did not rehydrate output ZIP.','delivery_verification':json.loads(Path('/tmp/equinesync-pr420-e0fa08c/delivery_verification.json').read_text()),'manifest_count':len(manifest),'stored_files_count':len(b),'resident_original_files_count':len(a),'manifest_results':manifest,'manifest_bytes_identical':(stored/'SHA256SUMS').read_bytes()==(original/'SHA256SUMS').read_bytes(),'stored_extras_outside_manifest_and_manifest_file':sorted(set(b)-{i['path'] for i in manifest}-{'SHA256SUMS'}),'extra_vs_resident_original':sorted(set(b)-set(a)),'missing_vs_resident_original':sorted(set(a)-set(b)),'different_bytes':sorted(k for k in a.keys()&b.keys() if a[k]!=b[k]),'review_matches_resident_sent_markdown':(stored/'REVIEW.md').read_bytes()==Path('/tmp/equinesync-pr420-e0fa08c/REVIEW.md').read_bytes()})
p='docs/admin_portal/APG_BACKLOG.csv';ca=list(csv.DictReader(io.StringIO(git('show','09fe0a6:'+p).decode())));cb=list(csv.DictReader(io.StringIO(git('show','0440521:'+p).decode())));changes=[]
for i,(a,b) in enumerate(zip(ca,cb)):
 if a!=b:changes.append({'row_index':i,'identity':list(a.items())[:2],'changed_cells':{k:{'old':a.get(k),'new':b.get(k)} for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}})
write('backlog_cell_diff.json',{'old_row_count':len(ca),'new_row_count':len(cb),'headers_equal':list(ca[0])==list(cb[0]),'changes':changes})
# Main's exact no-effect path and authority acknowledgement fake survive intact;
# P01-E additions are elsewhere in these files.
p='backend/core/editor_commands.py';base=git('show','fd0b28a:'+p).decode();head=git('show',HEAD+':'+p).decode()
blocks=[('manual_payment_exception','class ManualPaymentNotApplied','\n\ndef version'),('receipt_view','def receipt_view','\n\n'),('no_effect_handler','        except ManualPaymentNotApplied as error:','        safe = validate_projection')]
preserved={name:base[base.index(begin):base.index(end,base.index(begin))]==head[head.index(begin):head.index(end,head.index(begin))] for name,begin,end in blocks}
p='backend/tests/test_refund_void_credit_authority.py'
def class_method(src,cls,meth):
 tree=ast.parse(src);c=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls);m=next(n for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name==meth);return ast.dump(m,include_attributes=False)
preserved['authority_fake_update_one']=class_method(git('show','fd0b28a:'+p).decode(),'_Collection','update_one')==class_method(git('show',HEAD+':'+p).decode(),'_Collection','update_one')
base=git('show','fd0b28a:'+hook).decode();head=git('show',HEAD+':'+hook).decode();oldbranch=git('show','e0fa08c:'+hook).decode()
for name,begin,end in [('hook_no_effect','    if (receipt.state === "rejected"','    if (receipt?.state !== "completed"'),('hook_execute_guard','    if (baseVersion === REVIEW_REQUIRED)','    const acceptedKey')]:
 preserved[name]=base[base.index(begin):base.index(end,base.index(begin))]==head[head.index(begin):head.index(end,head.index(begin))]
preserved['hook_disabled_review_required']='disabled: locked || busy || Boolean(pendingCreate) || !recovery.ready || baseVersion === REVIEW_REQUIRED' in head
preserved['hook_audit_notice_export']='execute, check, setError, auditNotice,' in head
preserved['hook_audit_logic_unchanged']=oldbranch[oldbranch.index('    // R-420-D06:'):oldbranch.index('    const retained')]==head[head.index('    // R-420-D06:'):head.index('    const retained')]
write('overlap_preservation.json',preserved)
print(json.dumps({'first_rebase_patch_ids':[patchid(old),patchid(new)],'second_rebase_patch_ids':[patchid(old2),patchid(new2)],'main437_count':len(main437),'main437_overlap':sorted(main437&branchset),'pack_hashes':len(manifest),'pack_all_valid':all(i['matches'] for i in manifest),'preserved':preserved,'csv_changed_rows':len(changes)},indent=2))
