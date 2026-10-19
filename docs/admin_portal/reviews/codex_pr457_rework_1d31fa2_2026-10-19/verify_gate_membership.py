"""Read-only review check. Usage: python verify_gate_membership.py REPO_SOURCE."""
import csv
import json
from pathlib import Path
import sys

root = Path(sys.argv[1]) / 'docs/admin_portal'
with (root / 'APG_BACKLOG.csv').open(encoding='utf-8-sig', newline='') as f:
    tasks = list(csv.DictReader(f))
with (root / 'APG_GATE_REGISTER.csv').open(encoding='utf-8-sig', newline='') as f:
    gates = list(csv.DictReader(f))
by_task = {r['task_id']: r for r in tasks}
by_gate = {r['gate_id']: set(r['task_ids'].split(';')) for r in gates}
errors = []
if len(by_task) != len(tasks):
    errors.append({'duplicate_task_ids': True})
for task in tasks:
    if task['task_id'] not in by_gate.get(task['gate_id'], set()):
        errors.append({'task_id': task['task_id'], 'missing_from_gate': task['gate_id']})
for gid, members in by_gate.items():
    for tid in sorted(members):
        if tid not in by_task or by_task[tid]['gate_id'] != gid:
            errors.append({'gate_id': gid, 'incorrect_member': tid})
print(json.dumps({'task_count': len(tasks), 'errors': errors}, indent=2))
sys.exit(1 if errors else 0)
