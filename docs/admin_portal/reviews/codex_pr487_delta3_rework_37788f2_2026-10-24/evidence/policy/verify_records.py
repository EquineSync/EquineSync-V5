"""Read-only source/manifest verification, not an application test."""
from pathlib import Path
import hashlib,json,subprocess
root=Path('/private/tmp/equinesync-pr487-37788f2/source'); prior=Path('/private/tmp/equinesync-pr487-e56053a/source'); a=root/'docs/admin_portal'
manifest_counts={}
for rel in ('decisions/founder_decisions_2026-10-18/SHA256SUMS','reviews/codex_pr487_rework_9589afb_2026-10-23/SHA256SUMS','reviews/codex_pr487_delta_rework_945a5ca_2026-10-23/SHA256SUMS','evidence/P01-E2/SHA256SUMS.txt'):
 p=a/rel;n=0
 for line in p.read_text().splitlines():
  if not line.strip():continue
  expected,f=line.split(maxsplit=1);f=f.lstrip('*')
  assert hashlib.sha256((p.parent/f).read_bytes()).hexdigest()==expected,f;n+=1
 manifest_counts[rel]=n
unchanged=[]
for rel in ('backend/core/audit_policy.py','backend/core/permissions.py','backend/core/editor_commands.py','frontend/src/hooks/useRegisteredEditor.js','docs/admin_portal/APG_DECISION_LOG.md','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv','docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.md','docs/admin_portal/APG_GATE_REGISTER.csv','docs/admin_portal/decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv'):
 assert (root/rel).read_bytes()==(prior/rel).read_bytes(),rel;unchanged.append(rel)
archive_members=0
for p in (a/'reviews').rglob('*'):
 if p.is_file():
  assert p.read_bytes()==(prior/p.relative_to(root)).read_bytes(),str(p)
  archive_members+=1
print(json.dumps({'head':'37788f201517209a20ee8a4184107a517bdd1192','manifest_counts':manifest_counts,'unchanged_from_e56053a':unchanged,'all_prior_archive_members_unchanged':archive_members,'delta2_pack_not_in_current_tree':'Documented pending receipt from reviewer, no new pack checksum claim'},indent=2))
