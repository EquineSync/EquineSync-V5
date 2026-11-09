"""Founder 14i (9 Nov 2026): EquineSync support access keeps its full FD-31 scope,
with the support-role check, a stated reason, a successful audit entry before
disclosure, and an optional ticket or incident reference.

Pins, over the real assist router with a fake audit store:

* CR-1 horse and facility reads are fail-closed like account and search
  (P01-E covers those two): the audit store refuses, so 503 and no data.
* CR-2 a lookup of an id that does not exist writes its row before the 404,
  and a refused row turns the 404 into 503: existence is never answered unaudited.
* CR-3 ``case_ref`` is stored as ``metadata.case_ref`` on every assist read
  when given, and left out when blank or omitted. It is never required.
* CR-4 an over-long or multi-line ``case_ref`` is refused (422) before any
  record is read or any row written.
* CR-5 the assist screen's registered editor accepts ``caseRef`` and still
  refuses unknown form fields.
* CR-6 with break-glass on, a horse or facility refused for want of a grant
  writes a ``denied`` row before the 403 (so 403 against 404 is not an
  unaudited existence answer), and a refused row turns the 403 into 503.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from privileged_session_support import proven_verdict  # noqa: E402
from test_owner_sees_everything import _RichDB  # noqa: E402

from core import audit  # noqa: E402
from core import break_glass  # noqa: E402
from core import platform_assist as assist_core  # noqa: E402
from core import recovery_admin_editors as editors  # noqa: E402
from routes.admin_portal import build_router  # noqa: E402

SUP = {"id": "es-sup", "role": "horse_owner", "platform_role": "support_admin", "barn_id": "hq",
       "email": "sup@equinesync.test", "full_name": "Support", "_privileged_session": proven_verdict()}
MARKER = "private-detail-must-not-leak"
REASON = "owner asked for help with billing"


class _Ack:
    acknowledged = True
    inserted_id = "x"


class _AuditColl:
    def __init__(self):
        self.rows: List[Dict[str, Any]] = []
        self.fail = False
        self.calls = 0

    async def insert_one(self, doc):
        self.calls += 1
        if self.fail:
            raise RuntimeError("audit store down")
        self.rows.append(dict(doc))
        return _Ack()

    def by_action(self, action):
        return [r for r in self.rows if r["action"] == action]


@pytest.fixture
def store(monkeypatch):
    coll = _AuditColl()
    monkeypatch.setattr(audit, "db", SimpleNamespace(audit_log=coll))
    monkeypatch.setattr(break_glass, "enabled", lambda *a, **k: False)
    audit.reset_health_for_tests()
    yield coll
    audit.reset_health_for_tests()


@pytest.fixture
def views(monkeypatch):
    """Assist views that hold a marker, so a leak would show in the response."""
    found = {"user": True, "horse": True, "barn": True}

    async def account_view(db, user_id):
        return {"user": {"id": user_id, "note": MARKER}, "includes_minor_data": False} if found["user"] else None

    async def horse_view(db, horse_id):
        return ({"horse": {"id": horse_id, "barn_id": "b1", "note": MARKER}, "includes_minor_data": False}
                if found["horse"] else None)

    async def facility_view(db, barn_id):
        return ({"barn": {"id": barn_id, "note": MARKER}, "member_count": 2, "horse_count": 3,
                 "includes_minor_data": False} if found["barn"] else None)

    async def search_accounts(db, q):
        return [{"id": "u1", "note": MARKER}]

    monkeypatch.setattr(assist_core, "account_view", account_view)
    monkeypatch.setattr(assist_core, "horse_view", horse_view)
    monkeypatch.setattr(assist_core, "facility_view", facility_view)
    monkeypatch.setattr(assist_core, "search_accounts", search_accounts)
    return found


def _client(horses=()) -> TestClient:
    db = _RichDB()
    db.users.rows.append(dict(SUP))
    db.horses.rows.extend(dict(h) for h in horses)

    async def get_current_user():
        return dict(SUP)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


READS = [("accounts", "u1", "account"), ("horses", "h1", "horse"), ("facilities", "b1", "facility")]


@pytest.mark.parametrize("path,target,scope", READS[1:])
def test_cr1_horse_and_facility_reads_disclose_nothing_when_audit_fails(store, views, path, target, scope):
    store.fail = True
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}", params={"reason": REASON})
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "audit_unavailable"
    assert r.json()["detail"]["action"] == f"admin.assist.read.{scope}"
    # The row was attempted (and refused) before anything was returned.
    assert MARKER not in r.text and store.calls == 1 and store.rows == []


@pytest.mark.parametrize("path,target,scope", READS)
def test_cr2_a_missing_id_is_recorded_before_the_404_and_refused_without_its_row(store, views, path, target, scope):
    views.update({"user": False, "horse": False, "barn": False})
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}",
                      params={"reason": REASON, "case_ref": "INC-77"})
    assert r.status_code == 404, r.text
    rows = store.by_action(f"admin.assist.read.{scope}")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "not_found" and rows[0]["status_code"] == 404
    assert rows[0]["resource_id"] == target
    assert rows[0]["metadata"]["reason"] == REASON and rows[0]["metadata"]["case_ref"] == "INC-77"
    # Nothing about the target beyond the id asked for (lead, 9 Nov).
    assert set(rows[0]["metadata"]) == {"reason", "decision", "includes_minor_data", "operator_platform_role",
                                        "case_ref"}
    assert rows[0]["metadata"]["includes_minor_data"] is False and MARKER not in str(rows[0])

    store.rows.clear()
    store.fail = True
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}", params={"reason": REASON})
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "audit_unavailable" and store.rows == []


@pytest.mark.parametrize("path,target,scope", READS)
def test_cr3_case_ref_is_recorded_when_given(store, views, path, target, scope):
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}",
                      params={"reason": REASON, "case_ref": "  ST-1042  "})
    assert r.status_code == 200, r.text
    rows = store.by_action(f"admin.assist.read.{scope}")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "success" and rows[0]["metadata"]["case_ref"] == "ST-1042"
    assert rows[0]["metadata"]["reason"] == REASON


def test_cr3_search_records_case_ref_too(store, views):
    r = _client().get("/api/admin/portal/assist/search", params={"q": "u1", "case_ref": "ST-1042"})
    assert r.status_code == 200, r.text
    assert store.by_action("admin.assist.read.search")[0]["metadata"]["case_ref"] == "ST-1042"


@pytest.mark.parametrize("params", [{}, {"case_ref": ""}, {"case_ref": "   "}])
@pytest.mark.parametrize("path,target,scope", READS)
def test_cr3_case_ref_is_never_required(store, views, path, target, scope, params):
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}", params={"reason": REASON, **params})
    assert r.status_code == 200, r.text
    rows = store.by_action(f"admin.assist.read.{scope}")
    assert len(rows) == 1 and "case_ref" not in rows[0]["metadata"]


@pytest.mark.parametrize("bad", ["x" * 121, "ST-1\nforged line", "ST-1\x00", "ST-1\u2028forged", "ST-\u202e1",
                                 "ST-\u00851", "ST-\u200b1"])
@pytest.mark.parametrize("path,target,scope", READS)
def test_cr4_a_bad_case_ref_is_refused_before_any_read(store, views, monkeypatch, path, target, scope, bad):
    def must_not_run(*a, **k):
        raise AssertionError("the record was read before the reference was checked")

    for name in ("account_view", "horse_view", "facility_view", "search_accounts"):
        monkeypatch.setattr(assist_core, name, must_not_run)
    r = _client().get(f"/api/admin/portal/assist/{path}/{target}", params={"reason": REASON, "case_ref": bad})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "assist_case_ref_invalid"
    assert store.rows == []


@pytest.mark.parametrize("bad", ["x" * 121, "ST-\u202e1"])
def test_cr4_search_refuses_a_bad_case_ref_too(store, views, monkeypatch, bad):
    def must_not_run(*a, **k):
        raise AssertionError("the search ran before the reference was checked")

    monkeypatch.setattr(assist_core, "search_accounts", must_not_run)
    r = _client().get("/api/admin/portal/assist/search", params={"q": "u1", "case_ref": bad})
    assert r.status_code == 422 and store.rows == []


def test_cr4_the_limit_is_inclusive():
    assert assist_core.clean_case_ref("x" * assist_core.CASE_REF_MAX) == "x" * assist_core.CASE_REF_MAX
    assert assist_core.clean_case_ref(None) is None


def test_cr5_the_assist_editor_accepts_case_ref_and_nothing_unregistered():
    form = {"kind": "horses", "targetId": "h1", "reason": REASON, "caseRef": "ST-1042"}
    editors.validate_payload("admin_assist_editor", {"form": form})
    with pytest.raises(HTTPException):
        editors.validate_payload("admin_assist_editor", {"form": {**form, "ticketSecret": "x"}})


@pytest.fixture
def glass(store, monkeypatch):
    monkeypatch.setattr(break_glass, "enabled", lambda *a, **k: True)
    return store


HORSE = {"id": "h1", "barn_id": "b1", "name": "Ash"}


@pytest.mark.parametrize("path,target,scope,horses", [
    ("horses", "h1", "horse", [HORSE]),
    ("facilities", "b1", "facility", []),
])
def test_cr6_a_break_glass_refusal_is_recorded_before_the_403(glass, views, path, target, scope, horses):
    r = _client(horses).get(f"/api/admin/portal/assist/{path}/{target}",
                            params={"reason": REASON, "case_ref": "INC-9"})
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "break_glass_required"
    rows = glass.by_action(f"admin.assist.read.{scope}")
    assert len(rows) == 1 and rows[0]["outcome"] == "denied" and rows[0]["status_code"] == 403
    assert rows[0]["resource_id"] == target and rows[0]["metadata"]["case_ref"] == "INC-9"
    assert rows[0]["metadata"]["reason"] == REASON
    assert set(rows[0]["metadata"]) == {"reason", "decision", "includes_minor_data", "operator_platform_role",
                                        "case_ref"}
    assert MARKER not in r.text

    glass.rows.clear()
    glass.fail = True
    r = _client(horses).get(f"/api/admin/portal/assist/{path}/{target}", params={"reason": REASON})
    assert r.status_code == 503 and glass.rows == []


def test_cr6_a_missing_horse_with_break_glass_on_is_recorded_before_the_404(glass, views):
    r = _client().get("/api/admin/portal/assist/horses/nope", params={"reason": REASON})
    assert r.status_code == 404, r.text
    rows = glass.by_action("admin.assist.read.horse")
    assert len(rows) == 1 and rows[0]["outcome"] == "not_found" and rows[0]["resource_id"] == "nope"
