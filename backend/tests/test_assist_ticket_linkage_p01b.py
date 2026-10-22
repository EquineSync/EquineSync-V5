"""P01-B (ADM-004): a person's support tickets appear once on their account (APG-00 finding S5).

The one live intake path, ``POST /api/support/tickets`` (routes/support.py, the
pilot support form), stores the requester as ``submitter_user_id``. The Assist
account view joined tickets on ``user_id`` / ``created_by_user_id`` /
``requester_user_id``, which no writer sets, so FX-T-NEW never appeared on the
account that raised it. P01-B makes ``submitter_user_id`` the canonical
requester field, keeps the three legacy names as read-only aliases, and makes
the canonical field decide when a row carries more than one.

Cases (TL-1..TL-7):
  TL-1 FX-T-NEW: a ticket created through the real support router appears exactly
       once on its requester's account view.
  TL-2 FX-T-OTHER: a same-named other person's ticket does not appear on the first
       account, and appears once on the other.
  TL-3 legacy rows carrying only user_id / created_by_user_id / requester_user_id
       each appear once on the right account.
  TL-4 a row carrying the canonical field and a legacy field for the same person
       appears once; a row whose canonical field names someone else is excluded
       even when a legacy field names this person (canonical wins).
  TL-5 the ticket read is unchanged in shape: no _id, scrub still redacts
       Stripe-shaped identifiers in ticket text; the query is a $or over the four
       requester fields.
  TL-6 real MongoDB: the same rows through the real query; the command listener
       shows the filter; each expected ticket once, none of the excluded ones.
  TL-7 ticket_requester_id precedence table.
  TL-8 (Codex R-413-01) 199 / 200 / 201 conflicting rows ahead of one valid
       canonical and one valid legacy ticket: both still appear.
  TL-9 the 200-ticket cap counts eligible tickets only: 201 eligible returns the
       first 200; one conflict plus 200 eligible returns 200; 199 returns 199.
  TL-10 real MongoDB: the same boundary and cap cases.
"""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_assist_query_projection_p01a import _Rec, _captured_audit  # noqa: E402
from test_owner_sees_everything import _RichDB  # noqa: E402

from core import platform_assist as assist  # noqa: E402
from routes import support as support_routes  # noqa: E402
from routes.admin_portal import build_router as build_admin_router  # noqa: E402

__all__ = ["_captured_audit"]

SUPPORT = {"id": "fx-p-sup", "role": "horse_owner", "platform_role": "support_admin", "_privileged_session": proven_verdict(), "barn_id": "fx-b-hq",
           "email": "support@fixtures.equinesync.invalid", "full_name": "Fixture Support"}
# FX-U-OWNER-LOCKED and the two same-named people from APG-00_FIXTURES.md.
OWNER_LOCKED = {"id": "fx-u-owner-locked", "role": "horse_owner", "role_status": "locked", "barn_id": "fx-b-1",
                "email": "locked@fixtures.equinesync.invalid", "full_name": "Fixture Locked Owner",
                "password_hash": "SENTINEL-locked-password_hash-DO-NOT-RETURN"}
SAME_1 = {"id": "fx-u-same-1", "role": "horse_owner", "barn_id": "fx-b-1",
          "email": "same1@fixtures.equinesync.invalid", "full_name": "Fixture Same Name"}
SAME_2 = {"id": "fx-u-same-2", "role": "horse_owner", "barn_id": "fx-b-2",
          "email": "same2@fixtures.equinesync.invalid", "full_name": "Fixture Same Name"}
BARNS = [{"id": "fx-b-1", "name": "Fixture Barn 1", "status": "active"},
         {"id": "fx-b-2", "name": "Fixture Barn 2", "status": "active"}]
TICKET_BODY = {"category": "access", "severity": "high", "subject": "Dashboard denied after login",
               "message": "Role home showed the wrong facility; billing cus_1234567890abcdef is on file.",
               "page_url": "https://app.equine-sync.com/dashboard/owner", "device_context": "pytest",
               "preferred_contact": "email"}


class _Inserting:
    """The shared fake's insert_one returns None; the real support route needs ``inserted_id``."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def insert_one(self, doc):
        row = copy.deepcopy(doc)
        row["_id"] = ObjectId()
        self._inner.rows.append(row)
        return SimpleNamespace(inserted_id=row["_id"])


def _db(record: bool = False):
    db = _RichDB()
    db.users.rows += [dict(SUPPORT), copy.deepcopy(OWNER_LOCKED), dict(SAME_1), dict(SAME_2)]
    db.barns.rows += [dict(b) for b in BARNS]
    log: List[Any] = []
    colls = object.__getattribute__(db, "_colls")
    tickets = _Inserting(db["support_tickets"])
    colls["support_tickets"] = _Rec(tickets, log) if record else tickets
    return db, log


def _support_client(db, who: Dict[str, Any]) -> TestClient:
    async def get_current_user():
        return dict(who)

    app = FastAPI()
    app.include_router(support_routes.build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _admin_client(db) -> TestClient:
    async def get_current_user():
        return dict(SUPPORT)

    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def _raise_ticket(db, who: Dict[str, Any]) -> str:
    r = _support_client(db, who).post("/api/support/tickets", json=TICKET_BODY)
    assert r.status_code == 201, r.text
    return r.json()["ticket"]["id"]


def _account_ticket_ids(db, user_id: str) -> List[str]:
    r = _admin_client(db).get(f"/api/admin/portal/assist/accounts/{user_id}?reason=ticket%20FX-T-NEW")
    assert r.status_code == 200, r.text
    return [t["id"] for t in r.json()["support_tickets"]]


# ---------------------------------------------------------------------------
# TL-1 / TL-2: through the real intake route and the real admin-portal router
# ---------------------------------------------------------------------------

def test_tl1_a_ticket_raised_through_the_support_route_appears_once_on_its_account(_captured_audit):
    db, _log = _db()
    tid = _raise_ticket(db, OWNER_LOCKED)
    stored = db.support_tickets.rows[0]
    assert stored["submitter_user_id"] == "fx-u-owner-locked" and stored["source"] == "pilot_support_form"
    assert not any(k in stored for k in assist.TICKET_REQUESTER_LEGACY_FIELDS), "the writer sets only the canonical field"
    assert _account_ticket_ids(db, "fx-u-owner-locked") == [tid]
    body = _admin_client(db).get("/api/admin/portal/assist/accounts/fx-u-owner-locked?reason=ticket%20FX-T-NEW").json()
    ticket = body["support_tickets"][0]
    assert ticket["submitter_user_id"] == "fx-u-owner-locked" and "_id" not in ticket
    assert "SENTINEL" not in repr(body)


def test_tl2_a_same_named_persons_ticket_is_not_on_the_other_account(_captured_audit):
    db, _log = _db()
    t1 = _raise_ticket(db, SAME_1)
    t2 = _raise_ticket(db, SAME_2)
    assert _account_ticket_ids(db, "fx-u-same-1") == [t1]
    assert _account_ticket_ids(db, "fx-u-same-2") == [t2]
    assert _account_ticket_ids(db, "fx-u-owner-locked") == []


# ---------------------------------------------------------------------------
# TL-3 / TL-4: legacy rows and precedence
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field", assist.TICKET_REQUESTER_LEGACY_FIELDS)
def test_tl3_a_legacy_row_appears_once_on_the_right_account(field, _captured_audit):
    db, _log = _db()
    db.support_tickets.rows.append({"id": f"t-legacy-{field}", field: "fx-u-same-1", "barn_id": "fx-b-1",
                                    "status": "open", "subject": "legacy"})
    assert _account_ticket_ids(db, "fx-u-same-1") == [f"t-legacy-{field}"]
    assert _account_ticket_ids(db, "fx-u-same-2") == []


def test_tl4_canonical_field_decides_and_a_row_appears_once(_captured_audit):
    db, _log = _db()
    db.support_tickets.rows += [
        {"id": "t-both-same", "submitter_user_id": "fx-u-same-1", "user_id": "fx-u-same-1", "barn_id": "fx-b-1",
         "status": "open"},
        {"id": "t-contradictory", "submitter_user_id": "fx-u-same-2", "user_id": "fx-u-same-1",
         "requester_user_id": "fx-u-same-1", "barn_id": "fx-b-2", "status": "open"},
        {"id": "t-all-legacy", "user_id": "fx-u-same-1", "created_by_user_id": "fx-u-same-1",
         "requester_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
    ]
    assert _account_ticket_ids(db, "fx-u-same-1") == ["t-both-same", "t-all-legacy"]
    assert _account_ticket_ids(db, "fx-u-same-2") == ["t-contradictory"]


# ---------------------------------------------------------------------------
# TL-5: the read itself
# ---------------------------------------------------------------------------

def test_tl5_query_shape_projection_and_scrub(_captured_audit):
    db, log = _db(record=True)
    tid = _raise_ticket(db, OWNER_LOCKED)
    body = _admin_client(db).get("/api/admin/portal/assist/accounts/fx-u-owner-locked?reason=ticket%20FX-T-NEW").json()
    reads = [(q, proj) for coll, op, q, proj in log if coll == "support_tickets" and op == "find"]
    assert reads == [({"$or": [{f: "fx-u-owner-locked"} for f in assist.TICKET_REQUESTER_FIELDS]}, {"_id": 0})]
    assert assist.TICKET_REQUESTER_FIELDS[0] == "submitter_user_id"
    ticket = body["support_tickets"][0]
    assert ticket["id"] == tid and "_id" not in ticket
    assert "cus_1234567890abcdef" not in repr(body) and "[stripe_id_redacted]" in ticket["description"]


# ---------------------------------------------------------------------------
# TL-7: precedence table
# ---------------------------------------------------------------------------

def test_tl7_requester_precedence():
    f = assist.ticket_requester_id
    assert f({"submitter_user_id": "a", "user_id": "b", "created_by_user_id": "c", "requester_user_id": "d"}) == "a"
    assert f({"user_id": "b", "created_by_user_id": "c", "requester_user_id": "d"}) == "b"
    assert f({"created_by_user_id": "c", "requester_user_id": "d"}) == "c"
    assert f({"requester_user_id": "d"}) == "d"
    assert f({"submitter_user_id": "", "user_id": "b"}) == "b", "an empty canonical value does not claim the row"
    assert f({"subject": "no requester"}) is None and f({}) is None and f(None) is None


# ---------------------------------------------------------------------------
# TL-6: real MongoDB
# ---------------------------------------------------------------------------

def test_tl6_real_mongodb_returns_each_ticket_once_and_excludes_the_others(_require_mongo):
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

    rows = [
        {"id": "t-canonical", "submitter_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "new"},
        {"id": "t-user_id", "user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
        {"id": "t-created_by", "created_by_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
        {"id": "t-requester", "requester_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"},
        {"id": "t-both", "submitter_user_id": "fx-u-same-1", "user_id": "fx-u-same-1", "barn_id": "fx-b-1"},
        {"id": "t-contradictory", "submitter_user_id": "fx-u-same-2", "user_id": "fx-u-same-1", "barn_id": "fx-b-2"},
        {"id": "t-other", "submitter_user_id": "fx-u-same-2", "barn_id": "fx-b-2", "status": "new"},
    ]

    async def run():
        listener = Listener()
        client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                                    serverSelectionTimeoutMS=5000, event_listeners=[listener])
        name = f"equinesync_test_p01b_{uuid.uuid4().hex[:8]}"
        mdb = client[name]
        try:
            await mdb.users.insert_many([dict(SUPPORT), dict(SAME_1), dict(SAME_2)])
            await mdb.barns.insert_many([dict(b) for b in BARNS])
            await mdb.support_tickets.insert_many([dict(r) for r in rows])
            listener.finds.clear()
            v1 = await assist.account_view(mdb, "fx-u-same-1")
            v2 = await assist.account_view(mdb, "fx-u-same-2")
            return listener.finds, v1, v2
        finally:
            await client.drop_database(name)
            client.close()

    finds, v1, v2 = asyncio.run(run())
    ids1 = sorted(t["id"] for t in v1["support_tickets"])
    ids2 = sorted(t["id"] for t in v2["support_tickets"])
    assert ids1 == ["t-both", "t-canonical", "t-created_by", "t-requester", "t-user_id"]
    assert ids2 == ["t-contradictory", "t-other"]
    assert len(ids1) == len(set(ids1)) and len(ids2) == len(set(ids2))
    ticket_finds = [f for f in finds if f["collection"] == "support_tickets"]
    assert len(ticket_finds) == 2, ticket_finds
    assert [f["filter"] for f in ticket_finds] == [{"$or": [{x: uid} for x in assist.TICKET_REQUESTER_FIELDS]}
                                                   for uid in ("fx-u-same-1", "fx-u-same-2")]
    assert all(f["projection"] == {"_id": 0} for f in ticket_finds)
    assert all("_id" not in t for t in v1["support_tickets"] + v2["support_tickets"])


# ---------------------------------------------------------------------------
# TL-8 / TL-9 / TL-10: the returned-ticket limit counts eligible tickets only (Codex R-413-01)
# ---------------------------------------------------------------------------

def _conflicting(n: int) -> List[Dict[str, Any]]:
    """Rows a $or on fx-u-same-1 matches (legacy user_id) but whose canonical field names someone else."""
    return [{"id": f"t-conflict-{i}", "submitter_user_id": "fx-u-same-2", "user_id": "fx-u-same-1",
             "barn_id": "fx-b-2", "status": "open"} for i in range(n)]


def _eligible(n: int, prefix: str = "t-ok") -> List[Dict[str, Any]]:
    return [{"id": f"{prefix}-{i}", "submitter_user_id": "fx-u-same-1", "barn_id": "fx-b-1", "status": "open"}
            for i in range(n)]


@pytest.mark.parametrize("conflicts", [199, 200, 201], ids=["199", "200", "201"])
def test_tl8_conflicting_rows_never_consume_the_limit(conflicts, _captured_audit):
    db, _log = _db()
    db.support_tickets.rows += _conflicting(conflicts)
    db.support_tickets.rows += [{"id": "t-valid-canonical", "submitter_user_id": "fx-u-same-1", "barn_id": "fx-b-1"},
                                {"id": "t-valid-legacy", "created_by_user_id": "fx-u-same-1", "barn_id": "fx-b-1"}]
    assert _account_ticket_ids(db, "fx-u-same-1") == ["t-valid-canonical", "t-valid-legacy"]
    ids2 = _account_ticket_ids(db, "fx-u-same-2")
    assert len(ids2) == min(conflicts, assist.TICKET_LIMIT) and len(set(ids2)) == len(ids2)


@pytest.mark.parametrize("conflicts,eligible,expected", [(0, 201, 200), (1, 200, 200), (0, 200, 200), (0, 199, 199)],
                         ids=["201-eligible", "1-conflict+200", "exactly-200", "199"])
def test_tl9_the_returned_ticket_cap_counts_eligible_tickets_only(conflicts, eligible, expected, _captured_audit):
    db, _log = _db()
    db.support_tickets.rows += _conflicting(conflicts) + _eligible(eligible)
    ids = _account_ticket_ids(db, "fx-u-same-1")
    assert len(ids) == expected and len(set(ids)) == expected
    assert ids == [f"t-ok-{i}" for i in range(expected)], "the first eligible tickets in cursor order"


def test_tl10_real_mongodb_boundary(_require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    async def run():
        client = AsyncIOMotorClient(os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                                    serverSelectionTimeoutMS=5000)
        name = f"equinesync_test_p01b_cap_{uuid.uuid4().hex[:8]}"
        mdb = client[name]
        results = {}
        try:
            await mdb.users.insert_many([dict(SUPPORT), dict(SAME_1), dict(SAME_2)])
            await mdb.barns.insert_many([dict(b) for b in BARNS])
            for conflicts in (199, 200, 201):
                await mdb.support_tickets.delete_many({})
                await mdb.support_tickets.insert_many(
                    _conflicting(conflicts)
                    + [{"id": "t-valid-canonical", "submitter_user_id": "fx-u-same-1", "barn_id": "fx-b-1"},
                       {"id": "t-valid-legacy", "created_by_user_id": "fx-u-same-1", "barn_id": "fx-b-1"}])
                v1 = await assist.account_view(mdb, "fx-u-same-1")
                v2 = await assist.account_view(mdb, "fx-u-same-2")
                results[f"conflicts_{conflicts}"] = (sorted(t["id"] for t in v1["support_tickets"]),
                                                     len(v2["support_tickets"]))
            await mdb.support_tickets.delete_many({})
            await mdb.support_tickets.insert_many(_conflicting(1) + _eligible(201))
            v1 = await assist.account_view(mdb, "fx-u-same-1")
            results["cap"] = [t["id"] for t in v1["support_tickets"]]
            return results
        finally:
            await client.drop_database(name)
            client.close()

    r = asyncio.run(run())
    for conflicts in (199, 200, 201):
        ids1, n2 = r[f"conflicts_{conflicts}"]
        assert ids1 == ["t-valid-canonical", "t-valid-legacy"], (conflicts, ids1)
        assert n2 == min(conflicts, assist.TICKET_LIMIT)
    assert len(r["cap"]) == assist.TICKET_LIMIT and len(set(r["cap"])) == assist.TICKET_LIMIT


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)
