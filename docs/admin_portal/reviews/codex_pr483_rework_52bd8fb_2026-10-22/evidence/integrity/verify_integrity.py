"""Read-only PR483 records integrity checks at the pinned head."""
import csv,hashlib,io,json,pathlib,subprocess
ROOT=pathlib.Path('/private/tmp/equinesync-pr483-52bd8fb/source')
OUT=pathlib.Path('/private/tmp/equinesync-pr483-52bd8fb/evidence/integrity')
BASE='4ff7e47'
HEAD='52bd8fb7e73691cffb3a1ff9e8a3aafb8863ce9d'
PACK='docs/admin_portal/reviews/codex_pr482_approval_ecd115a_2026-10-22'
RESIDENT=pathlib.Path('/private/tmp/equinesync-pr482-ecd115a/review_pack')
def git(*args):return subprocess.check_output(['git','-C',str(ROOT),*args])
def rows(b):return list(csv.DictReader(io.StringIO(b.decode('utf-8-sig'),newline='')))
def sha(b):return hashlib.sha256(b).hexdigest()
def getfmt(b):return {'utf8_bom':b.startswith(b'\xef\xbb\xbf'),'crlf_count':b.count(b'\r\n'),'lf_count':b.count(b'\n')}
assert git('rev-parse','HEAD').decode().strip()==HEAD
changed=git('diff','--name-only',BASE,HEAD).decode().splitlines()
authored=[p for p in changed if not p.startswith('docs/admin_portal/reviews/')]
pack=ROOT/PACK
allfiles=sorted(str(p.relative_to(pack)) for p in pack.rglob('*') if p.is_file())
residentfiles=sorted(str(p.relative_to(RESIDENT)) for p in RESIDENT.rglob('*') if p.is_file())
assert allfiles==residentfiles
entries=[]
for line in (pack/'SHA256SUMS').read_text().splitlines():
 if not line.strip():continue
 want, name=line.split(maxsplit=1); name=name.lstrip('*')
 got=sha((pack/name).read_bytes()); assert got==want,(name,want,got)
 entries.append({'file':name,'sha256':got})
byte_matches={p:(pack/p).read_bytes()==(RESIDENT/p).read_bytes() for p in allfiles}
assert all(byte_matches.values())
assert len(allfiles)==12 and len(entries)==11
for rel in ['backend','frontend']:
 assert not git('diff','--name-only',BASE,HEAD,'--',rel)
assert not git('diff','--name-only',BASE,HEAD,'--','docs/admin_portal/APG_DECISION_LOG.md','docs/admin_portal/APG_GATE_REGISTER.csv')
whitespace=subprocess.run(['git','-C',str(ROOT),'-c','core.whitespace=cr-at-eol','diff','--check',BASE,HEAD,'--','.',':!docs/admin_portal/reviews'],capture_output=True,text=True)
assert whitespace.returncode==0,whitespace.stdout+whitespace.stderr
matrix_b=(ROOT/'docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv').read_bytes(); matrix=rows(matrix_b)
assert len(matrix)==136 and all(len(x)==16 and None not in x for x in matrix)
keys=[(x['method'],x['path']) for x in matrix]; assert len(keys)==len(set(keys))
assert getfmt(matrix_b)=={'utf8_bom':False,'crlf_count':0,'lf_count':137}
backlog_path='docs/admin_portal/APG_BACKLOG.csv'; bb=(ROOT/backlog_path).read_bytes(); backlog=rows(bb); old=rows(git('show',BASE+':'+backlog_path))
assert len(backlog)==54 and all(len(x)==27 and None not in x for x in backlog)
old_by={x['task_id']:x for x in old}; by={x['task_id']:x for x in backlog};assert len(by)==54 and set(by)==set(old_by)
backlog_delta={k:{f:{'old':old_by[k][f],'new':by[k][f]} for f in by[k] if by[k][f]!=old_by[k][f]} for k in by if by[k]!=old_by[k]}
assert set(backlog_delta)=={'ADM-005','ADM-006'}
assert all(set(x)=={'status'} for x in backlog_delta.values())
gb=(ROOT/'docs/admin_portal/APG_GATE_REGISTER.csv').read_bytes(); gates=rows(gb); assert len(gates)==10 and all(len(x)==26 and None not in x for x in gates)
gate_by={x['gate_id']:x for x in gates}; assert len(gate_by)==10
membership=[]
for task in backlog:
 ids={x.strip() for x in gate_by[task['gate_id']]['task_ids'].split(';')}
 assert task['task_id'] in ids,task['task_id']
 membership.append({'task':task['task_id'],'gate':task['gate_id']})
assert getfmt(bb)=={'utf8_bom':True,'crlf_count':55,'lf_count':55}
assert getfmt(gb)=={'utf8_bom':True,'crlf_count':11,'lf_count':11}
result={'head':HEAD,'tree':git('rev-parse','HEAD^{tree}').decode().strip(),'base':git('rev-parse',BASE).decode().strip(),'tracked_source_clean':not git('status','--porcelain','--untracked-files=no'),'changed_files':len(changed),'authored_files':authored,'runtime_diff_empty':True,'decision_log_unchanged':True,'gate_register_unchanged':True,'authored_whitespace_exit':whitespace.returncode,'stored_pack':{'members':len(allfiles),'checksums_verified':len(entries),'manifest':entries,'resident_file_bytes_match':byte_matches},'matrix':{'rows':len(matrix),'columns':16,'unique_method_path':len(set(keys)),'format':getfmt(matrix_b)},'backlog':{'rows':54,'columns':27,'unique_ids':54,'delta':backlog_delta,'format':getfmt(bb)},'gate_register':{'rows':10,'columns':26,'unique_ids':10,'membership_valid':True,'format':getfmt(gb)}}
(OUT/'integrity.json').write_text(json.dumps(result,indent=2)+'\n')
(OUT/'authored.diff').write_bytes(git('diff','--no-ext-diff',BASE,HEAD,'--','.',':!docs/admin_portal/reviews'))
print(json.dumps({k:result[k] for k in ['head','tree','base','tracked_source_clean','changed_files','authored_files','runtime_diff_empty','decision_log_unchanged','gate_register_unchanged','authored_whitespace_exit']}))
print('Pack 11/11 checksums, 12/12 byte-identical resident members. CSV136 unique route keys. Backlog54 and gates10 valid. Only ADM005/ADM006 status cells changed.')
