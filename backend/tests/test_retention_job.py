"""Retention and deletion job (FD-2026-09-09-20): core/retention.py,
routes/retention.py, the lifespan loop, and the documents that describe them.

Fake-DB harness (the repo convention: no mocking of real Motor calls in real
tests): the community-help ``_DB`` records every collection written, so each
test proves both what the job removed and what it never touched.
"""
from __future__ import annotations

import asyncio
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from privileged_session_support import proven_verdict  # noqa: E402  (P01-D: the verdict the auth layer attaches)

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
if str(BACKEND / "tests") not in sys.path:
    sys.path.insert(0, str(BACKEND / "tests"))

from test_community_help import _DB, _capture_audit  # noqa: E402

from core import retention  # noqa: E402
from routes.retention import build_router  # noqa: E402

NOW = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)


def _ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat()


SUPER = {"id": "u-super", "email": "founder@example.com", "role": "admin", "platform_role": "super_admin", "_privileged_session": proven_verdict()}
PLATFORM = {"id": "u-platform", "email": "ops@example.com", "role": "admin", "platform_role": "platform_admin", "_privileged_session": proven_verdict()}
SUPPORT = {"id": "u-support", "email": "help@example.com", "role": "admin", "platform_role": "support_admin", "_privileged_session": proven_verdict()}
AUDITOR = {"id": "u-auditor", "email": "audit@example.com", "role": "admin", "platform_role": "read_only_auditor", "_privileged_session": proven_verdict()}
BARN_ADMIN = {"id": "u-barn", "email": "barn@example.com", "role": "admin", "barn_id": "barn-1"}


class _Storage:
    """Stub provider: records deletes; ``fail`` makes them raise."""

    def __init__(self, fail: bool = False):
        self.deleted: List[str] = []
        self.fail = fail

    def name(self) -> str:
        return "stub"

    async def delete(self, key: str) -> None:
        if self.fail:
            raise RuntimeError("bucket unreachable")
        self.deleted.append(key)


@pytest.fixture
def storage(monkeypatch) -> _Storage:
    stub = _Storage()
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    return stub


def _seeded() -> _DB:
    db = _DB()
    db.seed("health_documents", [
        {"id": "hd-old", "barn_id": "barn-1", "archived_at": _ago(31), "storage_key": "barn-1/doc/old.pdf",
         "notes": "coggins"},
        {"id": "hd-fresh", "barn_id": "barn-1", "archived_at": _ago(5), "storage_key": "barn-1/doc/fresh.pdf"},
        {"id": "hd-live", "barn_id": "barn-1", "notes": "still active"},
    ])
    db.seed("owner_media_updates", [
        {"id": "omu-old", "barn_id": "barn-2", "user_id": "u-owner", "archived_at": _ago(45)},
    ])
    db.seed("owner_updates", [
        {"id": "ou-old", "barn_id": "barn-1", "status": "archived", "archived_at": _ago(40), "archived_by": "u-barn"},
    ])
    db.seed("expenses", [
        {"id": "exp-archived", "barn_id": "barn-1", "archived_at": _ago(400), "created_at": _ago(400)},
    ])
    db.seed("users", [
        {"id": "u-gone", "account_status": "deleted", "deleted_at": _ago(91), "barn_id": "barn-1",
         "email": "deleted-u-gone@deleted.equinesync.invalid"},
        {"id": "u-recent", "account_status": "deleted", "deleted_at": _ago(10), "barn_id": "barn-1"},
        {"id": "u-active", "account_status": "active", "barn_id": "barn-1"},
    ])
    db.seed("refresh_tokens", [
        {"user_id": "u-gone", "token_hash": "a"}, {"user_id": "u-gone", "token_hash": "b"},
        {"user_id": "u-active", "token_hash": "c"},
    ])
    db.seed("notifications", [{"id": "n-1", "user_id": "u-gone"}, {"id": "n-2", "user_id": "u-recent"}])
    db.seed("notification_preferences", [{"user_id": "u-gone", "email": False}])
    db.seed("audit_log", [
        {"id": "al-ancient", "ts": (NOW - timedelta(days=8 * 365)).isoformat(), "action": "login"},
        {"id": "al-recent", "ts": _ago(3), "action": "login"},
    ])
    db.seed("billing_actions", [
        {"id": "ba-ancient", "created_at": (NOW - timedelta(days=8 * 365)).isoformat(), "kind": "refund"},
    ])
    return db


def _run(db: _DB, **kwargs) -> Dict[str, Any]:
    return asyncio.run(retention.run_retention_job(db, now=NOW, **kwargs))


def _ids(db: _DB, name: str) -> List[str]:
    return sorted(str(r.get("id") or r.get("token_hash")) for r in db[name].rows)


# ---------------------------------------------------------------------------
# Policy shape
# ---------------------------------------------------------------------------

def test_collection_lists_match_the_feature_module_registry_and_keep_legal_records_apart():
    backlog = (BACKEND / "routes" / "backlog.py").read_text(encoding="utf-8")
    registry = set(re.findall(r'_module\(\s*"[a-z0-9-]+",\s*"[^"]+",\s*"[^"]+",\s*"([a-z_]+)"', backlog))
    assert registry, "feature-module registry not found"
    soft = set(retention.SOFT_DELETE_COLLECTIONS)
    legal = set(retention.LEGAL_RECORD_COLLECTIONS)
    # Every soft-delete collection is a registry collection, owner updates, or
    # one of the document classes outside the backlog registry (the provider
    # document uploads of core/provider_documents.py and the owner horse
    # documents of core/horse_documents.py, G1 A9), or the stored photos of
    # core/media_attachments.py (FU-HLC-01), and every registry collection
    # lands in exactly one of the two lists.
    assert soft - registry == {"owner_updates", "provider_documents", "horse_documents", "media_attachments"}
    assert registry <= (soft | legal), sorted(registry - soft - legal)
    assert not (soft & legal)
    # The legal list carries the financial and signed registry collections
    # plus the ledgers and the audit trail the register names.
    assert {"expenses", "payment_profiles", "recurring_billing_rules", "time_clock_entries", "digital_forms"} <= legal
    assert {"audit_log", "billing_actions", "provider_billing_actions"} <= legal
    assert retention.LEGAL_RECORD_COLLECTIONS["audit_log"] == "ts"
    assert (retention.SOFT_DELETE_RECOVERY_DAYS, retention.DELETED_ACCOUNT_PURGE_DAYS) == (30, 90)
    assert retention.LEGAL_RECORD_RETENTION_DAYS == 7 * 365 + 2


def test_owner_update_archive_and_module_archive_both_stamp_archived_at():
    backlog = (BACKEND / "routes" / "backlog.py").read_text(encoding="utf-8")
    owner_updates = (BACKEND / "routes" / "owner_updates.py").read_text(encoding="utf-8")
    assert '"archived_at": _now_iso()' in backlog
    assert '"status": "archived", "archived_at": now' in owner_updates


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

def test_dry_run_reports_every_window_and_removes_nothing(monkeypatch, storage):
    db = _seeded()
    captured = _capture_audit(monkeypatch)
    run = _run(db)

    assert run["mode"] == "dry_run"
    soft = run["phases"]["soft_delete_recovery_expired"]["collections"]
    assert soft["health_documents"]["candidates"] == 1 and soft["health_documents"]["purged"] == 1
    assert soft["health_documents"]["objects_deleted"] == 1
    assert soft["owner_media_updates"]["purged"] == 1 and soft["owner_updates"]["purged"] == 1
    assert "expenses" not in soft  # legal record, seven-year window
    accounts = run["phases"]["deleted_accounts"]
    assert accounts["candidates"] == 1 and accounts["purged"] == 1
    assert accounts["rows_removed"] == {"refresh_tokens": 2, "notifications": 1, "notification_preferences": 1,
                                        "inbox_connections": 0, "inbox_oauth_states": 0, "inbox_candidates": 0, "inbox_imports": 0}
    legal = run["phases"]["legal_records_expired"]["collections"]
    assert legal["audit_log"]["purged"] == 1 and legal["billing_actions"]["purged"] == 1
    assert legal["expenses"]["purged"] == 0  # archived 400 days ago is well inside seven years
    # hd-old, omu-old, ou-old, u-gone, al-ancient, ba-ancient
    assert run["totals"] == {"candidates": 6, "held": 0, "purged": 6, "objects_deleted": 1, "object_failures": 0}

    # Nothing left the database or the bucket; only the run record was written.
    assert db.written == {retention.RUNS_COLLECTION}
    assert storage.deleted == []
    assert _ids(db, "health_documents") == ["hd-fresh", "hd-live", "hd-old"]
    assert _ids(db, "refresh_tokens") == ["a", "b", "c"]
    assert [c["action"] for c in captured] == ["retention.dry_run_completed"]
    assert captured[0]["metadata"]["mode"] == "dry_run"


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------

def test_apply_removes_expired_rows_objects_first_and_audits_ids_not_content(monkeypatch, storage):
    db = _seeded()
    captured = _capture_audit(monkeypatch)
    run = _run(db, apply=True, actor=SUPER)

    assert run["mode"] == "apply"
    assert _ids(db, "health_documents") == ["hd-fresh", "hd-live"]
    assert storage.deleted == ["barn-1/doc/old.pdf"]
    assert _ids(db, "owner_media_updates") == [] and _ids(db, "owner_updates") == []
    assert _ids(db, "expenses") == ["exp-archived"]
    assert _ids(db, "audit_log") == ["al-recent"] and _ids(db, "billing_actions") == []

    # The deleted account: personal rows gone, tombstone kept and stamped,
    # the recently deleted and the active accounts untouched.
    assert _ids(db, "refresh_tokens") == ["c"]
    assert _ids(db, "notifications") == ["n-2"]
    assert db.notification_preferences.rows == []
    gone = next(r for r in db.users.rows if r["id"] == "u-gone")
    assert gone["retention_purged_at"] and gone["email"].startswith("deleted-")
    assert "retention_purged_at" not in next(r for r in db.users.rows if r["id"] == "u-recent")
    assert len(db.users.rows) == 3

    actions = [c["action"] for c in captured]
    # health_documents, owner_media_updates, owner_updates, audit_log, billing_actions
    assert actions.count("retention.purged") == 5
    assert actions.count("retention.account_purged") == 1
    assert actions[-1] == "retention.run_completed"
    purged = next(c for c in captured
                  if c["action"] == "retention.purged" and c["resource_id"] == "health_documents")
    assert purged["metadata"]["record_ids"] == ["hd-old"] and purged["metadata"]["count"] == 1
    assert "notes" not in str(purged["metadata"]) and "coggins" not in str(purged["metadata"])
    account = next(c for c in captured if c["action"] == "retention.account_purged")
    assert account["resource_id"] == "u-gone" and account["user"] == SUPER
    assert account["metadata"]["rows_removed"] == {
        "refresh_tokens": 2, "notifications": 1, "notification_preferences": 1, "inbox_connections": 0, "inbox_oauth_states": 0, "inbox_candidates": 0, "inbox_imports": 0}

    # A second run finds nothing: the job is idempotent.
    again = _run(db, apply=True, actor=SUPER)
    assert again["totals"]["purged"] == 0 and again["totals"]["candidates"] == 0


def test_provider_documents_are_purged_object_first_thirty_days_after_archive(monkeypatch, storage):
    """PR #70 follow-up: an archived provider document (core/provider_documents.py)
    is on the soft-delete list, so its R2 object goes first and the row thirty
    days after ``archived_at``; a fresh archive and a live document are untouched."""
    captured = _capture_audit(monkeypatch)
    db = _seeded()
    db.seed("provider_documents", [
        {"id": "pd-old", "barn_id": "barn-1", "horse_id": "h-1", "provider_user_id": "u-vet",
         "archived_at": _ago(31), "storage_key": "barn-1/document/h-1/old-report.pdf", "kind": "vet_report"},
        {"id": "pd-fresh", "barn_id": "barn-1", "horse_id": "h-1", "provider_user_id": "u-vet",
         "archived_at": _ago(2), "storage_key": "barn-1/document/h-1/fresh-report.pdf", "kind": "vet_report"},
        {"id": "pd-live", "barn_id": "barn-1", "horse_id": "h-1", "provider_user_id": "u-vet",
         "storage_key": "barn-1/document/h-1/live-report.pdf", "kind": "lab_result"},
    ])
    assert "provider_documents" in retention.SOFT_DELETE_COLLECTIONS

    dry = _run(db)
    docs = dry["phases"]["soft_delete_recovery_expired"]["collections"]["provider_documents"]
    assert (docs["candidates"], docs["purged"], docs["objects_deleted"]) == (1, 1, 1)
    assert _ids(db, "provider_documents") == ["pd-fresh", "pd-live", "pd-old"]
    assert storage.deleted == []

    run = _run(db, apply=True)
    docs = run["phases"]["soft_delete_recovery_expired"]["collections"]["provider_documents"]
    assert (docs["purged"], docs["objects_deleted"], docs["object_failures"]) == (1, 1, 0)
    assert "barn-1/document/h-1/old-report.pdf" in storage.deleted
    assert "barn-1/document/h-1/fresh-report.pdf" not in storage.deleted
    assert "barn-1/document/h-1/live-report.pdf" not in storage.deleted
    assert _ids(db, "provider_documents") == ["pd-fresh", "pd-live"]
    purged = [e for e in captured if e.get("action") == "retention.purged"
              and e.get("resource_id") == "provider_documents"]
    assert len(purged) == 1
    meta = purged[0]["metadata"]
    assert meta["record_ids"] == ["pd-old"] and meta["objects_deleted"] == 1
    assert "old-report" not in str(meta) and "vet_report" not in str(meta)


def test_object_delete_failure_keeps_the_row_for_the_next_run(monkeypatch):
    stub = _Storage(fail=True)
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    db = _seeded()
    _capture_audit(monkeypatch)
    run = _run(db, apply=True)
    docs = run["phases"]["soft_delete_recovery_expired"]["collections"]["health_documents"]
    assert docs == {"candidates": 1, "held": 0, "purged": 0, "objects_deleted": 0, "object_failures": 1}
    assert "hd-old" in _ids(db, "health_documents")
    assert run["totals"]["object_failures"] == 1


def test_batch_limit_bounds_each_collection_per_run(monkeypatch, storage):
    db = _DB()
    db.seed("group_messages", [{"id": f"gm-{i}", "barn_id": "b", "archived_at": _ago(60)} for i in range(7)])
    _capture_audit(monkeypatch)
    first = _run(db, apply=True, limit=3)
    assert first["phases"]["soft_delete_recovery_expired"]["collections"]["group_messages"]["purged"] == 3
    assert len(db.group_messages.rows) == 4
    second = _run(db, apply=True, limit=3)
    assert second["totals"]["purged"] == 3
    assert _run(db, apply=True, limit=3)["totals"]["purged"] == 1


# ---------------------------------------------------------------------------
# Legal holds
# ---------------------------------------------------------------------------

def test_legal_hold_blocks_every_pass_by_record_user_or_barn_and_lifts_only_once(monkeypatch, storage):
    db = _seeded()
    captured = _capture_audit(monkeypatch)
    place = retention.place_legal_hold
    asyncio.run(place(db, reference="Notice 2026-14", reason="Litigation hold on the coggins document",
                      scope={"collection": "health_documents", "record_id": "hd-old"}, placed_by=SUPPORT))
    asyncio.run(place(db, reference="Notice 2026-15", reason="Regulator request for a former member",
                      scope={"user_id": "u-gone"}, placed_by=PLATFORM))
    barn_hold = asyncio.run(place(db, reference="Notice 2026-16", reason="Dispute with barn 2",
                                  scope={"barn_id": "barn-2"}, placed_by=SUPER))

    run = _run(db, apply=True, actor=SUPER)
    soft = run["phases"]["soft_delete_recovery_expired"]["collections"]
    # Held rows are counted, not listed, and take no place in the batch.
    assert soft["health_documents"] == {"candidates": 0, "held": 1, "purged": 0, "objects_deleted": 0,
                                        "object_failures": 0}
    assert soft["owner_media_updates"]["held"] == 1 and soft["owner_media_updates"]["candidates"] == 0
    assert soft["owner_updates"]["purged"] == 1  # barn-1, no hold
    accounts = run["phases"]["deleted_accounts"]
    assert accounts["held"] == 1 and accounts["purged"] == 0 and "u-gone" in _ids(db, "users")
    assert _ids(db, "refresh_tokens") == ["a", "b", "c"]
    assert storage.deleted == []
    assert run["totals"]["held"] == 3 and run["active_legal_holds"] == 3

    # Lift the barn hold: the owner media update is removed on the next run,
    # the record-id and user-id holds still stand.
    lifted = asyncio.run(retention.lift_legal_hold(db, barn_hold["id"], lifted_by=SUPER, note="Settled"))
    assert lifted["status"] == "lifted" and lifted["lifted_by_user_id"] == "u-super"
    with pytest.raises(retention.LegalHoldError):
        asyncio.run(retention.lift_legal_hold(db, barn_hold["id"], lifted_by=SUPER))
    run2 = _run(db, apply=True, actor=SUPER)
    assert run2["phases"]["soft_delete_recovery_expired"]["collections"]["owner_media_updates"]["purged"] == 1
    assert run2["totals"]["held"] == 2
    actions = [c["action"] for c in captured]
    assert actions.count("retention.legal_hold.placed") == 3 and actions.count("retention.legal_hold.lifted") == 1


def _projecting(db: _DB, name: str) -> None:
    """Make ``db[name].find`` honour an inclusion projection, as Motor does, so
    a field the job forgets to project cannot match a hold in this harness."""
    coll = db[name]
    plain_find = coll.find

    def find(query=None, projection=None):
        cursor = plain_find(query, projection)
        if projection:
            keep = {field for field, on in projection.items() if on}
            cursor.rows = [{k: v for k, v in row.items() if k in keep} for row in cursor.rows]
        return cursor

    coll.find = find


def test_a_user_hold_keeps_that_persons_own_audit_rows_whatever_barn_they_sit_under(monkeypatch, storage):
    from core.audit import PLATFORM_AUDIT_BARN_ID

    _capture_audit(monkeypatch)  # the job's own audit rows go to the stub, never to a real database
    db = _DB()
    ancient = (NOW - timedelta(days=8 * 365)).isoformat()
    db.seed("audit_log", [
        # The held person acted (filed under the platform barn since #1299).
        {"id": "al-actor", "ts": ancient, "barn_id": PLATFORM_AUDIT_BARN_ID, "actor_user_id": "u-held",
         "action": "rider_health.data.delete", "resource_type": "rider_health", "resource_id": "rh-1"},
        # Someone acted on the held person's account.
        {"id": "al-subject", "ts": ancient, "barn_id": "barn-1", "actor_user_id": "u-admin",
         "action": "user.role_changed", "resource_type": "user", "resource_id": "u-held"},
        # Not the held person's rows: purged as before.
        {"id": "al-other", "ts": ancient, "barn_id": PLATFORM_AUDIT_BARN_ID, "actor_user_id": "u-other",
         "action": "login", "resource_type": "session", "resource_id": "s-1"},
        {"id": "al-same-id-other-type", "ts": ancient, "barn_id": "barn-1", "actor_user_id": "u-other",
         "action": "note.updated", "resource_type": "note", "resource_id": "u-held"},
        {"id": "al-system", "ts": ancient, "barn_id": PLATFORM_AUDIT_BARN_ID, "actor_user_id": None,
         "action": "job.retention", "resource_type": "job", "resource_id": "retention"},
    ])
    _projecting(db, "audit_log")
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-31", reason="Regulator request for a member",
                                           scope={"user_id": "u-held"}, placed_by=PLATFORM))
    # A barn hold on barn-2 covers none of these rows.
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-32", reason="Unrelated barn dispute",
                                           scope={"barn_id": "barn-2"}, placed_by=PLATFORM))

    dry = _run(db, apply=False)
    audit_pass = dry["phases"]["legal_records_expired"]["collections"]["audit_log"]
    assert audit_pass["candidates"] == 3 and audit_pass["held"] == 2 and audit_pass["purged"] == 3
    assert len(db.audit_log.rows) == 5  # dry run removes nothing

    applied = _run(db, apply=True, actor=SUPER)
    assert applied["phases"]["legal_records_expired"]["collections"]["audit_log"]["purged"] == 3
    assert _ids(db, "audit_log") == ["al-actor", "al-subject"]


def test_a_hold_bigger_than_the_batch_never_stops_the_rest_of_the_collection_purging(monkeypatch, storage):
    """Held rows used to fill the unsorted batch first, so a hold over a
    batch's worth of expired rows left every run at held N, purged 0."""
    _capture_audit(monkeypatch)
    ancient = (NOW - timedelta(days=8 * 365)).isoformat()
    db = _DB()
    # Held rows are seeded first, where an unsorted batch reads them first.
    db.seed("audit_log", [
        *({"id": f"al-held-{i}", "ts": ancient, "barn_id": "platform", "actor_user_id": "u-held",
           "action": "login"} for i in range(6)),
        *({"id": f"al-free-{i}", "ts": ancient, "barn_id": "platform", "actor_user_id": "u-other",
           "action": "login"} for i in range(2)),
    ])
    db.seed("group_messages", [
        *({"id": f"gm-held-{i}", "barn_id": "barn-2", "archived_at": _ago(60)} for i in range(5)),
        {"id": "gm-free", "barn_id": "barn-1", "archived_at": _ago(60)},
    ])
    db.seed("users", [
        *({"id": f"u-gone-held-{i}", "account_status": "deleted", "deleted_at": _ago(120), "barn_id": "barn-2"}
          for i in range(4)),
        {"id": "u-gone-free", "account_status": "deleted", "deleted_at": _ago(120), "barn_id": "barn-1"},
    ])
    _projecting(db, "audit_log")
    place = retention.place_legal_hold
    asyncio.run(place(db, reference="Notice 2026-40", reason="Member dispute",
                      scope={"user_id": "u-held"}, placed_by=PLATFORM))
    asyncio.run(place(db, reference="Notice 2026-41", reason="Barn dispute",
                      scope={"barn_id": "barn-2"}, placed_by=PLATFORM))

    run = _run(db, apply=True, actor=SUPER, limit=3)
    audit_pass = run["phases"]["legal_records_expired"]["collections"]["audit_log"]
    assert (audit_pass["candidates"], audit_pass["held"], audit_pass["purged"]) == (2, 6, 2)
    messages = run["phases"]["soft_delete_recovery_expired"]["collections"]["group_messages"]
    assert (messages["candidates"], messages["held"], messages["purged"]) == (1, 5, 1)
    accounts = run["phases"]["deleted_accounts"]
    assert (accounts["candidates"], accounts["held"], accounts["purged"]) == (1, 4, 1)
    assert accounts["purged_user_ids"] == ["u-gone-free"]
    assert _ids(db, "audit_log") == [f"al-held-{i}" for i in range(6)]
    assert _ids(db, "group_messages") == [f"gm-held-{i}" for i in range(5)]


def test_a_dry_run_reports_the_same_counts_an_apply_then_carries_out(monkeypatch, storage):
    _capture_audit(monkeypatch)
    db = _seeded()
    for scope in ({"collection": "health_documents", "record_id": "hd-old"}, {"barn_id": "barn-2"}):
        asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-42", reason="Hold",
                                               scope=scope, placed_by=PLATFORM))

    def counts(run):
        out = {}
        for phase in ("soft_delete_recovery_expired", "legal_records_expired", "clinical_records_expired"):
            for name, stats in run["phases"][phase]["collections"].items():
                out[name] = {k: stats[k] for k in ("candidates", "held", "purged", "objects_deleted")}
        accounts = run["phases"]["deleted_accounts"]
        out["deleted_accounts"] = {k: accounts[k] for k in ("candidates", "held", "purged")}
        out["deleted_accounts"]["rows_removed"] = accounts["rows_removed"]
        return out

    dry = _run(db, apply=False)
    applied = _run(db, apply=True, actor=SUPER)
    assert counts(dry) == counts(applied)
    assert dry["totals"] == applied["totals"]
    assert applied["totals"]["purged"] > 0 and applied["totals"]["held"] == 2


def test_the_hold_query_and_hold_for_hold_exactly_the_same_rows():
    from test_community_help import _matches

    rows = [
        {"id": "r-1", "barn_id": "barn-1", "user_id": "u-1"},
        {"id": "r-2", "barn_id": "barn-2", "owner_user_id": "u-2"},
        {"id": "r-3", "barn_id": "platform", "actor_user_id": "u-1", "resource_type": "session", "resource_id": None},
        {"id": "r-4", "barn_id": "barn-1", "actor_user_id": "u-9", "resource_type": "user", "resource_id": "u-1"},
        {"id": "r-5", "barn_id": "barn-1", "actor_user_id": "u-9", "resource_type": "note", "resource_id": "u-1"},
        {"id": "u-1", "barn_id": "barn-3"},
        {"id": "r-7", "barn_id": None, "created_by": "u-3", "author_user_id": "u-4"},
        {"id": "r-8", "uploaded_by_user_id": "u-1"},
    ]
    holds = [
        {"status": "active", "scope": {"record_id": "r-2"}},
        {"status": "active", "scope": {"record_id": "r-7", "user_id": "u-1"}},  # record_id wins
        {"status": "active", "scope": {"user_id": "u-1"}},
        {"status": "active", "scope": {"user_id": "u-4", "collection": "audit_log"}},
        {"status": "active", "scope": {"user_id": "u-3", "collection": "health_documents"}},
        {"status": "active", "scope": {"barn_id": "barn-2"}},
        {"status": "active", "scope": {"barn_id": "barn-3", "collection": "users"}},
        {"status": "lifted", "scope": {"barn_id": "barn-1"}},
        {"status": "active", "scope": {"user_id": "", "barn_id": "barn-1"}},
    ]
    for collection in ("audit_log", "users", "health_documents", "expenses"):
        for chosen in [[hold] for hold in holds] + [holds]:
            clauses = retention.hold_clauses(collection, chosen)
            for row in rows:
                by_rule = retention.hold_for(row, collection, chosen) is not None
                by_query = bool(clauses) and _matches(row, {"$or": clauses})
                assert by_rule == by_query, (collection, chosen, row)


# C59 (#1345): an archived dose record keeps its original and corrections for
# the clinical seven years (FD-2026-09-20-01 D-V6), counted from archive.

def _dose_rows(archived_days):
    archived = (NOW - timedelta(days=archived_days)).isoformat()
    return [
        {"id": "mal-plan", "barn_id": "barn-1", "archived_at": archived, "data": {"status": "scheduled"}},
        {"id": "mal-stamped", "barn_id": "barn-1", "archived_at": archived, "data": {"status": "administered"},
         "recorded_by": "u-groom", "recorded_at": _ago(archived_days + 1), "archive_reason": "entered twice",
         "corrections": [{"action": "archive", "reason": "entered twice"}]},
        {"id": "mal-legacy", "barn_id": "barn-1", "archived_at": archived, "data": {"status": " Administered "}},
        {"id": "mal-corrected-plan", "barn_id": "barn-1", "archived_at": archived, "data": {"status": "scheduled"},
         "corrections": [{"action": "update", "reason": "set back to a plan"}]},
        {"id": "mal-missed", "barn_id": "barn-1", "archived_at": archived, "data": {"status": "MISSED"}},
    ]


def test_an_archived_dose_record_outlives_the_thirty_day_window_but_an_archived_plan_does_not(monkeypatch, storage):
    _capture_audit(monkeypatch)
    db = _DB()
    db.seed("medication_administration_logs", _dose_rows(archived_days=40))
    run = _run(db, apply=True, actor=SUPER)
    soft = run["phases"]["soft_delete_recovery_expired"]["collections"]["medication_administration_logs"]
    assert soft["purged"] == 1
    clinical = run["phases"]["clinical_records_expired"]["collections"]["medication_administration_logs"]
    assert clinical["candidates"] == 0 and clinical["purged"] == 0
    assert _ids(db, "medication_administration_logs") == ["mal-corrected-plan", "mal-legacy", "mal-missed", "mal-stamped"]
    kept = next(r for r in db.medication_administration_logs.rows if r["id"] == "mal-stamped")
    assert kept["corrections"] and kept["archive_reason"] == "entered twice"  # the original and its corrections


def test_an_archived_dose_record_goes_seven_years_after_archive_not_after_it_was_recorded(monkeypatch, storage):
    _capture_audit(monkeypatch)
    db = _DB()
    db.seed("medication_administration_logs", [
        *_dose_rows(archived_days=8 * 365),
        # Recorded nine years ago, archived six years ago: still inside its seven years.
        {"id": "mal-late-archive", "barn_id": "barn-1", "archived_at": _ago(6 * 365), "data": {"status": "held"},
         "recorded_by": "u-groom", "recorded_at": _ago(9 * 365)},
        # A dose never archived is never selected, however old.
        {"id": "mal-live", "barn_id": "barn-1", "data": {"status": "administered"}, "recorded_at": _ago(10 * 365)},
    ])
    dry = _run(db, apply=False)
    applied = _run(db, apply=True, actor=SUPER)
    for run in (dry, applied):
        clinical = run["phases"]["clinical_records_expired"]
        assert clinical["cutoff"] == (NOW - timedelta(days=retention.CLINICAL_RECORD_RETENTION_DAYS)).isoformat()
        assert clinical["collections"]["medication_administration_logs"]["purged"] == 4
    assert _ids(db, "medication_administration_logs") == ["mal-late-archive", "mal-live"]
    assert applied["totals"]["purged"] == 5  # four clinical, plus the plan in the soft-delete pass


def test_a_legal_hold_keeps_an_expired_dose_record(monkeypatch, storage):
    _capture_audit(monkeypatch)
    db = _DB()
    db.seed("medication_administration_logs", _dose_rows(archived_days=8 * 365))
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-50", reason="Vet dispute",
                                           scope={"record_id": "mal-stamped"}, placed_by=PLATFORM))
    run = _run(db, apply=True, actor=SUPER)
    clinical = run["phases"]["clinical_records_expired"]["collections"]["medication_administration_logs"]
    assert clinical["held"] == 1 and clinical["purged"] == 3
    assert "mal-stamped" in _ids(db, "medication_administration_logs")


def test_the_policy_names_the_clinical_class_and_its_period():
    policy = retention.policy()
    assert policy["clinical_record_retention_days"] == 7 * 365 + 2
    from core import retained_archive
    # The clinical archive (#2298): what the old barn removed is kept seven years from the removal.
    assert policy["clinical_record_collections"] == {"medication_administration_logs": "archived_at",
                                                     **{name: retained_archive.ARCHIVED_AT
                                                        for name in retained_archive.COLLECTIONS}}
    assert "medication_administration_logs" in retention.SOFT_DELETE_COLLECTIONS  # plans still go after 30 days


def test_the_dose_record_test_keeps_every_row_the_route_calls_a_dose():
    """retention.DOSE_RECORD_QUERY covers routes/backlog.py _was_dose_record, and equals it on written shapes."""
    from test_community_help import _matches
    from routes.backlog import MEDICATION_LOG_MODULE, _was_dose_record

    cases = [
        {"data": {"status": s}} for s in ("scheduled", "administered", "Administered", " held ", "MISSED", "", None)
    ] + [
        {"data": {"status": "scheduled"}, "recorded_by": "u-1"},
        {"data": {"status": "scheduled"}, "recorded_at": "2026-11-01T00:00:00+00:00"},
        {"data": {"status": "scheduled"}, "corrections": [{"reason": "x"}]},
        {"data": {"status": "scheduled"}, "corrections": []},
        {"data": {"status": "scheduled"}, "corrections": None},
        # Python's strip() removes Unicode whitespace, so these are doses to the route too.
        {"data": {"status": "\xa0held"}}, {"data": {"status": "missed\u3000"}}, {"data": {"status": "\x85held"}},
        {"data": {"status": "scheduled"}, "recorded_by": None, "recorded_at": None},
        {"data": {"status": "scheduled"}, "recorded_by": ""},
        {"data": {}},
        {},
    ]
    for row in cases:
        dose = _was_dose_record(MEDICATION_LOG_MODULE, row)
        if dose:  # never purge a dose at thirty days, whatever the stamp's shape
            assert _matches(row, retention.DOSE_RECORD_QUERY), row
    # The shapes the server writes agree exactly: a plan carries none of the stamps.
    for row in ({"data": {"status": "scheduled"}}, {"data": {"status": "administered"}},
                {"data": {"status": "scheduled"}, "recorded_by": "u-1", "recorded_at": "2026-11-01T00:00:00+00:00"},
                {"data": {"status": "scheduled"}, "corrections": [{"reason": "x"}]}):
        assert _matches(row, retention.DOSE_RECORD_QUERY) == _was_dose_record(MEDICATION_LOG_MODULE, row), row


def test_the_candidate_projection_reads_the_fields_an_audit_hold_matches():
    for field in ("actor_user_id", "resource_type", "resource_id", *retention._USER_FIELDS):
        assert retention._CANDIDATE_PROJECTION.get(field) == 1, field


def test_a_hold_must_name_something_and_carry_the_notice_reference():
    db = _DB()
    with pytest.raises(retention.LegalHoldError):
        asyncio.run(retention.place_legal_hold(db, reference="N-1", reason="reason", scope={}, placed_by=SUPER))
    with pytest.raises(retention.LegalHoldError):
        asyncio.run(retention.place_legal_hold(db, reference="", reason="reason", scope={"user_id": "u"},
                                               placed_by=SUPER))
    assert db.legal_holds.rows == []


# ---------------------------------------------------------------------------
# Admin routes
# ---------------------------------------------------------------------------

def _client(user: Dict[str, Any], db: _DB) -> TestClient:
    async def get_current_user():
        return dict(user)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=get_current_user), prefix="/api")
    return TestClient(app)


def test_routes_are_platform_tier_and_apply_needs_the_top_roles(monkeypatch, storage):
    db = _seeded()
    _capture_audit(monkeypatch)

    assert _client(BARN_ADMIN, db).get("/api/admin/retention/policy").status_code == 403
    policy = _client(AUDITOR, db).get("/api/admin/retention/policy")
    assert policy.status_code == 200
    assert policy.json()["policy_version"] == "FD-2026-09-09-20"
    assert policy.json()["soft_delete_recovery_days"] == 30

    dry = _client(AUDITOR, db).post("/api/admin/retention/run", json={"apply": False})
    assert dry.status_code == 200 and dry.json()["mode"] == "dry_run"
    assert _ids(db, "refresh_tokens") == ["a", "b", "c"]

    assert _client(SUPPORT, db).post("/api/admin/retention/run", json={"apply": True}).status_code == 403
    assert _client(AUDITOR, db).post("/api/admin/retention/run", json={"apply": True}).status_code == 403
    applied = _client(PLATFORM, db).post("/api/admin/retention/run", json={"apply": True})
    assert applied.status_code == 200 and applied.json()["mode"] == "apply"
    assert applied.json()["triggered_by_user_id"] == "u-platform" and applied.json()["trigger"] == "admin"
    assert _ids(db, "refresh_tokens") == ["c"]

    runs = _client(AUDITOR, db).get("/api/admin/retention/runs")
    assert [r["mode"] for r in runs.json()["runs"]] == ["apply", "dry_run"]


def test_hold_routes_place_and_lift_by_super_admin_only(monkeypatch):
    """APG-01 D02/D05 matrix row 67 (R-483-02): placing a legal hold is critical, super_admin only; reading stays wider."""
    db = _DB()
    _capture_audit(monkeypatch)
    body = {"reference": "Notice 2026-20", "reason": "Written notice received",
            "scope": {"user_id": "u-gone"}}
    for who in (AUDITOR, BARN_ADMIN, PLATFORM, SUPPORT):
        assert _client(who, db).post("/api/admin/retention/legal-holds", json=body).status_code == 403, who["id"]
    assert db[retention.LEGAL_HOLDS_COLLECTION].rows == []
    placed = _client(SUPER, db).post("/api/admin/retention/legal-holds", json=body)
    assert placed.status_code == 201
    hold_id = placed.json()["id"]
    assert placed.json()["scope"] == {"collection": None, "record_id": None, "user_id": "u-gone", "barn_id": None}
    assert [h["id"] for h in _client(SUPPORT, db).get("/api/admin/retention/legal-holds").json()["holds"]] == [hold_id]

    empty = _client(SUPER, db).post("/api/admin/retention/legal-holds",
                                    json={**body, "scope": {"collection": "users"}})
    assert empty.status_code == 400

    listed = _client(AUDITOR, db).get("/api/admin/retention/legal-holds?status=active")
    assert [h["id"] for h in listed.json()["holds"]] == [hold_id]
    assert _client(AUDITOR, db).get("/api/admin/retention/legal-holds?status=bogus").status_code == 400

    assert _client(PLATFORM, db).post(f"/api/admin/retention/legal-holds/{hold_id}/lift", json={}).status_code == 403
    assert _client(SUPPORT, db).post(f"/api/admin/retention/legal-holds/{hold_id}/lift", json={}).status_code == 403
    lifted = _client(SUPER, db).post(f"/api/admin/retention/legal-holds/{hold_id}/lift", json={"note": "Closed"})
    assert lifted.status_code == 200 and lifted.json()["status"] == "lifted"
    assert _client(SUPER, db).post(f"/api/admin/retention/legal-holds/{hold_id}/lift", json={}).status_code == 409
    assert _client(SUPER, db).post("/api/admin/retention/legal-holds/nope/lift", json={}).status_code == 404
    assert _client(AUDITOR, db).get("/api/admin/retention/legal-holds?status=active").json()["holds"] == []


# ---------------------------------------------------------------------------
# Staged automation and the documents
# ---------------------------------------------------------------------------

def test_loop_is_dry_run_by_default_behind_its_own_flags(monkeypatch):
    for name in ("DISABLE_RETENTION_JOB", "RETENTION_JOB_APPLY"):
        monkeypatch.delenv(name, raising=False)
    assert retention.automation_enabled() is True and retention.apply_mode_enabled() is False
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    assert retention.apply_mode_enabled() is True
    monkeypatch.setenv("DISABLE_RETENTION_JOB", "true")
    assert retention.automation_enabled() is False
    assert retention.policy()["automation_enabled"] is False and retention.policy()["apply_mode_enabled"] is True

    lifespan = (BACKEND / "core" / "lifespan.py").read_text(encoding="utf-8")
    block = lifespan[lifespan.index('DISABLE_RETENTION_JOB", "")'):]
    assert "run_retention_job(db, apply=apply_mode_enabled(), trigger=\"loop\")" in block
    assert "_retention_loop" in block and "RETENTION_JOB_INTERVAL_SECONDS" in block
    assert 'mark_index_block("retention", True)' in block and 'mark_index_block_skipped("retention")' in block
    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r"DISABLE_RETENTION_JOB\n\s+value: \"false\"", render)
    assert re.search(r"RETENTION_JOB_APPLY\n\s+value: \"false\"", render)
    env = (BACKEND / ".env.example").read_text(encoding="utf-8")
    assert len(re.findall(r"^DISABLE_RETENTION_JOB=$", env, re.M)) == 1
    assert len(re.findall(r"^RETENTION_JOB_APPLY=$", env, re.M)) == 1
    server = (BACKEND / "server.py").read_text(encoding="utf-8")
    assert "build_retention_router(" in server


def test_register_cutover_plan_and_rf14_point_to_the_built_job():
    register = (ROOT / "docs" / "SERVICE_PROVIDER_REGISTER.md").read_text(encoding="utf-8")
    assert "backend/core/retention.py" in register and "docs/DATA_RETENTION_JOB.md" in register
    plan = (ROOT / "docs" / "V5_PRODUCTION_CUTOVER_PLAN.md").read_text(encoding="utf-8")
    assert "`DISABLE_RETENTION_JOB`" in plan and "`RETENTION_JOB_APPLY`" in plan
    rf14 = (BACKEND / "core" / "rf14_documents_signatures_storage_consolidation.py").read_text(encoding="utf-8")
    assert "core/retention.py" in rf14 and "RETENTION_JOB_APPLY=true" in rf14
    doc = (ROOT / "docs" / "DATA_RETENTION_JOB.md").read_text(encoding="utf-8")
    for needle in ("Dry run is the default", "Legal holds", "super_admin", "retention.purged",
                   "RETENTION_JOB_BATCH_SIZE", "does not delete the tombstoned user row"):
        assert needle in doc, needle


# P01-E (ADM-005, D-08): the fail-closed audit tier (Assist reads; money,
# messaging and critical actions) refuses unless the store acknowledges the
# row. Give it an in-memory acknowledging store; nothing here asserts on it.
@pytest.fixture(autouse=True)
def _p01e_audit_store(monkeypatch):
    from audit_test_support import fake_audit_store
    fake_audit_store(monkeypatch)


def test_the_dose_status_pattern_strips_exactly_what_python_strips():
    """Mongo's PCRE \\s is ASCII-only; the pattern names every character str.strip() removes."""
    import re as _re
    for code in range(0x110000):
        ch = chr(code)
        if ch.isspace():
            assert _re.fullmatch(retention._STRIP_WHITESPACE, ch * 2), hex(code)
    assert "\\s" not in retention.DOSE_STATUS_PATTERN


# FF-31-R011: a purge never counts the local stub's pretend delete as a real one.

def _stub_store(monkeypatch):
    import storage as _storage
    stub = _storage.LocalDevStorage()
    monkeypatch.setattr("storage.get_provider", lambda: stub)
    return stub


@pytest.mark.parametrize("env", [{"STORAGE_PROVIDER": "r2"}, {"STORAGE_PROVIDER": "s3"},
                                 {"STORAGE_PROVIDER": "s3_compatible"},
                                 {"APP_ENV": "production"}, {"APP_ENV": "prod"}, {"APP_ENV": "staging"}])
def test_with_apply_on_and_the_stub_standing_in_no_row_is_purged_and_a_failure_is_counted(monkeypatch, env):
    _stub_store(monkeypatch)
    monkeypatch.delenv("STORAGE_PROVIDER", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _capture_audit(monkeypatch)
    db = _seeded()
    for run in (_run(db, apply=False), _run(db, apply=True, actor=SUPER)):
        docs = run["phases"]["soft_delete_recovery_expired"]["collections"]["health_documents"]
        assert (docs["purged"], docs["objects_deleted"], docs["object_failures"]) == (0, 0, 1)
    assert "hd-old" in _ids(db, "health_documents")
    # A row with no object is not at risk and still goes.
    assert "ou-old" not in _ids(db, "owner_updates")


@pytest.mark.parametrize("app_env", ["production", "staging"])
def test_a_configured_real_store_in_a_deployed_environment_still_purges(monkeypatch, storage, app_env):
    monkeypatch.setenv("STORAGE_PROVIDER", "r2")
    monkeypatch.setenv("APP_ENV", app_env)
    _capture_audit(monkeypatch)
    db = _seeded()
    run = _run(db, apply=True, actor=SUPER)
    docs = run["phases"]["soft_delete_recovery_expired"]["collections"]["health_documents"]
    assert (docs["purged"], docs["objects_deleted"], docs["object_failures"]) == (1, 1, 0)
    assert "hd-old" not in _ids(db, "health_documents") and storage.deleted == ["barn-1/doc/old.pdf"]


def test_plain_local_development_on_the_stub_still_purges(monkeypatch):
    _stub_store(monkeypatch)
    monkeypatch.delenv("STORAGE_PROVIDER", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    _capture_audit(monkeypatch)
    db = _seeded()
    run = _run(db, apply=True, actor=SUPER)
    docs = run["phases"]["soft_delete_recovery_expired"]["collections"]["health_documents"]
    assert (docs["purged"], docs["objects_deleted"], docs["object_failures"]) == (1, 1, 0)


@pytest.mark.parametrize("collection,field", [("provider_documents", "provider_user_id"),
                                              ("horse_documents", "archived_by"),
                                              ("health_documents", "uploader_user_id")])
def test_a_user_hold_covers_a_providers_documents_an_uploaders_files_and_what_they_archived(monkeypatch, storage,
                                                                                           collection, field):
    _capture_audit(monkeypatch)
    db = _DB()
    db.seed(collection, [{"id": "doc-held", "barn_id": "barn-1", field: "u-held", "archived_at": _ago(40),
                          "storage_key": "barn-1/doc/held.pdf"},
                         {"id": "doc-free", "barn_id": "barn-1", field: "u-other", "archived_at": _ago(40),
                          "storage_key": "barn-1/doc/free.pdf"}])
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-60", reason="Provider dispute",
                                           scope={"user_id": "u-held"}, placed_by=PLATFORM))
    run = _run(db, apply=True, actor=SUPER)
    stats = run["phases"]["soft_delete_recovery_expired"]["collections"][collection]
    assert stats["held"] == 1 and stats["purged"] == 1
    assert _ids(db, collection) == ["doc-held"] and storage.deleted == ["barn-1/doc/free.pdf"]


# FF-31-R011 (item 5): an upload intent never confirmed is swept after a week, behind RETENTION_UPLOAD_SWEEP (off),
# and deleted only when the run applies with RETENTION_JOB_APPLY on.

def _pending(id_, *, days=8, **extra):
    return {"id": id_, "barn_id": "barn-1", "status": "upload_pending", "created_at": _ago(days),
            "storage_key": f"barn-1/up/{id_}.pdf", "storage_provider": "s3_compatible",
            "uploaded_by_user_id": "u-owner", **extra}


def _abandoned_world() -> _DB:
    db = _DB()
    db.seed("horse_documents", [_pending("hd-old"), _pending("hd-fresh", days=2),
                                {**_pending("hd-done"), "status": "uploaded"},
                                {**_pending("hd-private"), "storage_provider": "protected_recovery"},
                                {**_pending("hd-nokey"), "storage_key": None}])
    db.seed("provider_documents", [_pending("pd-old")])
    db.seed("lease_agreement_copies", [_pending("lc-old")])
    db.seed("message_attachments", [_pending("ma-old", message_id=None), _pending("ma-bound", message_id="msg-1")])
    return db


def _swept(run, name):
    return run["phases"]["abandoned_uploads"]["collections"][name]


def test_with_the_sweep_off_nothing_is_looked_at_even_on_apply(monkeypatch, storage):
    monkeypatch.delenv("RETENTION_UPLOAD_SWEEP", raising=False)
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    run = _run(db, apply=True, actor=SUPER)
    assert run["phases"]["abandoned_uploads"] == {"enabled": False, "deletes": False, "counted_only": False,
                                                  "cutoff": _ago(retention.ABANDONED_UPLOAD_DAYS), "collections": {}}
    assert "hd-old" in _ids(db, "horse_documents") and storage.deleted == []


def test_with_the_sweep_on_and_apply_mode_off_an_admin_apply_only_counts(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.delenv("RETENTION_JOB_APPLY", raising=False)
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    run = _run(db, apply=True, actor=SUPER)
    assert run["phases"]["abandoned_uploads"]["deletes"] is False
    assert run["phases"]["abandoned_uploads"]["counted_only"] is True
    assert (_swept(run, "horse_documents")["purged"], _swept(run, "horse_documents")["objects_deleted"]) == (1, 1)
    assert "hd-old" in _ids(db, "horse_documents") and storage.deleted == []
    # The run is an apply run, so its totals (and its audit) say only what was removed: nothing here.
    assert (run["totals"]["purged"], run["totals"]["objects_deleted"]) == (0, 0)


def test_with_both_on_only_week_old_unconfirmed_stored_uploads_go(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    audit = _capture_audit(monkeypatch)
    db = _abandoned_world()
    run = _run(db, apply=True, actor=SUPER)
    assert run["phases"]["abandoned_uploads"]["deletes"] is True
    assert _ids(db, "horse_documents") == ["hd-done", "hd-fresh", "hd-nokey", "hd-private"]
    assert _ids(db, "provider_documents") == [] and _ids(db, "lease_agreement_copies") == []
    assert _ids(db, "message_attachments") == ["ma-bound"]
    assert sorted(storage.deleted) == sorted(f"barn-1/up/{i}.pdf" for i in ("hd-old", "pd-old", "lc-old", "ma-old"))
    assert run["totals"]["purged"] >= 4
    assert any(e.get("action") == "retention.abandoned_uploads_purged" for e in audit)


def test_a_held_uploaders_abandoned_upload_is_kept(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    asyncio.run(retention.place_legal_hold(db, reference="Notice 2026-61", reason="Dispute",
                                           scope={"user_id": "u-owner"}, placed_by=PLATFORM))
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "horse_documents")["held"] == 1 and "hd-old" in _ids(db, "horse_documents")
    assert storage.deleted == []


def test_a_failed_object_delete_puts_the_row_back_for_the_next_run(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    storage.fail = True
    db = _abandoned_world()
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "horse_documents")["object_failures"] == 1
    row = next(r for r in db["horse_documents"].rows if r["id"] == "hd-old")
    assert row["status"] == "upload_pending" and "abandoned_at" not in row


def test_an_upload_confirmed_while_the_run_reads_keeps_its_file(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    coll = db["horse_documents"]
    real = coll.update_one

    async def confirm_first(query, update, **kw):
        if update.get("$set", {}).get("status") == "upload_abandoned":
            await real({"id": "hd-old"}, {"$set": {"status": "uploaded"}})   # the uploader's confirm lands first
        return await real(query, update, **kw)
    monkeypatch.setattr(coll, "update_one", confirm_first)
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "horse_documents")["confirmed_meanwhile"] == 1
    assert next(r for r in db["horse_documents"].rows if r["id"] == "hd-old")["status"] == "uploaded"
    assert "barn-1/up/hd-old.pdf" not in storage.deleted


@pytest.mark.parametrize("apply_mode", ["true", ""], ids=["deleting", "counting"])
def test_the_stub_standing_in_deletes_no_abandoned_upload_and_a_count_says_so(monkeypatch, apply_mode):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", apply_mode)
    monkeypatch.setenv("STORAGE_PROVIDER", "r2")
    _stub_store(monkeypatch)
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    run = _run(db, apply=True, actor=SUPER)
    stats = _swept(run, "horse_documents")
    # A count predicts the delete: with no real store to ask, nothing would go.
    assert (stats["purged"], stats["objects_deleted"], stats["object_failures"]) == (0, 0, 1)
    row = next(r for r in db["horse_documents"].rows if r["id"] == "hd-old")
    assert row["status"] == "upload_pending" and "abandoned_at" not in row


def test_a_row_an_earlier_run_claimed_and_stopped_on_is_finished(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _DB()
    db.seed("provider_documents", [{**_pending("pd-stopped"), "status": "upload_abandoned", "abandoned_at": _ago(1),
                                    "retention_run_id": "run-before"}])
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "provider_documents")["purged"] == 1 and _ids(db, "provider_documents") == []
    assert storage.deleted == ["barn-1/up/pd-stopped.pdf"]
    assert run["phases"]["abandoned_uploads"]["counted_only"] is False and run["totals"]["purged"] >= 1


def test_the_export_names_an_abandoned_upload_only_to_its_uploader():
    from core.media_export import _listable_omission
    row = {"status": "upload_abandoned", "uploaded_by_user_id": "u-owner"}
    assert _listable_omission({"id": "u-owner"}, row) is True
    assert _listable_omission({"id": "u-buyer"}, row) is False


def test_a_claim_younger_than_the_lease_is_left_to_the_run_that_holds_it(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _DB()
    fresh_claim = (NOW - timedelta(minutes=retention.ABANDONED_CLAIM_LEASE_MINUTES - 5)).isoformat()
    db.seed("provider_documents", [{**_pending("pd-held-by-a"), "status": "upload_abandoned", "abandoned_at": fresh_claim}])
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "provider_documents")["candidates"] == 0 and storage.deleted == []
    assert _ids(db, "provider_documents") == ["pd-held-by-a"]


def test_a_second_run_cannot_claim_a_row_another_run_just_claimed(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    db = _abandoned_world()
    coll = db["provider_documents"]
    real = coll.update_one

    async def other_run_first(query, update, **kw):
        if update.get("$set", {}).get("status") == "upload_abandoned":   # run A claims between B's read and claim
            await real({"id": "pd-old"}, {"$set": {"status": "upload_abandoned", "abandoned_at": NOW.isoformat(),
                                                   "retention_run_id": "run-a"}})
        return await real(query, update, **kw)
    monkeypatch.setattr(coll, "update_one", other_run_first)
    run = _run(db, apply=True, actor=SUPER)
    assert _swept(run, "provider_documents")["purged"] == 0 and "barn-1/up/pd-old.pdf" not in storage.deleted
    row = next(r for r in coll.rows if r["id"] == "pd-old")
    assert row["retention_run_id"] == "run-a"


def test_a_claim_is_stamped_when_it_is_made_not_when_the_run_began(monkeypatch, storage):
    """A run over an hour long must not make claims that are already past their lease."""
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    later = NOW + timedelta(hours=2)
    monkeypatch.setattr(retention, "now_utc", lambda: later)
    db = _abandoned_world()
    coll = db["provider_documents"]
    real, stamps = coll.update_one, []

    async def record(query, update, **kw):
        if update.get("$set", {}).get("status") == "upload_abandoned":
            stamps.append(update["$set"]["abandoned_at"])
        return await real(query, update, **kw)
    monkeypatch.setattr(coll, "update_one", record)
    _run(db, apply=True, actor=SUPER)
    assert stamps == [later.isoformat()]


def test_a_purge_another_run_took_over_is_neither_counted_nor_audited(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    audit = _capture_audit(monkeypatch)
    db = _abandoned_world()
    coll = db["lease_agreement_copies"]
    real = coll.delete_many

    async def taken_over(query):
        # Run B retook this run's (stale) claim between its object delete and its row delete.
        for r in coll.rows:
            if r.get("id") == "lc-old":
                r["retention_run_id"] = "run-b"
        return await real(query)
    monkeypatch.setattr(coll, "delete_many", taken_over)
    run = _run(db, apply=True, actor=SUPER)
    stats = _swept(run, "lease_agreement_copies")
    assert (stats["purged"], stats["claim_lost"]) == (0, 1)
    assert _ids(db, "lease_agreement_copies") == ["lc-old"]
    assert not any(e.get("action") == "retention.abandoned_uploads_purged" and e.get("resource_id") == "lease_agreement_copies"
                   for e in audit)


def test_a_failed_delete_never_undoes_a_claim_another_run_took_over(monkeypatch, storage):
    monkeypatch.setenv("RETENTION_UPLOAD_SWEEP", "true")
    monkeypatch.setenv("RETENTION_JOB_APPLY", "true")
    _capture_audit(monkeypatch)
    storage.fail = True
    db = _abandoned_world()
    coll = db["provider_documents"]
    real = coll.update_one

    async def taken_over(query, update, **kw):
        if update.get("$set", {}).get("status") == "upload_pending":     # this run's revert, after its failed delete
            for r in coll.rows:
                if r.get("id") == "pd-old":
                    r["retention_run_id"] = "run-b"
        return await real(query, update, **kw)
    monkeypatch.setattr(coll, "update_one", taken_over)
    _run(db, apply=True, actor=SUPER)
    row = next(r for r in coll.rows if r["id"] == "pd-old")
    assert (row["status"], row["retention_run_id"]) == ("upload_abandoned", "run-b")


# ---------------------------------------------------------------------------
# Every active hold, uncapped (lead, 15 Nov 2026, found reading #1507)
# ---------------------------------------------------------------------------

def _newer_unrelated_holds(n: int) -> List[Dict[str, Any]]:
    return [{"id": f"hold-new-{i}", "reference": f"N-{i}", "reason": "synthetic", "status": retention.HOLD_ACTIVE,
             "scope": {"collection": None, "record_id": None, "user_id": None, "barn_id": f"unrelated-barn-{i}"},
             "placed_at": _ago(100 - i * 0.01)} for i in range(n)]


def _behind_600_newer(oldest_scope: Dict[str, Any]) -> _DB:
    db = _DB()
    db.seed(retention.LEGAL_HOLDS_COLLECTION, [
        {"id": "hold-oldest", "reference": "N-old", "reason": "synthetic", "status": retention.HOLD_ACTIVE,
         "scope": {"collection": None, "record_id": None, "user_id": None, "barn_id": None, **oldest_scope},
         "placed_at": _ago(5000)}] + _newer_unrelated_holds(600))
    capped = {h["id"] for h in asyncio.run(retention.active_legal_holds(db))}
    assert "hold-oldest" not in capped, "the capped read drops it"
    return db


def test_a_deleted_account_held_by_the_oldest_of_601_holds_is_kept(monkeypatch, storage):
    db = _behind_600_newer({"user_id": "u-held"})
    db.seed("users", [{"id": u, "account_status": "deleted", "deleted_at": _ago(120), "barn_id": "barn-1"}
                      for u in ("u-held", "u-free")])
    _capture_audit(monkeypatch)
    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    accounts = run["phases"]["deleted_accounts"]
    assert (accounts["held"], accounts["purged"]) == (1, 1), accounts
    rows = {r["id"]: r for r in db["users"].rows}
    assert "retention_purged_at" not in rows["u-held"] and rows["u-free"].get("retention_purged_at")
    assert run["active_legal_holds"] == 601


def test_a_soft_deleted_row_held_by_the_oldest_of_601_holds_is_kept(monkeypatch, storage):
    db = _behind_600_newer({"collection": "stall_assignments", "record_id": "sa-held"})
    db.seed("stall_assignments", [{"id": s, "barn_id": "barn-1", "archived_at": _ago(31)}
                                  for s in ("sa-held", "sa-free")])
    _capture_audit(monkeypatch)
    run = asyncio.run(retention.run_retention_job(db, now=NOW, apply=True, actor=SUPER))
    stats = run["phases"]["soft_delete_recovery_expired"]["collections"]["stall_assignments"]
    assert (stats["held"], stats["purged"]) == (1, 1), stats
    assert [r["id"] for r in db["stall_assignments"].rows] == ["sa-held"]


def test_every_phase_reads_the_same_uncapped_holds_once(monkeypatch):
    """One read for the whole run: the uncapped one (a phase given the capped list would drop old holds)."""
    import inspect
    body = inspect.getsource(retention.run_retention_job)
    assert body.count("await all_active_legal_holds(db)") == 1
    assert "await active_legal_holds(db)" not in body and "list_legal_holds(" not in body
