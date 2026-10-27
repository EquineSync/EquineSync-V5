"""Regression (#578): Quick Add's endpoint guard made FastAPI resolve the
wrapped endpoints' string annotations against the wrong module, so the JSON
body of POST /horses, /owners, /riders and /inventory was read as a query
parameter and every create returned 422. Each guarded create must take its
body as a body, on the real mounted app."""
from __future__ import annotations

import inspect

from core import quick_add_commands as quick_add


def test_every_guarded_create_reads_its_body_from_the_request_body():
    from server import app
    checked = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not hasattr(getattr(route, "endpoint", None), "quick_add_path"):
            continue
        if "POST" not in (getattr(route, "methods", None) or set()):
            continue
        query = {p.name for p in route.dependant.query_params}
        assert "body" not in query, f"{path}: body is a query parameter"
        if "body" in inspect.signature(route.endpoint).parameters:
            assert route.body_field is not None, f"{path}: no body field"
        checked.append(path)
    for path in ("/api/horses", "/api/owners", "/api/riders", "/api/inventory"):
        assert path in checked, (path, sorted(checked))


def test_the_guard_signature_has_resolved_annotations():
    from server import app
    for route in app.routes:
        endpoint = getattr(route, "endpoint", None)
        if hasattr(endpoint, "quick_add_path"):
            for param in inspect.signature(endpoint).parameters.values():
                assert not isinstance(param.annotation, str), (route.path, param.name, param.annotation)
    assert quick_add.GUARDED_PATHS
