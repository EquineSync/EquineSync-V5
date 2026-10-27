"""FF-04-R011: every path that carries one tenant's records to someone outside
it is registered, and a provider never receives the barn's access bookkeeping.

The register (core/cross_tenant_paths.py) does not change what any path
returns; it makes a new path impossible to add unnoticed. Source scan only,
plus one in-process provider read.
"""
from __future__ import annotations

import re
from pathlib import Path

from core import cross_tenant_paths as ctp
from core import provider_access

BACKEND = Path(__file__).resolve().parents[1]


def _callers(helper: str) -> set:
    pattern = re.compile(rf"(?<![\w.]){helper}\(|\.{helper}\(")
    found = set()
    for folder in ("core", "routes"):
        for path in (BACKEND / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if pattern.search(text):
                found.add(path.relative_to(BACKEND).as_posix())
    if pattern.search((BACKEND / "server.py").read_text(encoding="utf-8")):
        found.add("server.py")
    return found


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
    assert shown["name"] == "Synthetic" and shown["owner_id"] == "o1"
    assert horse["lessee_user_ids"] == ["l1"], "the stored row is not mutated"
    unredacted = provider_access.provider_horse_view(horse, [{"horse_id": "h1", "redactions": []}])
    assert unredacted["insurance"] == "policy" and "lessee_user_ids" not in unredacted


def test_both_provider_horse_routes_return_the_provider_view():
    src = (BACKEND / "routes" / "horses.py").read_text(encoding="utf-8")
    for name in ("async def list_horses(", "async def get_horse("):
        body = src[src.index(name):]
        body = body[:body.index("\n    @router.")]
        provider_branch = body[:body.index("# BN3C pilot")]
        assert "provider_horse_view(" in provider_branch and "redact_for_grants(" not in provider_branch, name
