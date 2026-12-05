from pathlib import Path
import hashlib,json,subprocess,datetime,os
r=Path('/private/tmp/equinesync-pr487-10216db'); source=r/'source'
head='10216db42a0766d5659138f9d2b2bbbb2f2ec9ce';repo='/Users/rianray/EquineSync-V5'
listing=subprocess.check_output(['git','-C',repo,'ls-tree','-rz',head])
count=0;errors=[]
for row in listing.split(b'\0'):
 if not row:continue
 meta,rel=row.split(b'\t',1); mode,typ,oid=meta.decode().split(); path=source/os.fsdecode(rel)
 if typ!='blob':continue
 count+=1
 try:data=os.readlink(path).encode() if mode=='120000' else path.read_bytes()
 except Exception as e:errors.append({'file':os.fsdecode(rel),'error':type(e).__name__});continue
 actual=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
 if actual!=oid:errors.append({'file':os.fsdecode(rel),'expected':oid,'actual':actual})
gh=json.loads((r/'evidence/github_final.json').read_text());refs=(r/'evidence/remote_final.txt').read_text()
assert gh['headRefOid']==head and gh['baseRefOid']=='e19b538c7907c6d3d770d3162ea94e00f8db482b'
assert gh['autoMergeRequest'] is None
# CI is recorded separately; an open blocking review does not wait for green CI.
assert 'e19b538c7907c6d3d770d3162ea94e00f8db482b\trefs/heads/main' in refs
obj={'checked_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'head':head,'tree':subprocess.check_output(['git','-C',repo,'rev-parse',head+'^{tree}'],text=True).strip(),'parent':subprocess.check_output(['git','-C',repo,'rev-parse',head+'^'],text=True).strip(),'tracked_blobs_checked':count,'errors':errors,'published_head_matches':True,'base_main_match':True,'checks_success':sum((c.get('conclusion') or c.get('state'))=='SUCCESS' for c in gh['statusCheckRollup']),'auto_merge':None}
(r/'evidence/source_identity.json').write_text(json.dumps(obj,indent=2))
print(json.dumps(obj,indent=2));assert not errors
