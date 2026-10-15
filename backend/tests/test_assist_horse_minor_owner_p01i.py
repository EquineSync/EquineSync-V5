"""P01-I (F-P01A-1): the Assist horse view classifies a minor owner's record.

core/horse_ledger_grants.horse_owner_user projected {_id, id, role, barn_id,
email, full_name} and no minor_status, so platform_assist.horse_view's
``includes_minor_data`` (computed from that projected row) was always false
for a minor owner. That flag drives the Assist UI warning and the audit
classification of the read (routes/admin_portal/assist.py). P01-I adds exactly
one field, ``minor_status``, to that inclusion projection.

Classification policy is unchanged (Codex R-D01): on a present owner row,
``minor_13_to_17``, ``under_13`` and an explicit ``unknown`` classify as minor
data; ``adult`` does not; an absent, null or empty status does not.

Acceptance cases MI-1 .. MI-6 from docs/admin_portal/PACKET_P01-I_F-P01A-1.md.
The fakes apply projections (the P01-A recording wrapper), so a flag that is
true here is true because the field was actually requested.
"""
from __future__ import annotations

import asyncio
import copy
import logging
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_assist_query_projection_p01a as p01a  # noqa: E402  (fakes, fixtures and constants reused)
from test_assist_query_projection_p01a import (  # noqa: E402
    BARN, FORBIDDEN, HORSE, OWNER, OWNER_LOOKUP_PROJECTION, SECRET_USER, SENTINEL, SUBSCRIPTION, SUPPORT,
    _assert_safe_projection, _captured_audit, _client, _Rec,
)

from core import platform_assist as assist  # noqa: E402
from core import horse_ledger_grants as hlg  # noqa: E402
from core.minor_safety import MINOR_STATUSES  # noqa: E402

__all__ = ["_captured_audit"]   # the fixture is used by name below

_SENTINEL_OWNER_SECRETS = {
    "password_hash": "SENTINEL-minor-owner-password_hash-DO-NOT-RETURN",
    "mfa_secret": "SENTINEL-minor-owner-mfa_secret-DO-NOT-RETURN",
    "mfa_recovery_hashes": ["SENTINEL-minor-owner-mfa_recovery_hashes-DO-NOT-RETURN"],
    "refresh_tokens": ["SENTINEL-minor-owner-refresh_tokens-DO-NOT-RETURN"],
    "session_version": "SENTINEL-minor-owner-session_version-DO-NOT-RETURN",
}


def _db_with_owner_status(minor_status: Any, *, present: bool = True):
    """The P01-A fixture set, with the horse's owner carrying the given minor_status.

    ``present=False`` leaves the key out altogether; ``None`` and "" store those values."""
    owner = copy.deepcopy(OWNER)
    owner.pop("minor_status", None)
    if present:
        owner["minor_status"] = minor_status
    owner.update(copy.deepcopy(_SENTINEL_OWNER_SECRETS))
    db = p01a._RichDB()
    db.users.rows += [dict(SUPPORT), copy.deepcopy(SECRET_USER), owner]
    db.barns.rows.append(dict(BARN))
    db.horses.rows.append(dict(HORSE))
    db.subscriptions.rows.append(dict(SUBSCRIPTION))
    log: List[Any] = []
    colls = object.__getattribute__(db, "_colls")
    for name in ("users", "barns", "subscriptions"):
        colls[name] = _Rec(colls[name], log)
    return db, log


def _owner_reads(log) -> List[Any]:
    return [proj for coll, _op, q, proj in log if coll == "users" and q == {"id": "fx-u-owner"}]


def _horse_audit(captured) -> List[Dict[str, Any]]:
    return [a for a in captured if a.get("action") == "admin.assist.read.horse"]


def _get_horse(db, captured, caplog):
    caplog.set_level(logging.DEBUG)
    r = _client(db).get("/api/admin/portal/assist/horses/fx-h-1?reason=ticket%20FX-T-NEW")
    assert r.status_code == 200, r.text
    audits = _horse_audit(captured)
    assert len(audits) == 1
    return r.json(), audits[0]


# ---------------------------------------------------------------------------
# MI-1 / MI-2 / MI-3 / MI-4c: response and audit flags through the real router
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status,expected", [
    ("minor_13_to_17", True),   # MI-1 and MI-2
    ("under_13", True),         # MI-4c
    ("adult", False),           # MI-3 control
], ids=["minor_13_to_17", "under_13", "adult"])
def test_horse_view_flags_a_minor_owner_in_the_response_and_the_audit(status, expected, _captured_audit, caplog):
    db, log = _db_with_owner_status(status)
    body, audit = _get_horse(db, _captured_audit, caplog)
    assert body["includes_minor_data"] is expected, body["includes_minor_data"]
    assert audit["metadata"]["includes_minor_data"] is expected
    assert audit["resource_id"] == "fx-h-1" and audit["metadata"]["reason"] == "ticket FX-T-NEW"
    # The owner's status reaches the classifier through the projection, not through the response:
    # the owner summary still carries only USER_SUMMARY_FIELDS.
    assert "minor_status" not in body["owner"]
    assert body["owner"]["id"] == "fx-u-owner"
    assert _owner_reads(log) == [OWNER_LOOKUP_PROJECTION]


# ---------------------------------------------------------------------------
# MI-4a / MI-4b: the classification policy is exactly the one that existed
# ---------------------------------------------------------------------------

def test_mi4a_explicit_unknown_status_classifies_as_minor_data(_captured_audit, caplog):
    assert "unknown" in MINOR_STATUSES
    db, _log = _db_with_owner_status("unknown")
    body, audit = _get_horse(db, _captured_audit, caplog)
    assert body["includes_minor_data"] is True and audit["metadata"]["includes_minor_data"] is True


@pytest.mark.parametrize("kw", [
    {"minor_status": None, "present": False},
    {"minor_status": None},
    {"minor_status": ""},
    {"minor_status": "   "},
], ids=["absent", "null", "empty", "blank"])
def test_mi4b_absent_null_or_empty_status_on_a_present_owner_is_not_minor_data(kw, _captured_audit, caplog):
    db, _log = _db_with_owner_status(**kw)
    body, audit = _get_horse(db, _captured_audit, caplog)
    assert body["includes_minor_data"] is False and audit["metadata"]["includes_minor_data"] is False
    assert body["owner"]["id"] == "fx-u-owner", "the owner row is present; only its status is missing"


def test_classifier_policy_table_is_unchanged():
    """Pins platform_assist._is_minor_data itself, independent of the projection (Codex R-D01)."""
    assert assist._is_minor_data(None) is False
    assert assist._is_minor_data({}) is False
    for status, expected in [("minor_13_to_17", True), ("under_13", True), ("unknown", True),
                             ("UNKNOWN", True), ("adult", False), ("Adult", False), ("", False), ("  ", False),
                             (None, False)]:
        assert assist._is_minor_data({"id": "x", "minor_status": status}) is expected, status
    assert assist._is_minor_data({"id": "x"}) is False


# ---------------------------------------------------------------------------
# MI-5: the owner lookup is still inclusion-only and excludes every secret
# ---------------------------------------------------------------------------

def test_mi5_owner_lookup_projection_is_inclusion_only_and_names_no_secret(_captured_audit, caplog):
    db, log = _db_with_owner_status("minor_13_to_17")
    body, audit = _get_horse(db, _captured_audit, caplog)
    reads = _owner_reads(log)
    assert reads == [OWNER_LOOKUP_PROJECTION]
    _assert_safe_projection(reads[0])
    assert set(reads[0]) - {"_id"} == {"id", "role", "barn_id", "email", "full_name", "minor_status"}
    assert "minor_status" not in FORBIDDEN
    for proj in [proj for coll, _op, _q, proj in log if coll == "users"]:
        _assert_safe_projection(proj)
    assert SENTINEL not in repr(body) and SENTINEL not in repr(audit) and SENTINEL not in caplog.text


def test_mi5_direct_helper_call_sends_the_projection_and_returns_no_secret():
    db, log = _db_with_owner_status("under_13")
    owner = asyncio.run(hlg.horse_owner_user(db, dict(HORSE)))
    assert _owner_reads(log) == [OWNER_LOOKUP_PROJECTION]
    assert owner["minor_status"] == "under_13" and owner["id"] == "fx-u-owner"
    assert not set(owner).intersection(FORBIDDEN) and SENTINEL not in repr(owner)
    assert asyncio.run(hlg.horse_owner_user(db, {"id": "no-owner"})) is None


# ---------------------------------------------------------------------------
# The other caller of the helper (horse_ledger_grants.request_removal) is unaffected
# ---------------------------------------------------------------------------

def test_other_caller_account_standing_ignores_minor_status():
    db, _log = _db_with_owner_status("minor_13_to_17")
    owner = asyncio.run(hlg.horse_owner_user(db, dict(HORSE)))
    standing = asyncio.run(hlg.owner_account_standing(db, owner, "fx-b-1"))
    adult_owner = {**owner, "minor_status": "adult"}
    assert asyncio.run(hlg.owner_account_standing(db, adult_owner, "fx-b-1")) == standing
    no_status = {k: v for k, v in owner.items() if k != "minor_status"}
    assert asyncio.run(hlg.owner_account_standing(db, no_status, "fx-b-1")) == standing


# ---------------------------------------------------------------------------
# MI-6: real MongoDB; the command listener shows the new projection and the flag is true
# ---------------------------------------------------------------------------

def test_mi6_real_mongodb_sends_the_projection_and_flags_the_minor_owner(_require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo import monitoring

    class Listener(monitoring.CommandListener):
        def __init__(self):
            self.finds: List[Dict[str, Any]] = []

        def started(self, event):
            if event.command_name == "find":
                self.finds.append({"collection": event.command.get("find"),
                                   "filter": dict(event.command.get("filter") or {}),
                                   "projection": dict(event.command.get("projection") or {})})

        def succeeded(self, event):
            pass

        def failed(self, event):
            pass

    minor_owner = {**copy.deepcopy(OWNER), "minor_status": "minor_13_to_17", **copy.deepcopy(_SENTINEL_OWNER_SECRETS)}
    adult_owner = {**copy.deepcopy(OWNER), "id": "fx-u-owner-adult", "email": "adult@fixtures.equinesync.invalid",
                   "minor_status": "adult"}
    adult_horse = {**HORSE, "id": "fx-h-2", "primary_owner_id": "fx-u-owner-adult"}

    async def run():
        listener = Listener()
        client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                                    serverSelectionTimeoutMS=5000, event_listeners=[listener])
        name = f"equinesync_test_p01i_{uuid.uuid4().hex[:8]}"
        mdb = client[name]
        try:
            await mdb.users.insert_many([dict(SUPPORT), copy.deepcopy(SECRET_USER), minor_owner, adult_owner])
            await mdb.barns.insert_one(dict(BARN))
            await mdb.horses.insert_many([dict(HORSE), dict(adult_horse)])
            await mdb.subscriptions.insert_one(dict(SUBSCRIPTION))
            listener.finds.clear()
            minor_view = await assist.horse_view(mdb, "fx-h-1")
            adult_view = await assist.horse_view(mdb, "fx-h-2")
            raw_owner = await hlg.horse_owner_user(mdb, dict(HORSE))
            return listener.finds, minor_view, adult_view, raw_owner
        finally:
            await client.drop_database(name)
            client.close()

    finds, minor_view, adult_view, raw_owner = asyncio.run(run())
    owner_finds = [f for f in finds if f["collection"] == "users" and f["filter"] == {"id": "fx-u-owner"}]
    assert owner_finds and all(f["projection"] == OWNER_LOOKUP_PROJECTION for f in owner_finds), owner_finds
    for f in [f for f in finds if f["collection"] == "users"]:
        _assert_safe_projection(f["projection"])
    assert minor_view["includes_minor_data"] is True
    assert adult_view["includes_minor_data"] is False
    assert raw_owner["minor_status"] == "minor_13_to_17" and not set(raw_owner).intersection(FORBIDDEN)
    assert SENTINEL not in repr((minor_view, adult_view, raw_owner))
