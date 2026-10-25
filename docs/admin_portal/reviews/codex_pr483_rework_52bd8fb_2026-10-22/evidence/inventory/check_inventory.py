import ast,csv,json,pathlib,collections
root=pathlib.Path('/private/tmp/equinesync-pr483-52bd8fb/source')
out=pathlib.Path('/private/tmp/equinesync-pr483-52bd8fb/evidence/inventory')
def assignments(path,names):
 env={'frozenset':frozenset,'__builtins__':{}}
 tree=ast.parse((root/path).read_text())
 for n in tree.body:
  if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in names:
   env[n.targets[0].id]=eval(compile(ast.Expression(n.value),str(path),'eval'),env)
 return {k:v for k,v in env.items() if k in names}
audit_names={'FAIL_CLOSED_READS','_MONEY','_MESSAGING','_CRITICAL','FAIL_CLOSED_ACTIONS','ACTION_CLASS','ROUTINE_READS','UNRESOLVED','OUTSIDE_P01E_ROUTERS','ALL_CLASSIFIED'}
step_names={'_STEP_UP_MONEY','_STEP_UP_MESSAGING','_STEP_UP_CRITICAL','_STEP_UP_ACCESS_CHANGE','_STEP_UP_FINANCIAL_POLICY','_STEP_UP_FINANCIAL_REPAIR','STEP_UP_ALIASES','_STEP_UP_ALIAS_ROUTES','STEP_UP_ON_APPLY_ACTIONS','STEP_UP_ACTIONS','STEP_UP_CLASS','VERDICT_ONLY_PLATFORM_BRANCHES'}
a=assignments(pathlib.Path('backend/core/audit_policy.py'),audit_names)
s=assignments(pathlib.Path('backend/core/privileged_session.py'),step_names)
rows=list(csv.DictReader((root/'docs/admin_portal/APG-01_PERMISSION_MATRIX_D02_D05.csv').open()))
key=lambda r:(r['method'],r['path'])
lookup={key(r):r for r in rows};keys=set(lookup)
d8=list(csv.DictReader((root/'docs/admin_portal/decisions/founder_decisions_2026-10-18/audit_route_classifications_approved.csv').open()))
print(list(d8[0]))
baseline=list(csv.DictReader((root/'docs/admin_portal/APG-00_ROUTE_ROLE_ACTION_MATRIX.csv').open()))
step_errors=[]
for k,v in s['STEP_UP_CLASS'].items():
 expect='yes, apply only (dry run: verdict only)' if v=='apply_only' else f'yes ({v})'
 if lookup[k]['d03_step_up']!=expect:step_errors.append([k,expect,lookup[k]['d03_step_up']])
audit_mismatch=[]
for name,expected in [('FAIL_CLOSED_READS','FAIL_CLOSED_READ (P01-E)'),('FAIL_CLOSED_ACTIONS','FAIL_CLOSED_ACTION (P01-E)'),('ROUTINE_READS','ROUTINE_READ (P01-E)')]:
 for k in a[name]:
  if lookup[k]['d08_audit_class']!=expected:audit_mismatch.append([k,expected,lookup[k]['d08_audit_class']])
notes=[]
for r in d8:
 n='permission_gate_notes_for_matrix_reconciliation'
 if lookup[key(r)]['permission_note_source'] != r[n]:notes.append(key(r))
res={'matrix_rows':len(rows),'unique_keys':len(keys),'baseline_rows':len(baseline),'baseline_missing':sorted({key(r) for r in baseline}-keys),'d08a_rows':len(d8),'d08a_missing':sorted({key(r) for r in d8}-keys),'d08a_notes_not_verbatim':notes,'audit_all_classified':len(a['ALL_CLASSIFIED']),'audit_classified_missing':sorted(a['ALL_CLASSIFIED']-keys),'step_up_actions':len(s['STEP_UP_ACTIONS']),'step_up_apply_only':len(s['STEP_UP_ON_APPLY_ACTIONS']),'step_inventory_missing':sorted((s['STEP_UP_ACTIONS']|s['STEP_UP_ON_APPLY_ACTIONS'])-keys),'step_label_errors':step_errors,'audit_P01E_label_errors':audit_mismatch,'outside_P01E_router_rows':[{**{'line':rows.index(lookup[k])+2,'method':k[0],'path':k[1]},**{x:lookup[k][x] for x in ('current_allowed','d03_step_up','d08_audit_class','owning_packet')}} for k in sorted(a['OUTSIDE_P01E_ROUTERS'])],'verdict_only_inventory_not_covered':sorted(set(s['VERDICT_ONLY_PLATFORM_BRANCHES'])-keys),'unclassified_rows_called_not_privileged':[{**{'line':i+2,'method':r['method'],'path':r['path']},**{x:r[x] for x in ('current_allowed','d03_step_up','d08_audit_class','owning_packet')}} for i,r in enumerate(rows) if r['d08_audit_class'].startswith('not a privileged route')]}
(out/'inventory_results.json').write_text(json.dumps(res,indent=2)+'\n')
print(json.dumps(res,indent=2))
