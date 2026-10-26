"""core/declared_routes.py — read a declared route through public FastAPI surfaces.

From FastAPI 0.137, ``include_router`` no longer copies an included router's
routes into its parent; it adds a lazy node instead. A registry that walks a
parent router (or the app) for a child's route then finds nothing. So
``declared_route`` looks a route up on the router that declares it, and raises
when it is absent or ambiguous.

``endpoint_parameters`` reads parameter roles from the endpoint signature
instead of FastAPI's private dependency graph (``route.dependant``). It
recognises only the shapes the editor registries bind: path parameters, one
Pydantic body, ``Request`` and ``Depends`` parameters. Anything else raises, so
a registration fails closed instead of silently dropping an argument.
"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import Annotated, Any, Optional, get_args, get_origin, get_type_hints

from fastapi import Request, params
from fastapi.routing import APIRoute
from pydantic import BaseModel

# Starlette's path template syntax: ``{name}`` or ``{name:convertor}``.
_PATH_PARAM = re.compile(r"{([A-Za-z_][A-Za-z0-9_]*)(?::[A-Za-z_][A-Za-z0-9_]*)?}")


@dataclass(frozen=True)
class EndpointParameters:
    path: list[str]
    body: Optional[tuple[str, type[BaseModel]]]
    request: Optional[str]
    dependencies: list[str]


def declared_route(router, path: str, method: str) -> APIRoute:
    """Return the one route ``router`` itself declares for ``method path``."""
    found = [r for r in router.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods]
    if len(found) != 1:
        raise RuntimeError(f"Expected one declared route for {method} {path}; found {len(found)}.")
    return found[0]


def endpoint_parameters(route: APIRoute) -> EndpointParameters:
    """Classify every endpoint parameter, or raise on one this reader does not know."""
    endpoint = route.endpoint
    where = f"{sorted(route.methods)} {route.path}"
    path_names = set(_PATH_PARAM.findall(route.path))
    hints = get_type_hints(endpoint, include_extras=True)
    path, body, request, dependencies = [], [], None, []
    for name, parameter in inspect.signature(endpoint).parameters.items():
        annotation: Any = hints.get(name, parameter.annotation)
        metadata = get_args(annotation)[1:] if get_origin(annotation) is Annotated else ()
        if isinstance(parameter.default, params.Depends) or any(isinstance(m, params.Depends) for m in metadata):
            dependencies.append(name)
        elif metadata or isinstance(parameter.default, (params.Param, params.Body)):
            raise RuntimeError(f"Unsupported parameter marker on {name} for {where}.")
        elif name in path_names:
            path.append(name)
        elif inspect.isclass(annotation) and issubclass(annotation, Request):
            request = name
        elif inspect.isclass(annotation) and issubclass(annotation, BaseModel):
            body.append((name, annotation))
        else:
            raise RuntimeError(f"Unsupported parameter {name} for {where}.")
    if len(body) > 1:
        raise RuntimeError(f"More than one body parameter for {where}.")
    return EndpointParameters(path=path, body=body[0] if body else None, request=request, dependencies=dependencies)
