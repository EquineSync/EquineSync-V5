import os, sys, socket, json
from pathlib import Path
from contextlib import asynccontextmanager
R=Path('/private/tmp/equinesync-pr487-37788f2')
S=R/'source'; B=S/'backend'
# A fresh environment prevents inherited integration keys and dotenv configuration.
keep={k:v for k,v in os.environ.items() if k in ('PATH','HOME','TMPDIR','LANG','LC_ALL')}
os.environ.clear(); os.environ.update(keep)
os.environ.update(MONGO_URL='mongodb://127.0.0.1:27187',DB_NAME='codex_pr487_exact',APP_ENV='test',JWT_SECRET='codex-pr487-isolated-local-test-secret-20261023',CORS_ORIGINS='*',PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',DISABLE_DUNNING_TICK='true',RATE_LIMIT_ENABLED='false')
os.chdir(B); sys.path[:0]=[str(B),str(B/'tests')]
import dotenv
dotenv.load_dotenv=lambda *a,**k:False
blocked=[]
_original=socket.socket.connect
_original_ex=socket.socket.connect_ex
def check(addr):
 if isinstance(addr, tuple) and not (addr[0] in ('127.0.0.1','localhost','::1') and addr[1]==27187):
  blocked.append(str(addr)); raise RuntimeError('review blocks external socket')
def connect(self,addr): check(addr); return _original(self,addr)
def connect_ex(self,addr): check(addr); return _original_ex(self,addr)
socket.socket.connect=connect; socket.socket.connect_ex=connect_ex
import conftest as cfg
import pytest
@asynccontextmanager
async def noop_lifespan(app): yield
class Override:
 @pytest.fixture(scope='session')
 def app(self):
  from server import app
  app.router.lifespan_context=noop_lifespan
  return app
res=pytest.main(['--noconftest','-p','asyncio','-p','anyio','-q','tests/test_admin_action_claims_p01e2.py','tests/test_admin_action_claims_delta_p01e2.py','tests/test_admin_audit_p01e2.py','tests/test_recovery_disposition.py','--junitxml=/private/tmp/equinesync-pr487-37788f2/evidence/runtime/junit.xml','-m','not live','-o','addopts='],plugins=[cfg,Override()])
(R/'evidence'/'isolated_runtime_environment.json').write_text(json.dumps({'blocked_network':blocked,'mongo':'dedicated loopback 27187','source':str(S),'lifespan':'disabled; assembled real router','exit':res},indent=2))
sys.exit(res)
