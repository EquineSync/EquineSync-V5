import os,sys,json
os.environ['MONGO_URL']='mongodb://127.0.0.1:27017'
os.environ['DB_NAME']='codex_review_p01e'
sys.path[:0]=['/tmp/equinesync-pr420-cfe76c4/source/backend','/tmp/equinesync-pr420-cfe76c4/source/backend/tests']
from test_admin_audit_durability_p01e import _app,_db,SA
from core import audit_policy
client=_app(_db(),SA)
rows=[]
for route in client.app.routes:
    if '/editor-' in route.path and '/admin_' in route.path:
        for method in sorted(route.methods):
            rows.append({'method':method,'path':route.path,'classification':audit_policy.classify(method,route.path),'route_class':type(route).__name__})
print(json.dumps({'count':len(rows),'routes':rows},indent=2))
