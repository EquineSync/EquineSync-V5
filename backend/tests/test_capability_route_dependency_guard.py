"""Static guard for structural capability dependencies.

Routes that use a fixed core.permissions capability must also declare a FastAPI
``Depends(require_capability(...))`` gate on the route decorator or containing
``APIRouter``. This catches the drift where a protected route relies only on an
inline handler call.
"""
from __future__ import annotations

import ast
import pathlib
import sys
from typing import Iterable


REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
ROUTES_DIR = BACKEND_DIR / "routes"
sys.path.insert(0, str(BACKEND_DIR))

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
PERMISSION_CALLS = {"can", "require", "require_permission", "has_capability"}

# These endpoints intentionally cannot be represented as a single fixed
# structural capability without changing behavior. They either emit custom audit
# denial rows, choose capabilities from module/request data, or let the record's
# owner through and require the capability only of everyone else.
DYNAMIC_OR_CUSTOM_AUTH_EXCEPTIONS = {
    ("account.py", "delete_other_account"),
    ("audit.py", "list_audit_logs"),
    ("backlog.py", "list_modules"),
    ("backlog.py", "get_module"),
    ("backlog.py", "create_record"),
    ("backlog.py", "update_record"),
    ("backlog.py", "archive_record"),
    ("backlog.py", "export_report"),
    ("owner_updates.py", "list_updates"),
    ("owner_updates.py", "get_update"),
    ("subscriptions.py", "create_customer_portal"),
    # FF-26-R002/R005 (#596): the horse's own owner, and an active leasee
    # (founder decision 27 Oct 2026), read its provider visits without
    # health:read; only everyone else needs it. A structural
    # Depends(require_capability('health:read')) would refuse them.
    ("provider_visits.py", "horse_visits"),
}


def _literal_module_constants(tree: ast.Module) -> dict[str, str]:
    constants: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                constants[target.id] = node.value.value
    return constants


def _capability_from_arg(arg: ast.AST, constants: dict[str, str]) -> str | None:
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value
    if isinstance(arg, ast.Name):
        return constants.get(arg.id)
    return None


def _decorator_route(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in HTTP_METHODS
    )


def _depends_require_capability(call: ast.Call, constants: dict[str, str]) -> str | None:
    if not (isinstance(call.func, ast.Name) and call.func.id == "Depends"):
        return None
    if not call.args or not isinstance(call.args[0], ast.Call):
        return None
    inner = call.args[0]
    if not (isinstance(inner.func, ast.Name) and inner.func.id == "require_capability"):
        return None
    if not inner.args:
        return None
    return _capability_from_arg(inner.args[0], constants)


def _dependency_capabilities(call: ast.Call, constants: dict[str, str]) -> set[str]:
    caps: set[str] = set()
    for keyword in call.keywords:
        if keyword.arg != "dependencies" or not isinstance(keyword.value, (ast.List, ast.Tuple)):
            continue
        for item in keyword.value.elts:
            if isinstance(item, ast.Call):
                cap = _depends_require_capability(item, constants)
                if cap:
                    caps.add(cap)
    return caps


def _router_capabilities(tree: ast.Module, constants: dict[str, str]) -> set[str]:
    caps: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(target, ast.Name) and target.id == "router" for target in node.targets):
            continue
        if isinstance(node.value, ast.Call) and getattr(node.value.func, "id", None) == "APIRouter":
            caps.update(_dependency_capabilities(node.value, constants))
    return caps


def _manual_capability_calls(
    fn: ast.AsyncFunctionDef | ast.FunctionDef,
    constants: dict[str, str],
) -> Iterable[tuple[str, int]]:
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if name not in PERMISSION_CALLS or len(node.args) < 2:
            continue
        capability = _capability_from_arg(node.args[1], constants)
        if capability:
            yield capability, node.lineno


def test_fixed_capability_routes_have_structural_dependencies():
    missing: list[str] = []
    for path in sorted(ROUTES_DIR.glob("*.py")):
        tree = ast.parse(path.read_text())
        constants = _literal_module_constants(tree)
        router_caps = _router_capabilities(tree, constants)
        for fn in (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
        ):
            route_decorators = [deco for deco in fn.decorator_list if _decorator_route(deco)]
            if not route_decorators:
                continue
            if (path.name, fn.name) in DYNAMIC_OR_CUSTOM_AUTH_EXCEPTIONS:
                continue
            route_caps = set(router_caps)
            for deco in route_decorators:
                route_caps.update(_dependency_capabilities(deco, constants))
            for capability, lineno in _manual_capability_calls(fn, constants):
                if capability not in route_caps:
                    missing.append(
                        f"{path.name}:{lineno} {fn.name} lacks "
                        f"Depends(require_capability({capability!r}))"
                    )

    assert not missing, (
        "Fixed capability route(s) rely on inline permission checks without a "
        "structural FastAPI dependency:\n  " + "\n  ".join(missing)
    )


def test_structural_capability_dependencies_reference_known_capabilities():
    from core.permissions import CAPABILITIES

    unknown: list[str] = []
    for path in sorted(ROUTES_DIR.glob("*.py")):
        tree = ast.parse(path.read_text())
        constants = _literal_module_constants(tree)
        caps = set(_router_capabilities(tree, constants))
        for fn in (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
        ):
            for deco in (deco for deco in fn.decorator_list if _decorator_route(deco)):
                caps.update(_dependency_capabilities(deco, constants))
        for capability in sorted(caps):
            if capability not in CAPABILITIES:
                unknown.append(f"{path.name}: unknown capability {capability!r}")

    assert not unknown, "\n".join(unknown)
