"""Route registries keep working whether FastAPI copies or lazily includes routers.

From FastAPI 0.137, ``include_router`` adds a lazy node to the parent instead of
copying the child's routes. The finance, administration and Quick Add
registries must still find, guard and register every route they expect.
"""
import subprocess
import sys
from pathlib import Path

import fastapi
import pytest
from fastapi import APIRouter, Depends, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel

from core import admin_editor_commands as admin
from core import finance_editor_commands as finance
from core.declared_routes import declared_route, endpoint_parameters

BACKEND = Path(__file__).resolve().parents[1]

# Replace include_router with a stand-in that copies nothing, as 0.137 does,
# then assemble the real app. Every registry raises if it cannot find a route.
LAZY_ASSEMBLY = """
from fastapi.routing import APIRouter
from starlette.routing import BaseRoute, Match

class LazyInclude(BaseRoute):
    def __init__(self, router):
        self.router = router
    def matches(self, scope):
        return Match.NONE, {}
    async def handle(self, scope, receive, send):
        raise AssertionError('not served in this check')

def include_router(self, router, **kwargs):
    self.routes.append(LazyInclude(router))

APIRouter.include_router = include_router
import server
from core import quick_add_commands as quick_add
assert any(isinstance(r, LazyInclude) for r in server.app.routes)
assert quick_add.DECLARED == quick_add.GUARDED_PATHS, sorted(quick_add.GUARDED_PATHS - quick_add.DECLARED)
print('lazy assembly ok')
"""


def test_app_assembles_every_registry_when_included_routes_are_lazy():
    result = subprocess.run([sys.executable, "-c", LAZY_ASSEMBLY], cwd=BACKEND,
                            capture_output=True, text=True, timeout=600)
    assert result.returncode == 0 and "lazy assembly ok" in result.stdout, result.stdout + result.stderr


def test_declared_route_raises_when_absent_or_ambiguous():
    router = APIRouter()

    @router.post("/one")
    async def first():
        return {}

    assert declared_route(router, "/one", "POST").endpoint is first
    with pytest.raises(RuntimeError, match="found 0"):
        declared_route(router, "/one", "GET")

    @router.post("/one")
    async def second():
        return {}

    with pytest.raises(RuntimeError, match="found 2"):
        declared_route(router, "/one", "POST")


def test_endpoint_parameters_reads_roles_and_refuses_unknown_shapes():
    class Body(BaseModel):
        value: str

    router = APIRouter()

    @router.post("/items/{item_id}")
    async def known(item_id: str, body: Body, request: Request, user=Depends(lambda: None)):
        return {}

    @router.post("/query")
    async def query(limit: int = 10):
        return {}

    shape = endpoint_parameters(router.routes[0])
    assert (shape.path, shape.body, shape.request, shape.dependencies) == (["item_id"], ("body", Body), "request", ["user"])
    with pytest.raises(RuntimeError, match="Unsupported parameter limit"):
        endpoint_parameters(router.routes[1])


def test_endpoint_parameters_match_fastapi_analysis_for_every_registered_route(app):
    # Parity with FastAPI's own dependency graph on the pinned version, where the
    # app still lists copied routes. 0.137+ includes lazily, so this check
    # belongs to the pins it was proven on.
    if tuple(int(part) for part in fastapi.__version__.split(".")[:2]) >= (0, 137):
        pytest.skip("Parity is proven against FastAPI 0.136 route copies.")
    targets = {(method, "/api" + path) for entries in finance.REGISTRY.values() for _, _, path, method in entries}
    targets |= {(method, "/api" + path) for _, _, method, path, _, _ in admin.SPECS}
    seen = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods & {m for m, p in targets if p == route.path}:
            dependant, shape = route.dependant, endpoint_parameters(route)
            assert shape.path == [p.name for p in dependant.path_params]
            assert shape.body == ((dependant.body_params[0].name, dependant.body_params[0].field_info.annotation)
                                  if dependant.body_params else None)
            assert shape.request == dependant.request_param_name
            assert shape.dependencies == [d.name for d in dependant.dependencies if d.name]
            assert not dependant.query_params and not dependant.header_params and not dependant.cookie_params
            seen.add((method, route.path))
    assert seen == targets
