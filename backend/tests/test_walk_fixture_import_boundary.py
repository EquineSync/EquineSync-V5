"""Render's application must never load the operator-only scripts package."""
import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest


def script_imports(source, package):
    def in_scripts(name):
        return name.split(".")[0] == "scripts" or name.split(".")[:2] == ["backend", "scripts"]

    findings = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            names = [module, *(module + "." + alias.name for alias in node.names)]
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
