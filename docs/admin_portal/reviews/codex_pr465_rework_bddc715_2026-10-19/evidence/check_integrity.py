from pathlib import Path
import hashlib,json,csv,subprocess,datetime
repo=Path('/Users/rianray/EquineSync-V5'); src=Path('/tmp/equinesync-pr465-bddc715/source'); ev=src.parent/'review_pack/evidence'
head='bddc7152bed8bed366f8c913bcb69f187ee8b1b2'; base='65b550e8affae2f99d3e55cdf04797b611efa783'
def git(*a): return subprocess.check_output(['git','-C',str(repo),*a])
files=git('diff','--name-only',base,head).decode().splitlines(); hashes={}
for p in files:
 assert (src/p).read_bytes()==git('show',f'{head}:{p}'),p
 hashes[p]=hashlib.sha256((src/p).read_bytes()).hexdigest()
p=src/'docs/admin_portal/reviews/codex_pr464_approval_91da197_2026-10-19'; entries=[]
for l in (p/'SHA256SUMS').read_text().splitlines():
 h,f=l.split('  ',1); assert hashlib.sha256((p/f).read_bytes()).hexdigest()==h,f; entries.append(f)
doc=src/'docs/admin_portal/evidence/P01-D'
for l in (doc/'SHA256SUMS.txt').read_text().splitlines():
 h,f=l.split(maxsplit=1); assert hashlib.sha256((doc/f.strip()).read_bytes()).hexdigest()==h
back=src/'docs/admin_portal/APG_BACKLOG.csv'; reg=src/'docs/admin_portal/APG_GATE_REGISTER.csv'
brows=list(csv.DictReader(back.read_text(encoding='utf-8-sig').splitlines())); grows=list(csv.DictReader(reg.read_text(encoding='utf-8-sig').splitlines()))
assert len(brows)==54 and len({r['task_id'] for r in brows})==54
for r in brows:
 g=next(g for g in grows if g['gate_id']==r['gate_id'])
 assert r['task_id'] in g['task_ids'].split(';'),r['task_id']
ws=subprocess.run(['git','-C',str(repo),'-c','core.whitespace=cr-at-eol','diff','--check',base,head,'--','.',':!docs/admin_portal/reviews'],capture_output=True,text=True)
result={'head':head,'base':base,'tree':git('rev-parse',head+'^{tree}').decode().strip(),'delta_paths':len(files),'hashes':hashes,'stored_pack_checksums_verified':len(entries),'stored_pack_members':len([x for x in p.rglob('*') if x.is_file()]),'stored_review_sha256':hashlib.sha256((p/'REVIEW.md').read_bytes()).hexdigest(),'resident_comparison':'Unavailable: local delivery copies are iCloud dataless files; a read was interrupted after blocking. Stored manifest verified; no byte-identity claim to hydrated ZIP/markdown.','build_record_checksum':'verified','backlog_rows':len(brows),'register_rows':len(grows),'backlog_columns':len(brows[0]),'backlog_crlf':b'\r\n' in back.read_bytes(),'gate_membership':'complete','authored_whitespace':{'exit_code':ws.returncode,'output':ws.stdout+ws.stderr},'head_commit_count':git('rev-list','--count',base+'..'+head).decode().strip(),'captured_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
(ev/'identity_and_integrity.json').write_text(json.dumps(result,indent=2)+'\n'); (ev/'files.txt').write_text('\n'.join(files)+'\n')
print(json.dumps({k:v for k,v in result.items() if k!='hashes'},indent=2))
