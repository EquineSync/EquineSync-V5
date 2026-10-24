import csv,hashlib,json,runpy,subprocess
from pathlib import Path
root=Path('/private/tmp/equinesync-pr487-9589afb/source')
repo=Path('/Users/rianray/EquineSync-V5')
p=runpy.run_path(str(root/'backend/core/audit_policy.py'))
base=runpy.run_path('/private/tmp/equinesync-pr487-9589afb/evidence/policy/base_audit_policy.py')
a=root/'docs/admin_portal'
rows=list(csv.DictReader((a/'decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv').open(encoding='utf-8-sig',newline='')))
sets={k:{(r['method'],r['path']) for r in rows if r['approved_audit_class']==k} for k in ('FAIL_CLOSED_READ','FAIL_CLOSED_ACTION','ROUTINE_READ')}
assert sets['FAIL_CLOSED_READ']==p['_D08A_FAIL_CLOSED_READS']
assert sets['FAIL_CLOSED_ACTION']==p['_D08A_FAIL_CLOSED_ACTIONS']
assert sets['ROUTINE_READ']==p['_D08A_ROUTINE_READS']
assert set.union(*sets.values())==base['UNRESOLVED']
assert p['_ASSIST_READS']==base['FAIL_CLOSED_READS']
assert p['_P01E_FAIL_CLOSED_ACTIONS']==base['FAIL_CLOSED_ACTIONS']
assert p['_P01E_ROUTINE_READS']==base['ROUTINE_READS']
assert p['_P01E_ACTION_CLASS']==base['ACTION_CLASS']
assert p['OUTSIDE_P01E_ROUTERS']==base['OUTSIDE_P01E_ROUTERS']
for r in rows:
    k=(r['method'],r['path'])
    if r['approved_audit_class']=='FAIL_CLOSED_ACTION': assert p['ACTION_CLASS'][k]==r['action_subtype']
m=list(csv.DictReader((a/'APG-01_PERMISSION_MATRIX_D02_D05.csv').open(encoding='utf-8-sig',newline='')))
fm={(r['method'],r['path']) for r in m if 'F-PM-4' in r['d08_audit_class']}
assert len(fm)==16 and fm==p['UNCOVERED_PLATFORM_ROUTES']
assert not(fm & p['ALL_CLASSIFIED'])
assert not(p['OUTSIDE_P01E_ROUTERS'] & p['ALL_CLASSIFIED'])
for left,right in [('FAIL_CLOSED_READS','FAIL_CLOSED_ACTIONS'),('FAIL_CLOSED_READS','ROUTINE_READS'),('FAIL_CLOSED_ACTIONS','ROUTINE_READS')]: assert not(p[left]&p[right])
checks={}
for rel in ['decisions/founder_decisions_2026-10-18/SHA256SUMS','reviews/codex_pr483_final_head_approval_22c4f36_2026-10-23/SHA256SUMS','evidence/P01-E2/SHA256SUMS.txt']:
    manifest=a/rel; verified=0
    for line in manifest.read_text().splitlines():
        if not line.strip(): continue
        expected,path=line.split(maxsplit=1); path=path.lstrip('*')
        data=(manifest.parent/path).read_bytes()
        assert hashlib.sha256(data).hexdigest()==expected, path
        verified+=1
    checks[rel]=verified
unchanged=[]
for rel in ['docs/admin_portal/decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv','docs/admin_portal/APG_DECISION_LOG.md','backend/core/permissions.py','backend/core/privileged_session.py']:
    b=subprocess.check_output(['git','-C',str(repo),'show','e19b538:'+rel])
    assert b==(root/rel).read_bytes(),rel
    unchanged.append(rel)
result={'exact_77_mapping':True,'class_counts':{k:len(v) for k,v in sets.items()},'p01e_prior_classes_unchanged':True,'all_classified':len(p['ALL_CLASSIFIED']),'outside_five_unchanged':True,'fpm4_exact_16_unchanged_behaviour':True,'sets_disjoint':True,'action_subtypes_match':True,'canonical_action_routes':len([r for r in rows if r['approved_audit_class']=='FAIL_CLOSED_ACTION' and not r['path'].startswith('/api/editor-commands/')]),'editor_aliases':len([r for r in rows if r['approved_audit_class']=='FAIL_CLOSED_ACTION' and r['path'].startswith('/api/editor-commands/')]),'manifests_verified':checks,'byte_identical_to_base':unchanged}
print(json.dumps(result,indent=2))
