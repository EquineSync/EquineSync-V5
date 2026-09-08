"""Two startup gaps, fixed together because the same investigation found both.

Gap 1 -- barn_id backfill missed explicit nulls.
    `_backfill_barn_id()` (core/lifespan.py) stamped only documents whose
    barn_id was ABSENT (`{"$exists": False}`). A document carrying an explicit
    `barn_id: null` is hidden from every tenant-scoped read (barn_filter() is
    an exact match) AND skipped by that backfill (the key exists) -- so it
    could never self-heal. On top of that, four task-engine write paths read
    an upstream document's barn with a two-argument `.get("barn_id",
    PRIMARY_BARN_ID)`, which only substitutes the default when the key is
    missing, so one null template propagated its null into every task,
    event, vet record, and farrier record derived from it.

Gap 2 -- readiness flag latched too early and never reached the status code.
    `runtime_state.mark_indexes_ensured()` was called after the FIRST of
    on_startup()'s independent index blocks succeeded, not after all of them,
    and `/api/health/ready` only ever put the flag in the response body while
    its HTTP status came solely from a Mongo ping. `deploy.yml`'s health gate
    checks the status code only, so a genuine index-creation failure could
    not fail a deploy.

Every test here is a fake-DB / direct-handler unit test in the style of
test_audit_service.py and test_health_10b.py -- no live Mongo, no network.
The fakes model real MongoDB filter semantics narrowly enough to distinguish
"field absent" from "field present and null", which is the whole point.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from core import runtime_state
from core.lifespan import (
    _PRESERVE_EXPLICIT_NULL_COLLECTIONS,
    BARN_BACKFILL_COLLECTIONS,
    _backfill_barn_id,
)
from core.tenancy import PRIMARY_BARN_ID
from routes.system import build_router
from task_engine import CompleteBody, TaskEngine, iso, now_utc

ROOT = Path(__file__).resolve().parents[2]
_MISSING = object()


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------
def _field_matches(doc: dict, key: str, cond) -> bool:
    """Just enough of MongoDB's matcher for the two filter shapes under test.

    - ``{key: None}`` matches a doc where the key is absent OR present-and-null
      (real MongoDB semantics -- this asymmetry is the bug being fixed).
    - ``{key: {"$exists": False}}`` matches ONLY an absent key.
    - any other scalar is an exact match.
    """
    value = doc.get(key, _MISSING)
    if isinstance(cond, dict) and "$exists" in cond:
        return (value is not _MISSING) == bool(cond["$exists"])
    if cond is None:
        return value is _MISSING or value is None
    return value is not _MISSING and value == cond


class _Coll:
    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]
        self.inserted = []

    async def update_many(self, flt, update):
        n = 0
        for doc in self.docs:
            if all(_field_matches(doc, k, v) for k, v in flt.items()):
                doc.update(update.get("$set", {}))
                n += 1
        return type("R", (), {"modified_count": n})()

    async def update_one(self, flt, update):
        for doc in self.docs:
            if all(_field_matches(doc, k, v) for k, v in flt.items()):
                doc.update(update.get("$set", {}))
                return type("R", (), {"modified_count": 1})()
        return type("R", (), {"modified_count": 0})()

    async def insert_one(self, doc):
        self.docs.append(dict(doc))
        self.inserted.append(dict(doc))
        return type("R", (), {"inserted_id": doc.get("id")})()

    async def insert_many(self, docs):
        for d in docs:
            await self.insert_one(d)

    def find(self, flt, projection=None):
        matched = [d for d in self.docs if all(_field_matches(d, k, v) for k, v in flt.items())]

        class _Cursor:
            async def to_list(self, _n):
                return matched

        return _Cursor()


class _FakeDB:
    def __init__(self):
        self._colls = {}

    def __getitem__(self, name):
        return self._colls.setdefault(name, _Coll())

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]


@pytest.fixture
def clean_runtime_state():
    """Isolate the module-global readiness state from the session's real app boot."""
    saved = dict(runtime_state._index_blocks)
    saved_started = (runtime_state._started_at_iso, runtime_state._started_monotonic)
    runtime_state.reset_for_tests()
    try:
        yield
    finally:
        runtime_state._index_blocks.update(saved)
        runtime_state._started_at_iso, runtime_state._started_monotonic = saved_started


# --------------------------------------------------------------------------
# Gap 1a -- the backfill itself
# --------------------------------------------------------------------------
def test_backfill_stamps_explicit_null_as_well_as_absent():
    db = _FakeDB()
    for coll in BARN_BACKFILL_COLLECTIONS:
        db[coll].docs = [
            {"id": "absent"},
            {"id": "null", "barn_id": None},
            {"id": "other", "barn_id": "barn_two"},
        ]

    modified = asyncio.run(_backfill_barn_id(db))

    # set(), not len(): the list carries one duplicated name (pre-existing,
    # harmless -- the second pass over it finds nothing left to stamp).
    # `users` contributes only its absent doc: its explicit null is the
    # standalone-owner marker and is preserved (see the test below).
    widened = set(BARN_BACKFILL_COLLECTIONS) - _PRESERVE_EXPLICIT_NULL_COLLECTIONS
    assert modified == 2 * len(widened) + len(_PRESERVE_EXPLICIT_NULL_COLLECTIONS)
    for coll in widened:
        by_id = {d["id"]: d for d in db[coll].docs}
        assert by_id["absent"]["barn_id"] == PRIMARY_BARN_ID
        assert by_id["null"]["barn_id"] == PRIMARY_BARN_ID, (
            f"{coll}: explicit barn_id: null was not repaired -- the backfill "
            "is still using a $exists:false filter that skips it"
        )
        assert by_id["other"]["barn_id"] == "barn_two", "must never touch a stamped doc"


def test_backfill_preserves_explicit_null_on_users_as_the_standalone_owner_marker():
    """Found by the 8 Sep production audit: the one explicit null in
    production is the UAT standalone individual owner, and
    core/account_context.py's normalize_memberships_for_user relies on that
    null to give a barn-less horse owner a standalone-owner membership.
    Stamping it PRIMARY would silently turn that owner into a primary-barn
    member. An ABSENT barn on a user is still stamped, as it always was."""
    assert "users" in _PRESERVE_EXPLICIT_NULL_COLLECTIONS
    db = _FakeDB()
    db["users"].docs = [
        {"id": "legacy_absent", "role": "rider"},
        {"id": "standalone_owner", "role": "horse_owner", "barn_id": None},
        {"id": "stamped", "role": "trainer", "barn_id": "barn_two"},
    ]

    modified = asyncio.run(_backfill_barn_id(db))

    by_id = {d["id"]: d for d in db["users"].docs}
    assert by_id["legacy_absent"]["barn_id"] == PRIMARY_BARN_ID
    assert "barn_id" in by_id["standalone_owner"] and by_id["standalone_owner"]["barn_id"] is None
    assert by_id["stamped"]["barn_id"] == "barn_two"
    assert modified == 1


def test_audit_log_is_now_in_the_backfill_list():
    """Also from the 8 Sep audit: 89 seed/bootstrap-written audit rows had no
    barn and, with audit_log outside the backfill list, never would."""
    assert "audit_log" in BARN_BACKFILL_COLLECTIONS


def test_backfill_is_idempotent_on_a_second_run():
    db = _FakeDB()
    db["horses"].docs = [{"id": "h1"}, {"id": "h2", "barn_id": None}]
    first = asyncio.run(_backfill_barn_id(db))
    second = asyncio.run(_backfill_barn_id(db))
    assert first == 2 and second == 0


# --------------------------------------------------------------------------
# Gap 1b -- the task-engine propagation chain
# --------------------------------------------------------------------------
def _null_barn_task(**over):
    doc = {
        "id": "task_null_barn",
        "tenant_id": "default",
        "barn_id": None,
        "category": "vet",
        "title": "Vet visit",
        "linked_horse_ids": ["horse_1"],
        "scheduled_at": iso(now_utc()),
        "priority": "standard",
        "payload": {},
    }
    doc.update(over)
    return doc


def test_materialize_template_stamps_primary_not_null():
    db = _FakeDB()
    engine = TaskEngine(db)
    template = {
        "id": "tpl_null_barn",
        "tenant_id": "default",
        "barn_id": None,  # the propagation SOURCE
        "category": "custom",
        "title": "Water check",
        "rrule": "FREQ=DAILY;COUNT=2",
        "dtstart": iso(now_utc() + timedelta(hours=1)),
        "active": True,
    }

    created = asyncio.run(engine.materialize_template(template))

    assert created == 2
    assert all(d["barn_id"] == PRIMARY_BARN_ID for d in db.tasks.inserted), [
        d["barn_id"] for d in db.tasks.inserted
    ]


def test_emit_event_stamps_primary_not_null():
    db = _FakeDB()
    engine = TaskEngine(db)

    asyncio.run(engine.emit_event(
        tenant_id="default", event_type="task.completed",
        task=_null_barn_task(), actor_user_id="u1",
    ))

    assert db.task_events.inserted[0]["barn_id"] == PRIMARY_BARN_ID


def test_post_complete_hooks_vet_and_farrier_records_stamp_primary_not_null():
    db = _FakeDB()
    engine = TaskEngine(db)
    body = CompleteBody(client_completion_id="ccid-123456", outcome="done")
    user = {"id": "u1", "full_name": "Test User"}

    asyncio.run(engine._post_complete_hooks(
        _null_barn_task(category="vet"), body, {"id": "c1"}, user, "default",
    ))
    asyncio.run(engine._post_complete_hooks(
        _null_barn_task(category="farrier", title="Trim"), body, {"id": "c2"}, user, "default",
    ))

    assert db.vet_records.inserted[0]["barn_id"] == PRIMARY_BARN_ID
    assert db.farrier_history.inserted[0]["barn_id"] == PRIMARY_BARN_ID


def test_auto_scheduled_follow_up_stamps_primary_not_null():
    db = _FakeDB()
    engine = TaskEngine(db)

    follow_up_id = asyncio.run(engine._auto_schedule_follow_up(
        _null_barn_task(), "2030-01-15", "default", "u1",
    ))

    assert follow_up_id
    assert db.tasks.inserted[0]["barn_id"] == PRIMARY_BARN_ID
    # the task.created event fanned out from the follow-up is stamped too
    assert db.task_events.inserted[0]["barn_id"] == PRIMARY_BARN_ID


def test_no_two_argument_barn_get_remains_on_a_write_path():
    """Source pin: the only surviving two-arg .get() is the read filter in
    _append_duplicate_note, which echoes the completion doc's own value back
    into a query and writes no barn_id anywhere."""
    src = (ROOT / "backend" / "task_engine.py").read_text(encoding="utf-8")
    sites = [m.start() for m in re.finditer(r'\.get\("barn_id", PRIMARY_BARN_ID\)', src)]
    assert len(sites) == 1, f"expected exactly one read-only site, found {len(sites)}"
    enclosing_def = src.rfind("\n    async def ", 0, sites[0])
    assert src[enclosing_def:sites[0]].startswith("\n    async def _append_duplicate_note(")


# --------------------------------------------------------------------------
# Gap 2 -- per-block readiness
# --------------------------------------------------------------------------
class _PingOkDB:
    async def command(self, *a, **k):
        return {"ok": 1}


def _endpoint(path):
    router = build_router(_PingOkDB())
    return next(r.endpoint for r in router.routes if r.path == path)


def _ready():
    resp = asyncio.run(_endpoint("/health/ready")())
    return resp.status_code, json.loads(resp.body)


def test_readiness_is_503_when_any_index_block_failed(clean_runtime_state):
    for name in runtime_state.INDEX_BLOCKS:
        runtime_state.mark_index_block(name, True)
    runtime_state.mark_index_block("billing_dedup", False)

    status, body = _ready()

    assert status == 503
    assert body["status"] == "degraded"
    assert body["database"] == "connected", "the DB ping was fine; the index block is the cause"
    assert body["indexes_ensured"] is False
    assert body["index_blocks_failed"] == ["billing_dedup"]


def test_readiness_is_200_only_when_every_block_succeeded(clean_runtime_state):
    for name in runtime_state.INDEX_BLOCKS:
        runtime_state.mark_index_block(name, True)

    status, body = _ready()

    assert status == 200
    assert body["status"] == "ok"
    assert body["indexes_ensured"] is True
    assert body["index_blocks_failed"] == []
    assert body["index_blocks_pending"] == []


def test_indexes_ensured_does_not_latch_on_the_first_block(clean_runtime_state):
    """The pre-fix bug: the flag went True after the task-engine block alone."""
    runtime_state.mark_index_block("task_engine", True)

    status, body = _ready()

    assert body["indexes_ensured"] is False
    assert "billing_dedup" in body["index_blocks_pending"]
    # a block that hasn't run yet is not a failure -- readiness keeps its
    # previous meaning during the startup window
    assert status == 200


def test_legacy_health_endpoint_is_untouched_by_index_blocks(clean_runtime_state):
    runtime_state.mark_index_block("horse_ledger", False)

    resp = asyncio.run(_endpoint("/health")())
    body = json.loads(resp.body)

    assert resp.status_code == 200
    assert "index_blocks_failed" not in body and "indexes_ensured" not in body


def test_unknown_block_name_fails_loudly(clean_runtime_state):
    with pytest.raises(KeyError):
        runtime_state.mark_index_block("not_a_block", True)
    with pytest.raises(KeyError):
        runtime_state.mark_index_block_skipped("not_a_block")


def test_a_block_disabled_by_config_does_not_hold_indexes_ensured_false(clean_runtime_state):
    """First boot of the per-block tracking on the Gate D app-development
    service: DISABLE_OWNER_DIGEST is set there, so the owner_digest block
    never ran, stayed pending, and the boot log read
    ``indexes_ensured=False index_blocks_failed=none`` with nothing left
    to run -- and the documented Gate D target (`indexes_ensured=true`)
    could never be met. A skipped block has nothing to ensure."""
    for name in runtime_state.INDEX_BLOCKS:
        if name != "owner_digest":
            runtime_state.mark_index_block(name, True)
    runtime_state.mark_index_block_skipped("owner_digest")

    status, body = _ready()

    assert status == 200
    assert body["status"] == "ok"
    assert body["indexes_ensured"] is True
    assert body["index_blocks_failed"] == []
    assert body["index_blocks_pending"] == []
    assert body["index_blocks_skipped"] == ["owner_digest"]


def test_a_skipped_block_never_masks_a_failed_or_pending_one(clean_runtime_state):
    runtime_state.mark_index_block_skipped("owner_digest")
    runtime_state.mark_index_block("task_engine", False)

    status, body = _ready()

    assert status == 503
    assert body["indexes_ensured"] is False
    assert body["index_blocks_failed"] == ["task_engine"]
    assert body["index_blocks_skipped"] == ["owner_digest"]
    assert "billing_dedup" in body["index_blocks_pending"]


def test_owner_digest_reports_skipped_when_disabled_by_config():
    """Source pin: the DISABLE_OWNER_DIGEST branch must report the block as
    skipped rather than leaving it pending forever."""
    src = (ROOT / "backend" / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert 'mark_index_block_skipped("owner_digest")' in src


def test_every_tracked_block_is_reported_from_lifespan():
    """Keep INDEX_BLOCKS and core/lifespan.py in sync: every name must be
    reported with both outcomes, and the old single latch must be gone."""
    src = (ROOT / "backend" / "core" / "lifespan.py").read_text(encoding="utf-8")
    assert "mark_indexes_ensured" not in src
    for name in runtime_state.INDEX_BLOCKS:
        assert f'mark_index_block("{name}", True)' in src, name
        assert f'mark_index_block("{name}", False)' in src, name
