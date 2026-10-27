"""Quick Add's endpoint guard must hand FastAPI the wrapped endpoint's real
signature.

The guarded endpoints' modules use `from __future__ import annotations`.
FastAPI 0.136 unwraps `functools.wraps` and resolves those strings itself, but
older FastAPI (0.110, as a stale local venv had) resolved them against
quick_add_commands' globals, read `body` as a query parameter, and every
POST /horses, /owners, /riders and /inventory returned 422. The guard now
carries the signature with its annotations evaluated, so it does not depend
on the framework version. Every guarded create must take its body as a body.
"""
from __future__ import annotations

import inspect

from core import quick_add_commands as quick_add


def _guarded_posts():
    from server import app
    return [route for route in app.routes
            if hasattr(getattr(route, "endpoint", None), "quick_add_path")
            and "POST" in (getattr(route, "methods", None) or set())]


def test_every_guarded_create_reads_its_body_from_the_request_body():
    routes = _guarded_posts()
    for route in routes:
        assert "body" not in {p.name for p in route.dependant.query_params}, f"{route.path}: body is a query parameter"
        assert route.body_field is not None, f"{route.path}: no body field"
    mounted = {route.path for route in routes}
    expected = {"/api" + path for path in quick_add.GUARDED_PATHS}
    assert expected <= mounted, sorted(expected - mounted)


def test_the_guard_signature_has_resolved_annotations():
    for route in _guarded_posts():
        for param in inspect.signature(route.endpoint).parameters.values():
            assert not isinstance(param.annotation, str), (route.path, param.name, param.annotation)
