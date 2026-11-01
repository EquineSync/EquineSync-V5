"""The frontend's CAPABILITY_ROLES (frontend/src/lib/permissions.js) mirrors entries of the server's capability table.

The UI offers an action only to roles the server allows (1 Nov: a barn owner saw Escalate and Add evidence on an
incident and both always answered 403). This keeps each mirrored entry equal to core/permissions.CAPABILITIES, so
the two cannot drift apart silently. Source-only: no app or database."""
from __future__ import annotations

import re
from pathlib import Path

from core.permissions import CAPABILITIES

PERMISSIONS_JS = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "permissions.js"


def _js_role_lists(src: str) -> dict:
    """`export const NAME = ["a", "b"];` role lists the mirror may name."""
    return {m.group(1): set(re.findall(r'"([^"]*)"', m.group(2)))
            for m in re.finditer(r'export const ([A-Z_]+) = (\[(?:\s*"[^"]*"\s*,?)*\s*\]);', src)}


def _mirror(src: str) -> dict:
    block = re.search(r"export const CAPABILITY_ROLES = \{(.*?)\n\};", src, re.S)
    assert block, "CAPABILITY_ROLES not found in permissions.js"
    lists = _js_role_lists(src)
    out = {}
    for name, value in re.findall(r'^\s*"([a-z_:]+)":\s*(.+?),\s*$', block.group(1), re.M):
        out[name] = set(re.findall(r'"([^"]*)"', value)) if value.startswith("[") else lists[value]
    # Every key in the block must have been read, so an entry written another way (split over lines, no trailing
    # comma, a comment after it) fails here instead of escaping the comparison.
    keys = re.findall(r'^\s*"([^"]+)"\s*:', block.group(1), re.M)
    assert sorted(keys) == sorted(out), ("CAPABILITY_ROLES entries this test could not read", sorted(set(keys) - set(out)))
    return out


def test_every_mirrored_capability_names_exactly_the_servers_roles():
    mirror = _mirror(PERMISSIONS_JS.read_text())
    assert {"incident:escalate", "incident:evidence", "incident:resolve"} <= set(mirror)
    for capability, roles in mirror.items():
        assert capability in CAPABILITIES, f"{capability} is not a server capability"
        assert roles == set(CAPABILITIES[capability]), (capability, sorted(roles), sorted(CAPABILITIES[capability]))
