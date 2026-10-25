"""Seven caller scenarios; fake storage does not prove native transaction fences.

Only the actual owned _main definition is compiled. The script's eager dotenv,
Motor imports and __main__ entry are never evaluated. The component models do
not certify the real barn lookup, Identity witness or external protection.
"""
import ast
import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


class Store:
    def __init__(self):
        self.rows = {
            "invites": [{"_id": "invite-physical", "id": "invite", "status": "accepted",
                         "barn_id": "destination", "accepted_user_id": "subject",
                         "accepted_membership_id": "membership", "accepted_at": "original-time"}],
            "users": [{"_id": "user-physical", "id": "subject", "email": "synthetic@example.invalid",
                       "barn_id": "old", "updated_at": "old-time"}],
            "account_memberships": [{"_id": "member-physical", "id": "membership", "user_id": "subject",
                                     "barn_id": "old", "updated_at": "old-time"},
                                    {"_id": "other-physical", "id": "unrelated", "user_id": "other",
                                     "barn_id": "keep"}],
            "onboarding_progress": [{"_id": "progress-physical", "user_id": "subject", "barn_id": "old"}],
            "barns": [{"_id": "barn-physical", "id": "destination"}], "barn": [], "audit_log": [],
        }
        self.events = []
        self.fail = None
        self.conflict = None
        self.commit_failure = None
        self.abort_failure = False
        self.readiness = True
        self.closed = False
        self.db = Database(self)
        self.session = Session(self)
        self.db.client = self

    def __getitem__(self, name):
        assert name == "synthetic"
        return self.db

    async def start_session(self):
        return self.session

    def close(self):
        self.closed = True


class Session:
    def __init__(self, store):
        self.store = store
        self.client = store
        self.in_transaction = False
        self.number = 1
        self.commits = 0
        self.aborts = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False  # No native session cleanup/rollback claim from this model.

    def start_transaction(self, *, read_concern, write_concern):
        assert read_concern.document == {"level": "snapshot"}
        assert write_concern.document == {"w": "majority"}
        self.before = deepcopy(self.store.rows)
        self.in_transaction = True

    async def abort_transaction(self):
        self.aborts += 1
        self.store.events.append(("abort", self))
        if self.store.abort_failure == "cancel":
            raise asyncio.CancelledError()
        if self.store.abort_failure:
            raise RuntimeError("synthetic abort unavailable")
        self.store.rows = deepcopy(self.before)
        self.in_transaction = False

    async def commit_transaction(self):
        self.commits += 1
        self.store.events.append(("commit", self))
        self.in_transaction = False
        if self.store.commit_failure == "cancel":
            raise asyncio.CancelledError()
        if self.store.commit_failure:
            # Model an applied commit with a lost acknowledgement, not a rollback.
            raise RuntimeError("synthetic acknowledgement lost")


def matches(row, query):
    if "$and" in query:
        return all(matches(row, part) for part in query["$and"])
    for field, expected in query.items():
        if isinstance(expected, dict):
            if "$exists" in expected and (field in row) is not expected["$exists"]:
                return False
            if "$eq" in expected and (field not in row or row[field] != expected["$eq"]):
                return False
        elif row.get(field) != expected:
            return False
    return True


def project(row, fields):
    if any(fields.values()):
        return {k: deepcopy(v) for k, v in row.items() if fields.get(k)}
    return {k: deepcopy(v) for k, v in row.items() if fields.get(k) != 0}


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def limit(self, value):
        assert value == 2
        return self

    async def to_list(self, *, length):
        assert length == 2
        return deepcopy(self.rows[:length])


class Database:
    def __init__(self, store):
        self.store = store

    def __getitem__(self, name):
        return Collection(self.store, name)

    def __getattr__(self, name):
        if name in self.store.rows:
            return self[name]
        raise AssertionError(f"Unexpected collection: {name}")


class Collection:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def check(self, operation, session):
        assert session is self.store.session and session.in_transaction
        self.store.events.append((operation, self.name, session))

    def find(self, query, fields, *, session):
        self.check("find", session)
        return Cursor([project(r, fields) for r in self.store.rows[self.name] if matches(r, query)])

    async def find_one(self, query, fields, *, session):
        self.check("find_one", session)
        return next((project(r, fields) for r in self.store.rows[self.name] if matches(r, query)), None)

    async def update_one(self, query, update, *, upsert, session):
        self.check("update", session)
        assert upsert is False
        assert "$and" in query and "_id" in query["$and"][0]
        if self.store.fail == self.name:
            raise RuntimeError("synthetic write failed")
        if self.store.fail == "cancel" and self.name == "account_memberships":
            raise asyncio.CancelledError()
        if self.store.conflict == self.name:
            self.store.rows[self.name][0]["updated_at"] = "concurrent-change"
        found = [r for r in self.store.rows[self.name] if matches(r, query)]
        for row in found:
            row.update(deepcopy(update["$set"]))
        return SimpleNamespace(acknowledged=True, matched_count=len(found))

    async def insert_one(self, row, *, session):
        self.check("insert", session)
        assert self.name == "audit_log"
        if self.store.fail == "audit_log":
            raise RuntimeError("synthetic audit failed")
        self.store.rows[self.name].append(deepcopy(row))
        return SimpleNamespace(acknowledged=True, inserted_id=row["_id"])


@pytest.fixture
def repair(monkeypatch):
    source = Path(__file__).parents[1] / "scripts" / "repair_invite_barn.py"
    tree = ast.parse(source.read_text())
    functions = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_main"]
    assert len(functions) == 1
    store = Store()
    package = ModuleType("core")
    package.__path__ = []
    component = ModuleType("core.account_memberships")

    def transaction(db, session):
        assert db is store.db and session.client is db.client and session.in_transaction
        return session.number

    async def witness(db, *, user_ids, session):
        transaction(db, session)
        store.events.append(("witness", tuple(user_ids), session))
        if not store.readiness:
            raise RuntimeError("synthetic closed readiness")
        assert user_ids == ["subject"]

    component._principal_transaction = transaction
    component.witness_membership_change = witness
    monkeypatch.setitem(sys.modules, "core", package)
    monkeypatch.setitem(sys.modules, "core.account_memberships", component)

    async def barn_lookup(view, target, projection):
        # Component model: both fixed reads must receive the actual session.
        platform = await view.barns.find_one({"id": target}, {"_id": 0})
        legacy = await view.barn.find_one({"id": target}, {"_id": 0})
        result = platform or legacy
        return project(result, projection) if result else None

    async def protect(*, db, session, basis):
        transaction(db, session)
        assert basis["invite"]["_id"] == "invite-physical"
        assert basis["target_barn_id"] == "destination"
        store.events.append(("protect", basis, session))
        if store.conflict == "invite_basis":
            raise RuntimeError("synthetic external basis protection conflict")
        if store.conflict == "attempt":
            session.number += 1

    def factory(uri):
        assert uri == "synthetic://never-connect"
        return store

    import datetime
    scope = {"_parse_args": lambda: SimpleNamespace(invite_id="invite"),
             "AsyncIOMotorClient": factory, "os": SimpleNamespace(environ={"MONGO_URL": "synthetic://never-connect", "DB_NAME": "synthetic"}),
             "MEMBERSHIP_COLLECTION": "account_memberships", "find_barn_doc": barn_lookup,
             "datetime": datetime.datetime, "timezone": datetime.timezone, "sys": sys}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), scope)
    return SimpleNamespace(store=store, run=lambda protected=True: asyncio.run(
        scope["_main"](_protect_basis=protect if protected else None)))


def test_one_session_repair_and_original_attribution(repair, capsys):
    original = deepcopy(repair.store.rows)
    repair.run()
    store = repair.store
    assert store.session.commits == 1 and store.session.aborts == 0 and store.closed
    assert store.rows["invites"] == original["invites"]
    assert store.rows["account_memberships"][1] == original["account_memberships"][1]
    for collection in ("users", "account_memberships", "onboarding_progress"):
        assert store.rows[collection][0]["barn_id"] == "destination"
        assert store.rows[collection][0]["_id"] == original[collection][0]["_id"]
    audit, = store.rows["audit_log"]
    assert audit["action"] == "admin.invite.barn_repaired" and audit["resource_id"] == "invite"
    assert audit["actor_email"] == audit["actor_role"] == "(cli)"
    assert audit["metadata"] == {"user_id": "subject", "membership_id": "membership", "invite_barn": "destination",
                                  "before": {"user": "old", "membership": "old", "onboarding_progress": "old"}, "finding": "F-25-2"}
    labels = [e[0] for e in store.events]
    assert labels.index("protect") < labels.index("witness") < labels.index("update") < labels.index("insert") < labels.index("commit")
    assert all(e[-1] is store.session for e in store.events)
    assert "AFTER:" in capsys.readouterr().out


@pytest.mark.parametrize("problem", ["missing_user", "ambiguous_user", "missing_membership", "ambiguous_membership", "wrong_owner", "nonaccepted", "missing_barn"])
def test_missing_ambiguous_or_wrong_owner_never_changes_rows(repair, problem, capsys):
    rows = repair.store.rows
    if problem == "missing_user": rows["users"] = []
    elif problem == "ambiguous_user": rows["users"].append({**rows["users"][0], "_id": "duplicate"})
    elif problem == "missing_membership": rows["account_memberships"] = []
    elif problem == "ambiguous_membership": rows["account_memberships"].append({**rows["account_memberships"][0], "_id": "duplicate"})
    elif problem == "wrong_owner": rows["account_memberships"][0]["user_id"] = "other"
    elif problem == "nonaccepted": rows["invites"][0]["status"] = "pending"
    else: rows["barns"] = []
    before = deepcopy(rows)
    with pytest.raises((RuntimeError, SystemExit)): repair.run()
    assert repair.store.rows == before and repair.store.session.commits == 0
    assert not any(e[0] in {"witness", "update", "insert"} for e in repair.store.events)
    assert "AFTER:" not in capsys.readouterr().out


@pytest.mark.parametrize("collection", ["users", "account_memberships", "onboarding_progress", "invite_basis"])
def test_preimage_or_protected_basis_conflict_aborts(repair, collection, capsys):
    before = deepcopy(repair.store.rows)
    repair.store.conflict = collection
    with pytest.raises(RuntimeError): repair.run()
    assert repair.store.session.aborts == 1 and repair.store.session.commits == 0
    assert repair.store.rows == before  # Fake model only, not native rollback proof.
    assert "AFTER:" not in capsys.readouterr().out


@pytest.mark.parametrize("phase", ["users", "account_memberships", "onboarding_progress", "audit_log", "cancel", "abort_failure"])
def test_write_audit_or_cancellation_failure_never_reports_success(repair, phase, capsys):
    before = deepcopy(repair.store.rows)
    repair.store.fail = "audit_log" if phase == "abort_failure" else phase
    repair.store.abort_failure = phase == "abort_failure"
    error = asyncio.CancelledError if phase == "cancel" else RuntimeError
    with pytest.raises(error): repair.run()
    assert repair.store.session.aborts == 1 and repair.store.session.commits == 0
    if phase != "abort_failure": assert repair.store.rows == before
    output = capsys.readouterr()
    assert "AFTER:" not in output.out and "OK — audit_log" not in output.out
    if phase == "abort_failure": assert "UNKNOWN: repair abort not confirmed" in output.err


@pytest.mark.parametrize("variant", ["already_bound", "already_bound_without_progress", "already_bound_abort_error", "already_bound_abort_cancel", "repair_without_progress", "null_barns"])
def test_no_change_and_optional_onboarding_preserve_actual_behavior(repair, variant, capsys):
    rows = repair.store.rows
    if "without_progress" in variant: rows["onboarding_progress"] = []
    if variant.startswith("already_bound"):
        for name in ("users", "account_memberships", "onboarding_progress"):
            if rows[name]: rows[name][0]["barn_id"] = "destination"
        before = deepcopy(rows)
        if variant in {"already_bound_abort_error", "already_bound_abort_cancel"}:
            repair.store.abort_failure = "cancel" if variant.endswith("cancel") else True
            error = asyncio.CancelledError if variant.endswith("cancel") else RuntimeError
            with pytest.raises(error): repair.run(protected=False)
            output = capsys.readouterr()
            assert "UNKNOWN: repair abort not confirmed" in output.err
            assert "Do not retry automatically" in output.err
            assert "already bound" not in output.out and "AFTER:" not in output.out
            assert "OK — audit_log" not in output.out
        else:
            repair.run(protected=False)
            assert "already bound" in capsys.readouterr().out
        assert repair.store.rows == before and repair.store.session.commits == 0
        assert repair.store.session.aborts == 1 and repair.store.closed
        assert not any(e[0] in {"protect", "witness", "update", "insert"} for e in repair.store.events)
    else:
        if variant == "null_barns":
            rows["users"][0]["barn_id"] = rows["account_memberships"][0]["barn_id"] = None
        repair.run()
        assert repair.store.session.commits == 1
        if variant == "repair_without_progress": assert repair.store.rows["onboarding_progress"] == []
        assert repair.store.rows["users"][0]["barn_id"] == "destination"


@pytest.mark.parametrize("outcome", ["ack_lost", "cancel"])
def test_uncertain_commit_retains_locator_without_success_or_replay(repair, outcome, capsys):
    repair.store.commit_failure = outcome
    error = asyncio.CancelledError if outcome == "cancel" else RuntimeError
    with pytest.raises(error): repair.run()
    store = repair.store
    assert store.session.commits == 1 and store.session.aborts == 0
    audit, = store.rows["audit_log"]
    assert len([e for e in store.events if e[0] == "witness"]) == 1
    output = capsys.readouterr()
    assert "UNKNOWN: repair commit not confirmed" in output.err and str(audit["_id"]) in output.err
    assert "Do not retry automatically" in output.err and "AFTER:" not in output.out
    assert "OK — audit_log" not in output.out


@pytest.mark.parametrize("missing", ["protection", "readiness", "attempt"])
def test_unbound_contract_or_changed_attempt_cannot_apply(repair, missing, capsys):
    before = deepcopy(repair.store.rows)
    if missing == "readiness": repair.store.readiness = False
    if missing == "attempt": repair.store.conflict = "attempt"
    with pytest.raises(RuntimeError): repair.run(protected=missing != "protection")
    assert repair.store.rows == before and repair.store.session.commits == 0
    assert not any(e[0] in {"update", "insert"} for e in repair.store.events)
    assert "AFTER:" not in capsys.readouterr().out
