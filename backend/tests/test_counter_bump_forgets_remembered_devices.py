"""FF-03-R003 (2), the lead's 8145105059 on #1672: a bump of an account's ``session_version`` makes sign-in refuse the
devices it remembered before it, so every write that bumps the counter also empties ``mfa_trusted_devices``. Otherwise
GET /auth/devices would go on listing devices that no longer skip the two-step code, and the Sessions card's
Remembered Devices words would be untrue.

- A barn ending a home-barn staff member's role (core/barn_staff_end) empties the list in the move's own write. A
  member whose home is elsewhere keeps theirs, as they keep their sessions.
- A source test: every update document in the backend that bumps ``session_version`` sets the list to [] or unsets it.
"""
from __future__ import annotations

import ast
from pathlib import Path

import test_barn_staff_end as staff_end

db = staff_end.db   # test_barn_staff_end.py's barn, people and switch, as a fixture of this file

BACKEND = Path(__file__).resolve().parents[1]
FIELD = "mfa_trusted_devices"
DEVICES = [{"hash": "h-1", "created_at": "2026-12-20T09:00:00+00:00", "expires_at": "2099-01-19T09:00:00+00:00",
            "user_agent": "Safari on iPhone", "ip": "192.0.2.1"}]


def test_a_barn_ending_a_home_staff_role_forgets_their_remembered_devices(db):
    db.users.update_one({"id": "groom-h"}, {"$set": {FIELD: DEVICES}})
    assert staff_end._end(db, "groom-h")["moved_to_private_workspace"] is True
    user = db.users.find_one({"id": "groom-h"})
    assert (user["session_version"], user[FIELD]) == (3, [])


def test_a_member_whose_home_is_elsewhere_keeps_theirs_with_their_sessions(db):
    db.users.update_one({"id": "trainer-2"}, {"$set": {FIELD: DEVICES}})
    assert staff_end._end(db, "trainer-2")["membership_here"] == "second_barn"
    user = db.users.find_one({"id": "trainer-2"})
    assert (user["session_version"], user[FIELD]) == (5, DEVICES)


# ------------------------------------------------------------------ the source test


def _text(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _named(module_or_scope, name, kinds):
    return [stmt.value for stmt in ast.walk(module_or_scope) if isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets) and isinstance(stmt.value, kinds)]


def _fields(node, scope, module):
    """What an update operator's value names, as {field: value node}: read from a dict literal, from every dict
    literal assigned to that name in the same function, or from a dict comprehension over a module-level tuple of
    names. None when it can't be read here."""
    if isinstance(node, ast.Dict):
        return {_text(k): v for k, v in zip(node.keys, node.values) if k is not None and _text(k)}
    if isinstance(node, ast.Name):
        found = [_fields(value, scope, module) for value in _named(scope, node.id, ast.Dict)]
        if not found:
            return None
        common = set.intersection(*(set(f) for f in found))   # a field every assignment names
        return {key: found[0][key] for key in common}
    if (isinstance(node, ast.DictComp) and len(node.generators) == 1 and isinstance(node.generators[0].iter, ast.Name)
            and isinstance(node.key, ast.Name) and isinstance(node.generators[0].target, ast.Name)
            and node.key.id == node.generators[0].target.id):
        names = _named(module, node.generators[0].iter.id, (ast.Tuple, ast.List, ast.Set))
        return {_text(e): None for e in names[0].elts if _text(e)} if names else None
    return None


def _bumps():
    """Every update document with ``"$inc": {"session_version": ...}`` in the backend (not its tests), with the
    function it sits in and its module."""
    for path in sorted(BACKEND.rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        if rel.startswith("tests/") or "/__pycache__/" in rel:
            continue
        module = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        scopes = [n for n in ast.walk(module) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for doc in ast.walk(module):
            if not isinstance(doc, ast.Dict):
                continue
            ops = {_text(k): v for k, v in zip(doc.keys, doc.values) if k is not None and _text(k)}
            inc = ops.get("$inc")
            if isinstance(inc, ast.Dict) and "session_version" in {_text(k) for k in inc.keys if k is not None}:
                inner = [s for s in scopes if s.lineno <= doc.lineno <= s.end_lineno]
                scope = min(inner, key=lambda s: s.end_lineno - s.lineno) if inner else module
                yield rel, doc.lineno, ops, scope, module


def _empties(ops, scope, module):
    unset = _fields(ops["$unset"], scope, module) if "$unset" in ops else {}
    if unset and FIELD in unset:
        return True
    to_set = _fields(ops["$set"], scope, module) if "$set" in ops else {}
    value = (to_set or {}).get(FIELD)
    return isinstance(value, ast.List) and not value.elts


def test_every_write_that_bumps_the_session_counter_also_empties_the_remembered_devices():
    found = list(_bumps())
    # The scan reads every bump made today, so it can't pass by finding none.
    assert {"core/barn_staff_end.py", "core/password_reset_sessions.py", "routes/auth.py",
            "scripts/reset_platform_mfa.py"} <= {rel for rel, *_ in found} and len(found) >= 5
    assert [f"{rel}:{line}" for rel, line, ops, scope, module in found if not _empties(ops, scope, module)] == []
