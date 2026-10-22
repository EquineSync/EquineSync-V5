"""Read actual server CORSMiddleware settings and exercise Starlette middleware.
No app import, no DB, no network. Exposing header is a separate positive control.
"""
import ast
import asyncio
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException
import httpx
from starlette.middleware.cors import CORSMiddleware

ROOT = Path('/tmp/equinesync-pr465-bddc715/source')
tree = ast.parse((ROOT/'backend/server.py').read_text())
node = next(n for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
            and n.func.attr == 'add_middleware' and n.args and isinstance(n.args[0],ast.Name)
            and n.args[0].id == 'CORSMiddleware')
settings = {kw.arg: (['https://portal.example.invalid'] if kw.arg == 'allow_origins' else ast.literal_eval(kw.value)) for kw in node.keywords}
# Origins are replaced with one synthetic allowed origin only; other exact-head settings are unchanged.
async def sample(expose=False):
    app=FastAPI()
    @app.get('/api/admin/portal/test-action')
    async def action():
        raise HTTPException(403,'Step-up verification required: confirm your authenticator code', headers={'X-Privileged-Session':'step_up_required'})
    app.add_middleware(CORSMiddleware, **settings, **({'expose_headers':['X-Privileged-Session']} if expose else {}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://api.example.invalid') as client:
        response=await client.get('/api/admin/portal/test-action', headers={'Origin':'https://portal.example.invalid'})
    return {'status':response.status_code,'raw_header':response.headers.get('x-privileged-session'),
            'allow_origin':response.headers.get('access-control-allow-origin'),
            'expose_headers':response.headers.get('access-control-expose-headers'),
            'body':response.json()}
async def main():
    actual=await sample();control=await sample(True)
    assert actual['status']==403 and actual['raw_header']=='step_up_required'
    assert actual['allow_origin']=='https://portal.example.invalid'
    assert actual['expose_headers'] is None
    assert 'X-Privileged-Session' in control['expose_headers']
    print(json.dumps({'head':'bddc7152bed8bed366f8c913bcb69f187ee8b1b2','server_cors_line':node.lineno,
                      'settings':settings,'actual':actual,'positive_control':control},indent=2))
asyncio.run(main())
