from pathlib import Path
import ast,csv,io,json,hashlib,subprocess
ROOT=Path('/tmp/equinesync-pr420-3b2ff03');OUT=ROOT/'evidence/integrity';REPO=Path('/Users/rianray/EquineSync-V5');HEAD='3b2ff03c14963f80d48e3d438d509074e1698cde';OLD='f90678981fa43d7e9f7bde7a743207aa8a21e813'
def git(*args):return subprocess.check_output(['git','-C',str(REPO),*args])
def sha(x):return hashlib.sha256(x).hexdigest()
def write(n,x):(OUT/n).write_text(json.dumps(x,indent=2)+'\n')
def show(ref,p):return git('show',ref+':'+p)
files=git('diff','--name-only',OLD,HEAD,'--','.',':!docs/admin_portal/reviews').decode().splitlines()
parents=git('show','-s','--format=%P',HEAD).decode().strip().split()
identity={'head':HEAD,'parents':parents,'one_commit_no_rebase':parents==[OLD],'base':git('merge-base',HEAD,'a97a1c0').decode().strip(),'commit_count_since_previous':int(git('rev-list','--count',OLD+'..'+HEAD)),'authored_files':files,'snapshot_file_matches':{p:(ROOT/'source'/p).read_bytes()==show(HEAD,p) for p in files},'policy_byte_identical':show(HEAD,'backend/core/audit_policy.py')==show(OLD,'backend/core/audit_policy.py'),'brand_byte_identical':{p:show(HEAD,p)==show(OLD,p) for p in ['scripts/check_brand_spelling.py','scripts/tests/test_brand_spelling.py']}}
write('source_identity.json',identity)
original=Path('/tmp/equinesync-pr420-f906789/review_pack');stored=ROOT/'source/docs/admin_portal/reviews/codex_pr420_delta5_rework_f906789_2026-10-17'
def inventory(root):return {str(p.relative_to(root)):sha(p.read_bytes()) for p in root.rglob('*') if p.is_file()}
a=inventory(original);b=inventory(stored);manifest=[]
for line in (stored/'SHA256SUMS').read_text().splitlines():
 digest,name=line.split('  ',1);manifest.append({'path':name,'matches':b.get(name)==digest})
pack={'original_resident_path':str(original),'stored_path':str(stored),'comparison_limit':'Compared resident original review_pack and delivery_verification.json; no cloud ZIP rehydration.','delivery_verification':json.loads(Path('/tmp/equinesync-pr420-f906789/delivery_verification.json').read_text()),'manifest_count':len(manifest),'stored_files_count':len(b),'resident_original_files_count':len(a),'manifest_results':manifest,'manifest_bytes_identical':(stored/'SHA256SUMS').read_bytes()==(original/'SHA256SUMS').read_bytes(),'stored_extras_outside_manifest_and_manifest_file':sorted(set(b)-{i['path'] for i in manifest}-{'SHA256SUMS'}),'extra_vs_resident_original':sorted(set(b)-set(a)),'missing_vs_resident_original':sorted(set(a)-set(b)),'different_bytes':sorted(k for k in a.keys()&b.keys() if a[k]!=b[k]),'review_matches_resident_sent_markdown':(stored/'REVIEW.md').read_bytes()==Path('/tmp/equinesync-pr420-f906789/REVIEW.md').read_bytes()};write('pack_integrity.json',pack)
p='docs/admin_portal/APG_BACKLOG.csv';ca=list(csv.DictReader(io.StringIO(show(OLD,p).decode())));cb=list(csv.DictReader(io.StringIO(show(HEAD,p).decode())));changes=[]
for i,(a,b) in enumerate(zip(ca,cb)):
 if a!=b:changes.append({'row_index':i,'identity':list(a.items())[:2],'changed_cells':{k:{'old':a.get(k),'new':b.get(k)} for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}})
write('backlog_cell_diff.json',{'old_row_count':len(ca),'new_row_count':len(cb),'headers_equal':list(ca[0])==list(cb[0]),'changes':changes})
p='backend/core/editor_commands.py';base=show('fd0b28a',p).decode();head=show(HEAD,p).decode();blocks=[('manual_payment_exception','class ManualPaymentNotApplied','\n\ndef version'),('receipt_view','def receipt_view','\n\n'),('no_effect_handler','        except ManualPaymentNotApplied as error:','        safe = validate_projection')]
preserved={name:base[base.index(begin):base.index(end,base.index(begin))]==head[head.index(begin):head.index(end,head.index(begin))] for name,begin,end in blocks}
p='backend/tests/test_refund_void_credit_authority.py';preserved['authority_fake_file_unchanged']=show(OLD,p)==show(HEAD,p)
p='frontend/src/hooks/useRegisteredEditor.js';base=show('fd0b28a',p).decode();head=show(HEAD,p).decode()
for name,begin,end in [('hook_no_effect','    if (receipt.state === "rejected"','    if (receipt?.state !== "completed"'),('hook_execute_guard','    if (baseVersion === REVIEW_REQUIRED)','    const acceptedKey')]:preserved[name]=base[base.index(begin):base.index(end,base.index(begin))]==head[head.index(begin):head.index(end,head.index(begin))]
preserved['hook_disabled_review_required']='disabled: locked || busy || Boolean(pendingCreate) || !recovery.ready || baseVersion === REVIEW_REQUIRED' in head
write('main435_preservation.json',preserved)
testpath=ROOT/'source/backend/tests/test_admin_audit_durability_p01e.py';tree=ast.parse(testpath.read_text());tests=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name.startswith('test_')];mongo=[n.name for n in tests if any(isinstance(d,ast.Attribute) and d.attr=='requires_mongo' for d in n.decorator_list)];new=next(n for n in tests if n.name.startswith('test_ad43'))
write('test_source_inventory.json',{'limit':'AST inventory only; root independently collects and runs tests. Audit store is synthetic, domain/receipts/proofs use local Mongo.','test_function_count':len(tests),'mongo_marked_count':len(mongo),'mongo_marked_tests':mongo,'new_ad43':{'name':new.name,'line':new.lineno,'end_line':new.end_lineno,'arguments':[a.arg for a in new.args.args],'source':ast.get_source_segment(testpath.read_text(),new)}})
print(json.dumps({'identity_one_commit':identity['one_commit_no_rebase'],'all_snapshot_files_match':all(identity['snapshot_file_matches'].values()),'pack_files':pack['stored_files_count'],'pack_checksums':len(manifest),'pack_all_valid':all(m['matches'] for m in manifest),'pack_no_missing_extra_different':not any(pack[k] for k in ['extra_vs_resident_original','missing_vs_resident_original','different_bytes']),'preserved':preserved,'test_functions':len(tests),'mongo_marked':len(mongo),'csv_changed_rows':len(changes)},indent=2))
