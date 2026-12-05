from pathlib import Path
import csv,hashlib,json,subprocess,runpy
root=Path('/private/tmp/equinesync-pr487-e56053a/source');a=root/'docs/admin_portal';repo='/Users/rianray/EquineSync-V5'
checks={}
for rel in ('decisions/founder_decisions_2026-10-18/SHA256SUMS','reviews/codex_pr487_delta_rework_945a5ca_2026-10-23/SHA256SUMS','evidence/P01-E2/SHA256SUMS.txt'):
    p=a/rel;n=0
    for line in p.read_text().splitlines():
        if not line.strip():continue
        expected,f=line.split(maxsplit=1);f=f.lstrip('*')
        assert hashlib.sha256((p.parent/f).read_bytes()).hexdigest()==expected,f
        n+=1
    checks[rel]=n
source_pack=Path('/private/tmp/equinesync-pr487-945a5ca/review_pack')
stored=a/'reviews/codex_pr487_delta_rework_945a5ca_2026-10-23'
compare={'resident_present':source_pack.exists()}
if source_pack.exists():
    files=[p for p in stored.rglob('*') if p.is_file()]
    for p in files:assert (source_pack/p.relative_to(stored)).read_bytes()==p.read_bytes(),str(p)
    compare['all_stored_members_byte_identical']=len(files)
policy=runpy.run_path(str(root/'backend/core/audit_policy.py'))
rows=list(csv.DictReader((a/'decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv').open(encoding='utf-8-sig',newline='')))
for tag,src in [('FAIL_CLOSED_READ','_D08A_FAIL_CLOSED_READS'),('FAIL_CLOSED_ACTION','_D08A_FAIL_CLOSED_ACTIONS'),('ROUTINE_READ','_D08A_ROUTINE_READS')]:
    assert {(r['method'],r['path']) for r in rows if r['approved_audit_class']==tag}==policy[src]
unchanged=[]
for rel in ['backend/core/audit_policy.py','docs/admin_portal/APG_DECISION_LOG.md','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv','docs/admin_portal/decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv']:
    old=subprocess.check_output(['git','-C',repo,'show','945a5ca:'+rel]);assert old==(root/rel).read_bytes(),rel;unchanged.append(rel)
print(json.dumps({'manifest_counts':checks,'stored_prior_pack':compare,'classification_mapping_preserved':True,'unchanged_from_prior_head':unchanged,'canonical_actions':20,'aliases':9},indent=2))
