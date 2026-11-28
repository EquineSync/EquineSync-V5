"""Render's application must never load the operator-only scripts package."""
import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest


def script_imports(source, package):
    def in_scripts(name):
        return name.split(".")[0] == "scripts" or name.split(".")[:2] == ["backend", "scripts"]

    tree = ast.parse(source)
    loaders = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            loaders.update((alias.asname or "importlib") + ".import_module" for alias in node.names if alias.name == "importlib")
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            loaders.update(alias.asname or alias.name for alias in node.names if alias.name == "import_module")
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            names = [module, *(module + "." + alias.name for alias in node.names)]
        elif isinstance(node, ast.Call) and ast.unparse(node.func) in loaders and node.args:
            target = node.args[0]
            if not isinstance(target, ast.Constant) or not isinstance(target.value, str):
                continue
            name = target.value
            if name.startswith("."):
                name = resolve_name(name, package)
            names = [name]
        else:
            continue
        if any(in_scripts(name) for name in names):
            findings.append(node.lineno)
    return findings


@pytest.mark.parametrize("statement", [
    "from scripts import walk_fixtures", "import os, scripts.walk_fixtures as ops",
    "from backend import scripts as ops", "from backend.scripts.walk_fixtures import main",
    "from ..scripts import walk_fixtures", "from .. import scripts", "import backend.scripts",
])
def test_script_import_forms(statement):
    assert script_imports(statement, "backend.core") == [1]


def test_unrelated_scripts_names_are_allowed():
    assert script_imports("import core.scripts_helper\nfrom . import scripts_helper\n# import scripts", "backend.core") == []


def test_server_core_and_routes_never_import_scripts():
    backend = Path(__file__).resolve().parents[1]
    files = [backend / "server.py", *(backend / "core").rglob("*.py"), *(backend / "routes").rglob("*.py")]
    violations = []
    for path in files:
        relative = path.relative_to(backend.parent)
        for line in script_imports(path.read_text(encoding="utf-8"), ".".join(relative.parts[:-1])):
            violations.append(f"{relative}:{line}")
    assert not violations, violations


@pytest.mark.parametrize("source,line", [
    ("__import__('scripts.walk_fixtures')", 1),
    ("import importlib as lib\nlib.import_module('backend.scripts')", 2),
    ("from importlib import import_module as load\nload('..scripts', __package__)", 2),
])
def test_literal_dynamic_script_imports(source, line):
    assert script_imports(source, "backend.routes") == [line]
