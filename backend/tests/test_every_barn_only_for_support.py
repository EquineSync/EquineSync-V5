"""#1219: compose_granted_view reads the horse's current barn only, so a grantee after a move or a sale never gets the old
barn's rows. ``every_barn=True`` reads every barn's rows, for EquineSync support's horse view alone (core/platform_assist.py,
"the whole ledger"). This pins it there: any other caller passing it would hand a grantee the old barn's originals,
fields a move leaves behind (a vet bill's cost) included. Lead, 8 Nov 2026. Source scan, no database."""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ALLOWED = {"core/platform_assist.py"}


def test_only_supports_horse_view_reads_every_barn():
    callers = set()
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("tests/"):
            continue
        if re.search(r"every_barn\s*=\s*(?!False\b)", path.read_text(encoding="utf-8")):
            callers.add(rel)
    # The definition's default (every_barn: bool = False) doesn't match; a call with anything but False does.
    assert callers == ALLOWED, callers


def test_the_default_is_the_current_barn():
    import inspect
    from core import horse_ledger_grants as hlg
    param = inspect.signature(hlg.compose_granted_view).parameters["every_barn"]
    assert param.default is False and param.kind is inspect.Parameter.KEYWORD_ONLY
