"""PCL-07 query failures, isolated from the application and live clients.

Normal unittest/pytest collection imports only stdlib. Each case runs in a
fresh ``-I -B -S`` child; FastAPI's exception, the ledger collaborator and
core.config's inbox_proven are explicit local fakes. No app fixture or product
dependency is imported here.
This proves the helper boundary, not route authentication or live authority.
"""
from __future__ import annotations

import asyncio
import copy
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import types
import unittest


UNAVAILABLE = "Provider access is temporarily unavailable"
SENSITIVE_ERROR = "synthetic private target-barn/provider details"


class _HTTPException(Exception):
    def __init__(self, status_code, detail=None, headers=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.headers = headers


class _Cursor:
    def __init__(self, rows, error=False):
        self.rows = rows
        self.error = error

    async def to_list(self, length):
        if self.error:
            raise RuntimeError(SENSITIVE_ERROR)
        return copy.deepcopy(self.rows)


class _Collection:
    def __init__(self, rows=(), failure=None):
        self.rows = copy.deepcopy(list(rows))
        self.failure = failure
        self.reads = []

    def find(self, query, projection):
        self.reads.append(("find", copy.deepcopy(query), copy.deepcopy(projection)))
        if self.failure == "find":
            raise RuntimeError(SENSITIVE_ERROR)
        return _Cursor(self.rows, error=self.failure == "cursor")

    async def find_one(self, query, projection):
        self.reads.append(("find_one", copy.deepcopy(query), copy.deepcopy(projection)))
        return copy.deepcopy(self.rows[0]) if self.rows else None

    def __getattr__(self, name):
        raise AssertionError(f"Unexpected collection operation: {name}")


class _Database:
    def __init__(self, *, barns=(), failure=None, assignments=None, ledger=()):
        self.service_providers = _Collection([{"id": "provider-catalog"}])
        self.horse_provider_assignments = _Collection(
            [{"horse_id": "horse-a", "barn_id": "barn-a", "category": "vet"}]
            if assignments is None else assignments
        )
        self.barns = _Collection(barns, failure=failure)
        self.horses = _Collection([{"id": "horse-a", "barn_id": "barn-a"}])
        self.ledger = copy.deepcopy(list(ledger))

    def __getattr__(self, name):
        raise AssertionError(f"Unexpected database collection: {name}")

    def snapshot(self):
        return copy.deepcopy({
            "providers": self.service_providers.rows,
            "assignments": self.horse_provider_assignments.rows,
            "barns": self.barns.rows,
            "horses": self.horses.rows,
            "ledger": self.ledger,
        })


def _load_isolated_helper():
    # Guards are installed only in the disposable child, never in CI's pytest
    # process. Allow stdlib and the explicit fake collaborators only.
    class StdlibOnly(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] not in sys.stdlib_module_names:
                raise AssertionError(f"Unexpected dependency import: {fullname}")
            return None

    def prohibit_effects(event, args):
        if event == "socket.__new__" and args[1] != socket.AF_UNIX:
            raise AssertionError("Internet socket construction is forbidden")
        if event.startswith(("socket.connect", "socket.getaddrinfo", "socket.gethostby")):
            raise AssertionError("Network access is forbidden")
        if event in {"subprocess.Popen", "os.system", "os.fork", "os.exec", "os.posix_spawn"}:
            raise AssertionError("Child process creation is forbidden")
        if event == "open":
            mode, flags = args[1], args[2]
            if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            ):
                raise AssertionError("File writes are forbidden")

    sys.meta_path.insert(0, StdlibOnly())
    sys.addaudithook(prohibit_effects)
    fastapi = types.ModuleType("fastapi")
    fastapi.HTTPException = _HTTPException
    core = types.ModuleType("core")
    core.__path__ = []
    ledger = types.ModuleType("core.horse_ledger_grants")

    async def provider_grant_rows(db, user):
        return copy.deepcopy(db.ledger)

    def redact_horse(horse, keys):
        return {key: value for key, value in horse.items() if key not in keys}

    ledger.provider_grant_rows = provider_grant_rows
    ledger.redact_horse = redact_horse
    core.horse_ledger_grants = ledger
    # The catalogue email link asks core.config.inbox_proven (lead, 9 Nov 2026); this is its one-line rule, verbatim.
    config = types.ModuleType("core.config")
    config.inbox_proven = lambda user: user.get("email_verified") is not False
    core.config = config
    sys.modules.update({"fastapi": fastapi, "core": core, "core.horse_ledger_grants": ledger, "core.config": config})
    source = Path(__file__).resolve().parents[1] / "core" / "provider_access.py"
    spec = importlib.util.spec_from_file_location("pcl07_subject", source)
    subject = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(subject)
    return subject


async def _exercise(case, subject):
    user = {"id": "provider-user", "role": "veterinarian", "barn_id": "home-barn"}
    if case.startswith("failure_"):
        _, entrypoint, failure = case.split("_")
        db = _Database(failure=failure)
        before = db.snapshot()
        try:
            if entrypoint == "grants":
                await subject.provider_grants(db, user)
            elif entrypoint == "ids":
                await subject.provider_granted_horse_ids(db, user)
            else:
                await subject.require_provider_horse_access(db, user, "horse-a")
        except _HTTPException as exc:
            assert exc.status_code == 503, (exc.status_code, exc.detail)
            assert exc.detail == UNAVAILABLE, exc.detail
            assert SENSITIVE_ERROR not in str(exc)
            assert exc.__suppress_context__, "Do not expose the lookup exception as a cause"
        else:
            raise AssertionError("Lookup failure returned a successful grant/access result")
        assert not db.horses.reads, "Failed target-barn lookup must stop horse reads"
        assert db.snapshot() == before, "Failure must not mutate stored rows"
        return

    if case == "active_disabled":
        rows = [{"horse_id": "horse-a", "barn_id": "barn-a", "category": "vet"},
                {"horse_id": "horse-b", "barn_id": "barn-b", "category": "vet"}]
        db = _Database(assignments=rows, barns=[{"id": "barn-a", "status": "active"},
                                              {"id": "barn-b", "status": " DISABLED "}])
        before = db.snapshot()
        assert await subject.provider_grants(db, user) == [rows[0]]
        assert db.snapshot() == before
        db.barns.rows[0]["status"] = "disabled"
        assert await subject.provider_grants(db, user) == [], "Each call must read current barn status"
        assert len(db.barns.reads) == 2
    elif case == "legacy_missing_incomplete":
        for barns in [[], [{"id": "barn-a"}], [{"id": "barn-a", "status": None}],
                      [{"id": "barn-a", "status": ""}], [{"id": "barn-a", "status": "unknown"}]]:
            db = _Database(barns=barns)
            assert await subject.provider_grants(db, user) == db.horse_provider_assignments.rows
        db = _Database(assignments=[{"horse_id": "horse-a", "category": "vet"}])
        assert await subject.provider_granted_horse_ids(db, user) == ["horse-a"]
    elif case == "legacy_malformed":
        # Existing malformed-row behavior is deliberately outside the lookup
        # exception repair, including failure after a valid disabled row.
        for bad in [{"status": "disabled"}, {"id": "barn-a", "status": 42}]:
            db = _Database(barns=[{"id": "barn-a", "status": "disabled"}, bad])
            assert await subject.provider_granted_horse_ids(db, user) == ["horse-a"]
    elif case == "category_and_ledger":
        selected = {"horse_id": "horse-a", "barn_id": "barn-a", "category": "vet", "redactions": ["owner_name"]}
        ledger = {"horse_id": "horse-b", "barn_id": "barn-b", "category": "vet", "redactions": ["owner_name"]}
        db = _Database(assignments=[selected, {"horse_id": "farrier-horse", "category": "farrier"},
                                    {"category": "vet"}], ledger=[ledger],
                       barns=[{"id": "barn-a", "status": "active"}, {"id": "barn-b", "status": "active"}])
        before = db.snapshot()
        assert await subject.provider_grants(db, user) == [selected, ledger]
        assert db.snapshot() == before
    elif case == "redacted_access":
        db = _Database(assignments=[{"horse_id": "horse-a", "barn_id": "barn-a", "category": "vet", "redactions": ["owner_name"]}],
                       barns=[{"id": "barn-a", "status": "active"}])
        db.horses.rows[0]["owner_name"] = "synthetic private owner"
        before = db.snapshot()
        horse = await subject.require_provider_horse_access(db, user, "horse-a")
        assert horse == {"id": "horse-a", "barn_id": "barn-a"}
        assert db.horses.reads[0][1] == {"id": "horse-a", "barn_id": "barn-a"}
        assert db.snapshot() == before
    elif case == "no_grants":
        db = _Database(assignments=[], failure="find")
        assert await subject.provider_grants(db, user) == []
        assert not db.barns.reads
        try:
            await subject.require_provider_horse_access(db, user, "horse-a")
        except _HTTPException as exc:
            assert (exc.status_code, exc.detail) == (404, "Horse not found")
        else:
            raise AssertionError("Missing grant must retain its 404")
        assert not db.horses.reads
    elif case == "nonprovider":
        db = _Database(failure="find")
        assert await subject.provider_grants(db, {"id": "owner", "role": "owner"}) == []
        assert not db.service_providers.reads and not db.horse_provider_assignments.reads and not db.barns.reads
    else:
        raise AssertionError(f"Unknown isolated case: {case}")


class TestProviderTargetBarnLookup(unittest.TestCase):
    def run_case(self, case):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(Path(__file__).resolve()), "--isolated-case", case],
            capture_output=True, text=True, timeout=15, check=False,
            env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {"case": case, "passed": True})

    def test_grants_find_failure(self):
        self.run_case("failure_grants_find")

    def test_grants_cursor_failure(self):
        self.run_case("failure_grants_cursor")

    def test_ids_find_failure(self):
        self.run_case("failure_ids_find")

    def test_ids_cursor_failure(self):
        self.run_case("failure_ids_cursor")

    def test_require_access_find_failure(self):
        self.run_case("failure_access_find")

    def test_require_access_cursor_failure(self):
        self.run_case("failure_access_cursor")

    def test_active_and_disabled_barns_refresh(self):
        self.run_case("active_disabled")

    def test_legacy_missing_and_incomplete_barns(self):
        self.run_case("legacy_missing_incomplete")

    def test_legacy_malformed_rows_unchanged(self):
        self.run_case("legacy_malformed")

    def test_category_and_ledger_redactions_preserved(self):
        self.run_case("category_and_ledger")

    def test_successful_horse_access_preserves_redaction(self):
        self.run_case("redacted_access")

    def test_no_grants_skips_barn_lookup_and_keeps_404(self):
        self.run_case("no_grants")

    def test_nonprovider_skips_queries(self):
        self.run_case("nonprovider")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--isolated-case":
        selected_case = sys.argv[2]
        helper = _load_isolated_helper()
        asyncio.run(_exercise(selected_case, helper))
        print(json.dumps({"case": selected_case, "passed": True}))
    else:
        unittest.main()
