"""FF-04-R011: every path that carries one tenant's records to someone outside
it is registered, and a provider never receives the barn's access bookkeeping.

The register (core/cross_tenant_paths.py) does not change what any path
returns; it makes a new path impossible to add unnoticed. Source scan only,
plus one in-process provider read.
"""
from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest

from core import cross_tenant_paths as ctp
from core import provider_access

BACKEND = Path(__file__).resolve().parents[1]


def _uses(tree: ast.AST, helper: str) -> bool:
    """A reference to the helper: an import of it (aliased or not), a bare
    name, or an attribute. Definitions, strings and comments do not count."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == helper for a in node.names):
            return True
        if isinstance(node, ast.Name) and node.id == helper:
            return True
        if isinstance(node, ast.Attribute) and node.attr == helper:
            return True
    return False


def _modules():
    paths = [p for folder in ("core", "routes") for p in (BACKEND / folder).rglob("*.py")]
    paths += sorted(BACKEND.glob("*.py")) + sorted((BACKEND / "scripts").rglob("*.py"))
    for path in paths:
        yield path.relative_to(BACKEND).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _callers(helper: str) -> set:
    return {name for name, tree in _modules() if _uses(tree, helper)}


def test_every_module_that_reaches_another_tenant_is_registered():
    registered = ctp.registered_modules()
    unregistered = {}
    for helper in ctp.ENTRY_HELPERS:
        extra = _callers(helper) - registered
        if extra:
            unregistered[helper] = sorted(extra)
    assert not unregistered, (
        "A module now reaches another tenant's records without a register entry. Add it to "
        f"core/cross_tenant_paths.py PATHS with its recipient, authority, field selection and purpose: {unregistered}")


def test_every_registered_module_exists_and_still_uses_an_entry_helper():
    for path in ctp.PATHS:
        for module in path["modules"]:
            assert (BACKEND / module).exists(), (path["id"], module)
    used = set().union(*(_callers(h) for h in ctp.ENTRY_HELPERS))
    stale = sorted(m for p in ctp.PATHS for m in p["modules"] if m not in used)
    assert not stale, f"registered modules that no longer call an entry helper (remove or re-point them): {stale}"


def test_every_register_entry_names_its_recipient_authority_fields_and_purpose():
    ids = [p["id"] for p in ctp.PATHS]
    assert len(ids) == len(set(ids))
    for path in ctp.PATHS:
        for key in ("recipient", "authority", "fields", "purpose_recorded", "standing"):
            assert str(path.get(key) or "").strip(), (path["id"], key)
        assert path["standing"] == ctp.APPROVED_MANAGED_SHARING, path["id"]


def test_a_provider_receives_the_horse_without_the_barns_access_bookkeeping():
    horse = {"id": "h1", "name": "Synthetic", "barn_id": "barn-1", "owner_id": "o1", "insurance": "policy",
             "lessee_user_ids": ["l1"], "ledger_viewer_user_ids": ["p9"], "removed_custodian_user_ids": ["x"],
             "member_sharing": {"feeding": True}}
    grants = [{"horse_id": "h1", "redactions": ["billing_identity"]}]
    shown = provider_access.provider_horse_view(horse, grants)
    for field in provider_access.BARN_ACCESS_FIELDS:
        assert field not in shown, field
    assert "insurance" not in shown, "FD-27 redactions still apply"
    assert shown["name"] == "Synthetic"
    assert "owner_id" not in shown, "no account id reaches a provider (lead, 9 Nov 2026)"
    assert horse["owner_id"] == "o1", "the stored row is not mutated"
    assert horse["lessee_user_ids"] == ["l1"], "the stored row is not mutated"
    unredacted = provider_access.provider_horse_view(horse, [{"horse_id": "h1", "redactions": []}])
    assert unredacted["insurance"] == "policy" and "lessee_user_ids" not in unredacted


def test_the_aliased_import_and_the_string_cases_are_judged_correctly():
    aliased = ast.parse("from core.provider_access import provider_grants as pg\nasync def f(db, u):\n    return await pg(db, u)\n")
    probe = ast.parse("SOURCE = 'provider_grants(db, user)'\n")
    assert _uses(aliased, "provider_grants") and not _uses(probe, "provider_grants")


@pytest.mark.parametrize("path", ["/horses", "/horses/h1"])
def test_a_provider_horse_read_returns_the_provider_view(path, monkeypatch):
    from test_care_editor_recovery import run_db, make_app

    vet = {"id": "vet-1", "role": "veterinarian", "barn_id": "acct_owner_vet", "email": "vet@example.com"}

    async def check(db):
        await db.barns.insert_one({"id": "barn-1", "status": "active"})
        await db.horses.insert_one({"id": "h1", "barn_id": "barn-1", "owner_id": "o1", "name": "Synthetic",
                                    "lessee_user_ids": ["l1"], "ledger_viewer_user_ids": ["p9"],
                                    "removed_custodian_user_ids": ["x"], "member_sharing": {"feeding": True}})
        assignment = {"id": "a1", "horse_id": "h1", "barn_id": "barn-1", "provider_user_id": "vet-1",
                      "category": "vet", "status": "active"}
        await db.horse_provider_assignments.insert_one(assignment)
        app = make_app(db, vet)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r = await client.get(path)
        assert r.status_code == 200, r.text
        body = r.json()
        horse = body[0] if isinstance(body, list) else body
        assert horse["id"] == "h1" and horse["name"] == "Synthetic"
        for field in provider_access.BARN_ACCESS_FIELDS:
            assert field not in horse, field
        stored = await db.horses.find_one({"id": "h1"})
        assert stored["lessee_user_ids"] == ["l1"]
    run_db(check)
