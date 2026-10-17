from pathlib import Path
import importlib.util,json,sys
root=Path('/tmp/equinesync-pr420-e0fa08c'); out=root/'evidence/integrity'; fixtures=out/'brand_fixtures'
files={
 'backend/copy/new_heading.py':'heading = "equinesync:your barn is ready"\n',
 'backend/copy/new_dynamic.py':'def subject(name):\n    return f"equinesync:{name} is ready"\n',
 'frontend/src/pages/NewHeading.jsx':'const heading = "equinesync:your barn is ready"; export const X = () => <h1>{heading}</h1>;',
 'frontend/src/pages/NewDynamic.jsx':'export const X = ({name}) => { const heading = `equinesync:${name} is ready`; return <h1>{heading}</h1>; };',
 'backend/keys/new_idempotency.py':'def key(action, operation_id):\n    return f"equinesync:{action}:{operation_id}"\n\nKEY = "equinesync:horseops:draft:v2"\n',
 'backend/copy/single_segment.py':'label = "equinesync:report"\n',
}
for name,text in files.items():
 p=fixtures/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text)
def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module);return module
results={}
for label,path in [('previous',Path('/tmp/equinesync-pr420-8e12688/source/scripts/check_brand_spelling.py')),('head',root/'source/scripts/check_brand_spelling.py')]:
 module=load('brand_'+label,path); findings,count=module.scan(fixtures,Path('/Users/rianray/EquineSync-V5'))
 results[label]={'source_files_examined':count,'finding_count':len(findings),'findings':[{'file':f.file,'line':f.line,'message':f.message} for f in findings]}
assert results['previous']['finding_count']==0
assert {f['file'] for f in results['head']['findings']}==set(files)-{'backend/keys/new_idempotency.py'}
(out/'brand_resolution_repro.json').write_text(json.dumps(results,indent=2)+'\n')
print(json.dumps(results,indent=2))
