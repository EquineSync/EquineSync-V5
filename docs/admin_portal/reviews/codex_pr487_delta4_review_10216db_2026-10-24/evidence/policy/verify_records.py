"""Read-only source/manifest checks; no application execution."""
from pathlib import Path
import hashlib,json
root=Path('/private/tmp/equinesync-pr487-10216db/source');prior=Path('/private/tmp/equinesync-pr487-37788f2/source');a=root/'docs/admin_portal'
out={'head':'10216db42a0766d5659138f9d2b2bbbb2f2ec9ce','packs':{},'other_manifests':{}}
def sums(path):
 n=0
 for line in path.read_text().splitlines():
  if not line.strip():continue
  digest,rel=line.split(maxsplit=1);rel=rel.lstrip('*')
  assert hashlib.sha256((path.parent/rel).read_bytes()).hexdigest()==digest,str(path.parent/rel);n+=1
 return n
for folder,original in [('codex_pr487_delta2_rework_e56053a_2026-10-24','/private/tmp/equinesync-pr487-e56053a/review_pack'),('codex_pr487_delta3_rework_37788f2_2026-10-24','/private/tmp/equinesync-pr487-37788f2/review_pack')]:
 stored=a/'reviews'/folder;resident=Path(original)
 stored_files={str(p.relative_to(stored)):p for p in stored.rglob('*') if p.is_file()}
 resident_files={str(p.relative_to(resident)):p for p in resident.rglob('*') if p.is_file()}
 assert stored_files.keys()==resident_files.keys(),folder
 for rel,p in stored_files.items():assert p.read_bytes()==resident_files[rel].read_bytes(),rel
 out['packs'][folder]={'checksums':sums(stored/'SHA256SUMS'),'members':len(stored_files),'resident_byte_identical':True}
for rel in ('decisions/founder_decisions_2026-10-18/SHA256SUMS','reviews/codex_pr487_rework_9589afb_2026-10-23/SHA256SUMS','reviews/codex_pr487_delta_rework_945a5ca_2026-10-23/SHA256SUMS','evidence/P01-E2/SHA256SUMS.txt'):
 out['other_manifests'][rel]=sums(a/rel)
unchanged=[]
for rel in ('backend/core/audit_policy.py','backend/core/permissions.py','backend/core/admin_editor_commands.py','backend/core/editor_commands.py','frontend/src/hooks/useRegisteredEditor.js','docs/admin_portal/APG_DECISION_LOG.md','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md','docs/admin_portal/APG_GATE_REGISTER.csv','docs/admin_portal/decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv'):
 assert (root/rel).read_bytes()==(prior/rel).read_bytes(),rel;unchanged.append(rel)
out['unchanged_from_37788f2']=unchanged
count=0
for p in (prior/'docs/admin_portal/reviews').rglob('*'):
 if p.is_file():
  assert p.read_bytes()==(root/p.relative_to(prior)).read_bytes(),str(p);count+=1
out['prior_archive_members_unchanged']=count
print(json.dumps(out,indent=2))
