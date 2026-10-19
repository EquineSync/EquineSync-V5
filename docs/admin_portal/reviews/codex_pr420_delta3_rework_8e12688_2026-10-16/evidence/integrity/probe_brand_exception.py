from pathlib import Path
import importlib.util,json,sys
root=Path('/tmp/equinesync-pr420-8e12688')
fixtures=root/'evidence/integrity/brand_fixtures'
files={
 'backend/copy/new_heading.py':'heading = "equinesync:your barn is ready"\n',
 'backend/copy/new_dynamic.py':'def subject(name):\n    return f"equinesync:{name} is ready"\n',
 'frontend/src/pages/NewHeading.jsx':'const heading = "equinesync:your barn is ready"; export const X = () => <h1>{heading}</h1>;',
 'frontend/src/pages/NewDynamic.jsx':'export const X = ({name}) => { const heading = `equinesync:${name} is ready`; return <h1>{heading}</h1>; };',
 'backend/keys/new_idempotency.py':'def key(action, operation_id):\n    return f"equinesync:{action}:{operation_id}"\n',
}
for name,text in files.items():
 p=fixtures/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module);return module
results={}
for label,where in [('base','base'),('head','source')]:
 module=load('brand_'+label,root/where/'scripts/check_brand_spelling.py')
 findings,count=module.scan(fixtures,Path('/Users/rianray/EquineSync-V5'))
 results[label]={'count':count,'findings':[{'file':f.file,'line':f.line,'message':f.message} for f in findings]}
(root/'evidence/integrity/brand_exception_repro.json').write_text(json.dumps(results,indent=2)+'\n')
assert len({f['file'] for f in results['base']['findings']})==5
assert results['head']['findings']==[]
print(json.dumps(results,indent=2))
