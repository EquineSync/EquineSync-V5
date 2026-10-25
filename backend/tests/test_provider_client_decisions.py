"""PCL01-A synthetic specifications; run directly only after execution admission.

Proposed: python3.11 -I -B -S backend/tests/test_provider_client_decisions.py
No pytest, conftest, application/package import, Mongo, network or installation.
Preimport dependency fakes and module state are restored after loading the exact
sibling core file. These fakes prove control flow, never Mongo transaction/races.
The fixture authority is synthetic; it is not an owner/minor/guardian policy.
"""
import ast
import asyncio
import copy
import importlib.util
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import signal
import sys
from types import ModuleType, SimpleNamespace
import unittest


CORE_PATH = Path(__file__).resolve().parents[1] / "core" / "provider_client_decisions.py"
NOW = datetime(2026, 10, 22, 12, tzinfo=timezone.utc)


@contextmanager
def isolated_core():
    """Never resolve the repository's core package or installed pymongo."""
    names = ("pymongo", "pymongo.read_concern", "pymongo.write_concern", "_pcl01a_isolated_core")
    sentinel = object()
    previous = {name: sys.modules.get(name, sentinel) for name in names}
    package = ModuleType("pymongo")
    package.__path__ = []
    read = ModuleType("pymongo.read_concern")
    write = ModuleType("pymongo.write_concern")

    class Concern:
        def __init__(self, value):
            self.value = value

    read.ReadConcern = Concern
    write.WriteConcern = Concern
    package.read_concern, package.write_concern = read, write
    try:
        sys.modules.update({"pymongo": package, "pymongo.read_concern": read,
                            "pymongo.write_concern": write})
        spec = importlib.util.spec_from_file_location(names[-1], CORE_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[names[-1]] = module
        spec.loader.exec_module(module)
        yield module
    finally:
        for name, old in previous.items():
            if old is sentinel:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


def matches(row, query):
    for key, value in query.items():
        if key == "$and":
            if not all(matches(row, part) for part in value):
                return False
        elif isinstance(value, dict) and "$exists" in value:
            if (key in row) != value["$exists"]:
                return False
        elif isinstance(value, dict) and "$eq" in value:
            if key not in row or row[key] != value["$eq"]:
                return False
        elif row.get(key) != value:
            return False
    return True


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, length):
        return copy.deepcopy(self.rows[:length])


class Collection:
    def __init__(self, database, name):
        self.database, self.name = database, name

    def find(self, query, projection, *, session):
        self.database.require_session(session)
        if self.database.fail_reads:
            raise RuntimeError("synthetic unavailable read")
        rows = [row for row in self.database.rows.get(self.name, []) if matches(row, query)]
        return Cursor([{k: v for k, v in row.items() if projection.get(k)} for row in rows])

    async def insert_one(self, document, *, session):
        self.database.require_session(session)
        self.database.write("insert:" + self.name)
        rows = self.database.rows.setdefault(self.name, [])
        if any(row["id"] == document["id"] for row in rows):
            raise RuntimeError("synthetic duplicate ID")
        rows.append({"_id": document["id"], **copy.deepcopy(document)})
        return SimpleNamespace(inserted_id=document["id"])

    async def update_one(self, query, update, *, session):
        self.database.require_session(session)
        self.database.write("update:" + self.name)
        rows = [r for r in self.database.rows.get(self.name, []) if matches(r, query)]
        if not rows:
            return SimpleNamespace(matched_count=0, modified_count=0)
        row = rows[0]
        before = copy.deepcopy(row)
        for op, changes in update.items():
            if op == "$set":
                row.update(copy.deepcopy(changes))
            elif op == "$inc":
                for key, increment in changes.items():
                    row[key] = row.get(key, 0) + increment
            elif op == "$addToSet":
                for key, value in changes.items():
                    if value not in row.setdefault(key, []):
                        row[key].append(value)
            else:
                raise AssertionError("unsupported synthetic update")
        return SimpleNamespace(matched_count=1, modified_count=int(before != row))


class Session:
    def __init__(self, database):
        self.database = database

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.database.working = None

    async def with_transaction(self, callback, **options):
        assert options["read_concern"].value == "snapshot"
        assert options["write_concern"].value == "majority"
        assert options["max_commit_time_ms"] == 10000
        db = self.database
        for attempt in range(2 if db.retry_callback else 1):
            db.working = copy.deepcopy(db.data)
            db.active_session = self
            try:
                result = await callback(self)
                db.attempt_documents.append(copy.deepcopy(db.working))
                if db.retry_callback and attempt == 0:
                    db.working = None
                    if db.before_retry:
                        db.before_retry(db)
                    continue
                db.data = db.working
                db.working = None
                if db.lose_commit_reply:
                    raise RuntimeError("synthetic unknown commit reply")
                return result
            finally:
                db.working = None
                db.active_session = None


class Database:
    def __init__(self, data):
        self.data = copy.deepcopy(data)
        self.working = None
        self.client = self
        self.active_session = None
        self.writes = []
        self.fail_at = None
        self.fail_reads = False
        self.unsupported = False
        self.retry_callback = False
        self.before_retry = None
        self.lose_commit_reply = False
        self.attempt_documents = []

    @property
    def rows(self):
        return self.working if self.working is not None else self.data

    def __getitem__(self, name):
        return Collection(self, name)

    def require_session(self, session):
        if session is not self.active_session or self.working is None:
            raise AssertionError("every database operation must be session-bound")

    async def start_session(self):
        if self.unsupported:
            raise RuntimeError("synthetic unsupported transaction")
        return Session(self)

    def write(self, label):
        self.writes.append(label)
        if self.fail_at == len(self.writes):
            raise RuntimeError("synthetic failure at write boundary")


def fixture():
    def row(identity, **values):
        return {"_id": identity, "id": identity, "authority_revision": 1, **values}
    return {
        "users": [row("owner", synthetic_approve=True, synthetic_proof_read=True,
                      fixture_description="adult synthetic actor; not an age gate"),
                  row("provider", synthetic_provider=True)],
        "provider_client_requests": [row("request", owner_user_id="owner", provider_user_id="provider",
                                        status="pending", expires_at=(NOW + timedelta(days=1)).isoformat())],
        "horses": [row(h, synthetic_approver="owner", ledger_viewer_user_ids=[])
                   for h in ("H0", "H1", "H2", "H3")],
        "horse_access_grants": [row("independent", horse_id="H0", status="active", history=["preserved"])],
    }


class SyntheticAdapter:
    """Test-only explicit authority. Never maps production ownership fields."""
    contract_id = "synthetic-provider-approval-v1"

    def __init__(self, core):
        self.c = core
        self.reuse = {}
        self.invalid_basis = False
        self.omit_binding = None
        self.projection = core.PROOF_FIELDS

    async def approval(self, view, intent, now):
        c = self.c
        if self.invalid_basis:
            return True
        actor = await view.observe("users", intent.actor_id, ("synthetic_approve", "authority_revision"))
        provider = await view.observe("users", intent.provider_id, ("synthetic_provider", "authority_revision"))
        request = await view.observe(c.REQUESTS, intent.request_id, (
            "owner_user_id", "provider_user_id", "status", "expires_at", c.PROOF, "authority_revision"))
        if not actor.values.get("synthetic_approve") or not provider.values.get("synthetic_provider"):
            raise c.ContractError("synthetic authority denied")
        bindings = [c.Binding("actor", actor), c.Binding("provider", provider), c.Binding("request", request)]
        plans = []
        for horse_id in intent.horse_ids:
            horse = await view.observe("horses", horse_id, ("synthetic_approver", "authority_revision"))
            if horse.values.get("synthetic_approver") != intent.actor_id:
                raise c.ContractError("synthetic horse decision not authorized")
            bindings.append(c.Binding("horse:" + horse_id, horse))
            if horse_id in self.reuse:
                grant_id = self.reuse[horse_id]
                grant = await view.observe(c.GRANTS, grant_id, (
                    "horse_id", "grantee_user_id", "grant_type", "category", "status",
                    "starts_at", "ends_at", "redactions", "scope", "history", "authority_revision"))
                bindings.append(c.Binding("grant:" + grant_id, grant))
                plans.append(c.GrantPlan(horse_id, reuse_id=grant_id))
            else:
                terms = {"barn_id": "synthetic-barn", "horse_id": horse_id,
                         "grant_type": "ledger_view", "category": "provider",
                         "grantee_user_id": intent.provider_id, "grantee_email": None,
                         "granted_by_user_id": intent.actor_id, "granted_by_role": "synthetic-authorized-actor",
                         "status": "active", "scope": ["read"], "redactions": [], "ends_at": None,
                         "retained_after_revocation": {"authored_records": True},
                         "note": "synthetic accepted terms", "revoked_at": None}
                plans.append(c.GrantPlan(horse_id, terms_json=json.dumps(terms, sort_keys=True)))
        bindings = tuple(b for b in bindings if b.purpose != self.omit_binding)
        return c.Authority(c.ACTION, intent.actor_id, intent.request_id, intent.addressed_owner_id,
                           intent.provider_id, intent.horse_ids, ("synthetic accepted scope only",),
                           bindings, tuple(plans))

    async def proof_access(self, view, reader_id, request_id, now):
        c = self.c
        reader = await view.observe("users", reader_id, ("synthetic_proof_read", "authority_revision"))
        request = await view.observe(c.REQUESTS, request_id, ("owner_user_id", "authority_revision"))
        if not reader.values.get("synthetic_proof_read"):
            raise c.ContractError("synthetic proof access denied")
        return c.ProofAccess(c.READ_ACTION, reader_id, request_id, ("synthetic proof projection only",),
                             (c.Binding("reader", reader), c.Binding("request", request)), self.projection)


class ApprovalSpecifications(unittest.TestCase):
    def setUp(self):
        with isolated_core() as core:
            self.c = core
        self.db = Database(fixture())
        self.adapter = SyntheticAdapter(self.c)
        self.intent = self.c.Intent("operation", "owner", "request", "owner", "provider", ("H2", "H1", "H1"))

    def run_async(self, awaitable):
        return asyncio.run(awaitable)

    def review(self, *, clock=lambda: NOW):
        return self.run_async(self.c.read_approval_source(
            self.db, adapter=self.adapter, intent=self.intent, clock=clock))

    def publish(self, reviewed, *, clock=lambda: NOW):
        return self.run_async(self.c.publish_owner_approval(
            self.db, adapter=self.adapter, reviewed=reviewed, clock=clock))

    def proof(self):
        return self.run_async(self.c.read_approval_proof(
            self.db, adapter=self.adapter, reader_id="owner", intent=self.intent, clock=lambda: NOW))

    def reused(self):
        grant = {"_id": "existing", "id": "existing", "horse_id": "H1", "grantee_user_id": "provider",
                 "grant_type": "ledger_view", "category": "provider", "status": "active",
                 "starts_at": (NOW - timedelta(days=1)).isoformat(), "ends_at": None,
                 "redactions": ["synthetic-private-field"], "scope": ["read"],
                 "history": [{"event": "original"}], "authority_revision": 1}
        self.db.data[self.c.GRANTS].append(grant)
        self.adapter.reuse["H1"] = "existing"
        return grant

    def test_selected_horses_commit_with_one_proof(self):
        before = copy.deepcopy(self.db.data)
        outcome = self.publish(self.review())
        self.assertEqual("committed", outcome["outcome"])
        self.assertEqual(["H1", "H2"], outcome["proof"]["horse_ids"])
        self.assertEqual(3, len(self.db.data[self.c.GRANTS]))
        self.assertEqual(before[self.c.GRANTS][0], self.db.data[self.c.GRANTS][0])
        self.assertEqual(before["horses"][0], self.db.data["horses"][0])
        self.assertEqual(before["horses"][3], self.db.data["horses"][3])
        self.assertEqual(2, len(self.db.data[self.c.REQUESTS][0][self.c.PROOF]["grants"]))

    def test_mixed_or_wrong_owner_writes_nothing(self):
        self.db.data["horses"][2]["synthetic_approver"] = "someone-else"
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.c.ContractError):
            self.review()
        self.assertEqual(before, self.db.data)
        self.assertEqual([], self.db.writes)
        self.adapter.invalid_basis = True
        with self.assertRaises(self.c.ContractError):
            self.review()
        self.adapter.invalid_basis = False
        self.db.data["horses"][2]["synthetic_approver"] = "owner"
        self.adapter.omit_binding = "horse:H2"
        with self.assertRaises(self.c.ContractError):
            self.review()

    def test_effective_grant_reuse_preserves_terms(self):
        grant = self.reused()
        original = copy.deepcopy(grant)
        reviewed = self.review()
        outcome = self.publish(reviewed)
        retained = next(g for g in self.db.data[self.c.GRANTS] if g["id"] == "existing")
        self.assertEqual(original, {k: v for k, v in retained.items() if k != self.c.FENCE})
        self.assertEqual("existing", outcome["proof"]["grants"][0]["grant_id"])
        for field, value in (("status", "revoked"), ("category", "other"), ("ends_at", NOW.isoformat())):
            self.setUp()
            self.reused()[field] = value
            with self.assertRaises(self.c.ContractError, msg=f"grant review: {field}={value!r}"):
                self.review()

    def test_every_write_failure_aborts_attempt(self):
        self.reused()
        self.publish(self.review())
        boundary_count = len(self.db.writes)
        self.assertGreater(boundary_count, 7)
        for boundary in range(1, boundary_count + 1):
            self.setUp()
            self.reused()
            reviewed = self.review()
            before = copy.deepcopy(self.db.data)
            self.db.fail_at = boundary
            with self.assertRaises(self.c.OutcomeUnknown, msg=f"publication: write boundary {boundary}"):
                self.publish(reviewed)
            self.assertEqual(before, self.db.data, msg=f"rollback state: write boundary {boundary}")
            # This is fake rollback evidence, not a real database claim.

    def test_same_operation_and_changed_intent(self):
        reviewed = self.review()
        first = self.publish(reviewed)
        committed = copy.deepcopy(self.db.data)
        self.assertEqual(first, self.publish(reviewed))
        self.assertEqual(committed, self.db.data)
        changed = replace(reviewed, intent=replace(self.intent, horse_ids=("H1",)))
        self.assertEqual("conflict", self.publish(changed)["outcome"])
        self.assertEqual(committed, self.db.data)
        self.db.data["users"][0]["synthetic_proof_read"] = False
        with self.assertRaises(self.c.OutcomeUnknown):
            self.proof()

    def test_unknown_commit_never_means_not_applied(self):
        reviewed = self.review()
        self.db.lose_commit_reply = True
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed)
        self.db.lose_commit_reply = False
        self.assertEqual("committed", self.proof()["outcome"])
        self.setUp()
        self.assertEqual({"outcome": "unknown", "proof": None}, self.proof())
        self.db.fail_reads = True
        with self.assertRaises(self.c.OutcomeUnknown):
            self.proof()
        self.setUp()
        self.db.data[self.c.REQUESTS][0][self.c.PROOF] = {"intent_digest": self.intent.fingerprint}
        with self.assertRaises(self.c.OutcomeUnknown):
            self.proof()
        self.setUp()
        reviewed = self.review()
        self.publish(reviewed)
        original = copy.deepcopy(self.db.data[self.c.REQUESTS][0][self.c.PROOF])
        for malformed in ("source-string", {"source": "dictionary"}, [], [None], [""], False):
            proof = copy.deepcopy(original)
            proof["authority_sources"] = malformed
            self.db.data[self.c.REQUESTS][0][self.c.PROOF] = proof
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.c.OutcomeUnknown, msg=f"proof read: malformed provenance {malformed!r}"):
                self.proof()
            with self.assertRaises(self.c.OutcomeUnknown, msg=f"publication reconciliation: malformed provenance {malformed!r}"):
                self.publish(reviewed)
            self.assertEqual(before, self.db.data, msg=f"persisted state: malformed provenance {malformed!r}")

    def test_retry_keeps_reviewed_source_and_effect_ids(self):
        reviewed = self.review()
        self.db.attempt_documents.clear()
        self.db.retry_callback = True
        self.publish(reviewed)
        attempts = self.db.attempt_documents
        self.assertEqual(2, len(attempts))
        self.assertEqual([g["id"] for g in attempts[0][self.c.GRANTS]],
                         [g["id"] for g in attempts[1][self.c.GRANTS]])
        self.setUp()
        reviewed = self.review()
        self.db.retry_callback = True
        self.db.before_retry = lambda db: db.data["horses"][2].update(authority_revision=2)
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed)
        self.assertEqual(1, len(self.db.data[self.c.GRANTS]))
        self.assertEqual("pending", self.db.data[self.c.REQUESTS][0]["status"])

    def test_every_selected_horse_and_reused_grant_is_fenced(self):
        self.reused()
        self.db.data["horses"][1]["ledger_viewer_user_ids"] = ["provider"]
        reviewed = self.review()
        self.publish(reviewed)
        for horse in self.db.data["horses"][1:3]:
            self.assertGreater(horse[self.c.FENCE], 0)
        existing = next(g for g in self.db.data[self.c.GRANTS] if g["id"] == "existing")
        self.assertGreater(existing[self.c.FENCE], 0)
        self.setUp()
        reviewed = self.review()
        self.db.data["horses"][1]["synthetic_approver"] = "successor"
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed)
        self.assertEqual(before, self.db.data)

    def test_request_and_grant_exact_deadlines(self):
        for delta in (-1, 0, 1):
            self.setUp()
            self.db.data[self.c.REQUESTS][0]["expires_at"] = NOW.isoformat()
            clock = lambda: NOW + timedelta(seconds=delta)
            if delta > 0:
                with self.assertRaises(self.c.ContractError):
                    self.review(clock=clock)
            else:
                self.assertEqual("committed", self.publish(self.review(clock=clock), clock=clock)["outcome"])
        self.setUp()
        self.db.data[self.c.REQUESTS][0]["expires_at"] = (NOW + timedelta(seconds=1)).isoformat()
        reviewed = self.review()
        times = iter((NOW, NOW + timedelta(seconds=2)))
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed, clock=lambda: next(times))
        self.assertEqual(1, len(self.db.data[self.c.GRANTS]))
        self.setUp()
        self.reused()["ends_at"] = NOW.isoformat()
        with self.assertRaises(self.c.ContractError):
            self.review()

    def test_unsupported_transaction_has_no_sequential_fallback(self):
        reviewed = self.review()
        before = copy.deepcopy(self.db.data)
        self.db.unsupported = True
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed)
        self.assertEqual(before, self.db.data)
        self.assertEqual([], self.db.writes)
        self.db.unsupported = False
        self.db.fail_reads = True
        with self.assertRaises(self.c.OutcomeUnknown):
            self.publish(reviewed)
        self.assertEqual(before, self.db.data)

    def test_historical_proof_never_restores_access(self):
        self.publish(self.review())
        self.db.data[self.c.GRANTS][1]["status"] = "revoked"
        self.db.data[self.c.GRANTS][2]["ends_at"] = NOW.isoformat()
        before = copy.deepcopy(self.db.data)
        self.assertEqual("committed", self.proof()["outcome"])
        self.assertEqual(before, self.db.data)
        self.adapter.projection = frozenset({"request_id", "grants"})
        self.assertEqual({"request_id", "grants"}, set(self.proof()["proof"]))

    def test_unmounted_and_no_external_effects(self):
        previous = {k: v for k, v in sys.modules.items() if k == "pymongo" or k.startswith("pymongo.")}
        with isolated_core():
            pass
        current = {k: v for k, v in sys.modules.items() if k == "pymongo" or k.startswith("pymongo.")}
        self.assertEqual(previous, current)
        tree = ast.parse(CORE_PATH.read_text())
        imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertFalse(any(name and (name == "core" or name.startswith("core.") or name == "server")
                             for name in imports))
        self.assertNotIn("_pcl01a_isolated_core", sys.modules)
        self.publish(self.review())
        self.assertTrue(all(label.split(":", 1)[1] in {"users", "horses", self.c.REQUESTS, self.c.GRANTS}
                            for label in self.db.writes))


class EvaluationGuardSpecifications(unittest.TestCase):
    # Reuse fixture helpers only; do not collect original methods twice.
    setUp = ApprovalSpecifications.setUp
    run_async = ApprovalSpecifications.run_async
    review = ApprovalSpecifications.review
    publish = ApprovalSpecifications.publish
    proof = ApprovalSpecifications.proof

    def instrument(self, *, write=False, fail_at=None, cancel=False, mutate=None):
        events, core, db, original = [], self.c, self.db, self.adapter
        class Guard:
            calls = 0
            async def prepare(inner, kind, view, actor, request_id, now):
                db.require_session(view._session)
                self.assertIs(db, view._db)
                inner.calls += 1
                events.append(("guard", kind, view, actor, request_id, now))
                if write:
                    result = await db["users"].update_one({"_id": actor},
                        {"$inc": {"synthetic_guard_revision": 1}}, session=view._session)
                    if result.matched_count != 1 or result.modified_count != 1:
                        raise core.ContractError("synthetic guard write not confirmed")
                if mutate:
                    mutate(inner.calls, view)
                if inner.calls == fail_at:
                    if cancel:
                        raise asyncio.CancelledError("synthetic guard canceled")
                    raise core.ContractError("synthetic guard failed acknowledgement or binding")
            async def before_approval(inner, view, intent, now):
                await inner.prepare("approval", view, intent.actor_id, intent.request_id, now)
            async def before_proof_access(inner, view, reader_id, request_id, now):
                await inner.prepare("proof", view, reader_id, request_id, now)
        class Adapter:
            contract_id = original.contract_id
            async def approval(inner, view, intent, now):
                events.append(("evaluate", "approval", view, intent.actor_id, intent.request_id, now))
                return await original.approval(view, intent, now)
            async def proof_access(inner, view, reader_id, request_id, now):
                events.append(("evaluate", "proof", view, reader_id, request_id, now))
                return await original.proof_access(view, reader_id, request_id, now)
        self.adapter = Adapter()
        return Guard(), events, original

    def guarded_review(self, guard, *, clock=lambda: NOW):
        return self.run_async(self.c.read_approval_source(self.db, adapter=self.adapter,
            intent=self.intent, clock=clock, guard=guard))

    def guarded_publish(self, reviewed, guard, *, clock=lambda: NOW):
        return self.run_async(self.c.publish_owner_approval(self.db, adapter=self.adapter,
            reviewed=reviewed, clock=clock, guard=guard))

    def guarded_proof(self, guard, *, reader="owner"):
        return self.run_async(self.c.read_approval_proof(self.db, adapter=self.adapter,
            reader_id=reader, intent=self.intent, clock=lambda: NOW, guard=guard))

    def test_explicit_none_matches_legacy_results_and_writes(self):
        legacy_review = self.review()
        legacy_result = self.publish(legacy_review)
        legacy_proof = self.proof()
        legacy_data, legacy_writes = copy.deepcopy(self.db.data), list(self.db.writes)
        self.setUp()
        reviewed = self.guarded_review(None)
        self.assertEqual(legacy_review.structured_basis_json, reviewed.structured_basis_json)
        self.assertEqual(legacy_result, self.guarded_publish(reviewed, None))
        self.assertEqual(legacy_proof, self.guarded_proof(None))
        self.assertEqual(legacy_data, self.db.data)
        self.assertEqual(legacy_writes, self.db.writes)

    def test_hook_order_exact_clock_and_fresh_final_and_projection_views(self):
        guard, events, _ = self.instrument(write=True)
        times = [NOW + timedelta(seconds=i) for i in range(4)]
        reviewed = self.guarded_review(guard, clock=lambda: times[0])
        clock = iter(times[1:])
        outcome = self.guarded_publish(reviewed, guard, clock=lambda: next(clock))
        self.assertEqual("committed", outcome["outcome"])
        self.assertEqual([("guard", "approval"), ("evaluate", "approval"),
                          ("guard", "approval"), ("evaluate", "approval"),
                          ("guard", "approval"), ("evaluate", "approval"),
                          ("guard", "proof"), ("evaluate", "proof")], [e[:2] for e in events])
        for index in range(0, len(events), 2):
            self.assertEqual(events[index][1:], events[index + 1][1:])
        views = [e[2] for e in events[::2]]
        self.assertEqual(4, len({id(view) for view in views}))
        self.assertIsNot(views[0]._session, views[1]._session)
        self.assertTrue(all(view._session is views[1]._session for view in views[1:]))
        self.assertEqual(times, [e[-1] for e in events[::2]])
        self.assertNotIn("synthetic_guard_revision", reviewed.structured_basis_json)
        self.assertEqual(reviewed.source_digest, outcome["proof"]["source_digest"])

    def test_source_guard_failure_rolls_back_and_never_evaluates(self):
        before = copy.deepcopy(self.db.data)
        guard, events, _ = self.instrument(write=True, fail_at=1)
        with self.assertRaises(self.c.ContractError):
            self.guarded_review(guard)
        self.assertEqual(before, self.db.data)
        self.assertEqual([("guard", "approval")], [e[:2] for e in events])
        self.assertIsNone(self.db.active_session)

    def test_every_publication_guard_failure_aborts_including_posteffect_projection(self):
        for boundary in (1, 2, 3):
            self.setUp()
            reviewed = self.review()
            before = copy.deepcopy(self.db.data)
            guard, events, _ = self.instrument(write=True, fail_at=boundary)
            with self.assertRaises(self.c.OutcomeUnknown, msg=f"guard boundary {boundary}"):
                self.guarded_publish(reviewed, guard)
            self.assertEqual(before, self.db.data, f"guard boundary {boundary}")
            self.assertEqual(boundary - 1, sum(e[0] == "evaluate" for e in events))
            self.assertEqual("guard", events[-1][0])
            self.assertIsNone(self.db.active_session)
            if boundary == 3:
                self.assertIn("insert:horse_access_grants", self.db.writes)

    def test_standalone_replay_and_conflict_use_separate_current_reader(self):
        reviewed = self.review()
        self.publish(reviewed)
        self.db.data["users"].append({"_id": "reader", "id": "reader", "authority_revision": 1,
                                     "synthetic_proof_read": True})
        grants = copy.deepcopy(self.db.data[self.c.GRANTS])
        guard, events, _ = self.instrument(write=True)
        self.assertEqual("committed", self.guarded_proof(guard, reader="reader")["outcome"])
        self.assertEqual("committed", self.guarded_publish(reviewed, guard)["outcome"])
        other = replace(reviewed, intent=replace(self.intent, operation_id="other-operation"))
        self.assertEqual("conflict", self.guarded_publish(other, guard)["outcome"])
        self.assertTrue(all(e[1] == "proof" for e in events))
        self.assertEqual(["reader", "owner", "owner"], [e[3] for e in events[::2]])
        self.assertEqual(grants, self.db.data[self.c.GRANTS])

    def test_proof_guard_failure_preserves_existing_winner_and_private_result(self):
        self.publish(self.review())
        before = copy.deepcopy(self.db.data)
        guard, events, _ = self.instrument(write=True, fail_at=1)
        with self.assertRaises(self.c.OutcomeUnknown):
            self.guarded_proof(guard)
        self.assertEqual(before, self.db.data)
        self.assertEqual([("guard", "proof")], [e[:2] for e in events])

    def test_retry_recreates_each_view_and_keeps_original_basis_and_effect_ids(self):
        guard, events, _ = self.instrument(write=True)
        reviewed = self.guarded_review(guard)
        events.clear()
        self.db.retry_callback = True
        self.db.attempt_documents.clear()
        result = self.guarded_publish(reviewed, guard)
        self.assertEqual("committed", result["outcome"])
        self.assertEqual(6, sum(e[0] == "guard" for e in events))
        views = [e[2] for e in events if e[0] == "guard"]
        self.assertEqual(6, len({id(view) for view in views}))
        self.assertTrue(all(view._session is views[0]._session for view in views))
        self.assertEqual(self.db.attempt_documents[0], self.db.attempt_documents[1])
        self.assertEqual(reviewed.source_digest, result["proof"]["source_digest"])
        self.assertEqual(3, len(self.db.data[self.c.GRANTS]))
        self.assertEqual(4, self.db.data["users"][0]["synthetic_guard_revision"])

    def test_successful_guard_never_supplies_missing_action_or_read_permission(self):
        guard, events, original = self.instrument(write=True)
        original.invalid_basis = True
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.c.ContractError):
            self.guarded_review(guard)
        self.assertEqual(before, self.db.data)
        original.invalid_basis = False
        self.db.data["users"][0]["synthetic_proof_read"] = False
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.c.OutcomeUnknown):
            self.guarded_proof(guard)
        self.assertEqual(before, self.db.data)
        self.assertEqual([("guard", "approval"), ("evaluate", "approval"),
                          ("guard", "proof"), ("evaluate", "proof")], [e[:2] for e in events])

    def test_malformed_configured_guard_cannot_fall_back_to_none(self):
        for guard in (False, True, object()):
            self.setUp()
            reviewed = self.review()
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(AttributeError, msg=type(guard).__name__):
                self.guarded_review(guard)
            with self.assertRaises(self.c.OutcomeUnknown, msg=type(guard).__name__):
                self.guarded_publish(reviewed, guard)
            with self.assertRaises(self.c.OutcomeUnknown, msg=type(guard).__name__):
                self.guarded_proof(guard)
            self.assertEqual(before, self.db.data)
            self.assertEqual([], self.db.writes)

    def test_guard_cancellation_propagates_and_rolls_back_each_kind(self):
        for mode, boundary in (("source", 1), ("publish", 2), ("publish", 3), ("proof", 1)):
            self.setUp()
            reviewed = self.review()
            before = copy.deepcopy(self.db.data)
            guard, _, _ = self.instrument(write=True, fail_at=boundary, cancel=True)
            with self.assertRaises(asyncio.CancelledError, msg=f"{mode}:{boundary}"):
                if mode == "source":
                    self.guarded_review(guard)
                elif mode == "publish":
                    self.guarded_publish(reviewed, guard)
                else:
                    self.guarded_proof(guard)
            self.assertEqual(before, self.db.data)
            self.assertIsNone(self.db.active_session)

    def test_guarded_unknown_commit_reconciles_original_without_effect_reexecution(self):
        guard, events, _ = self.instrument(write=True)
        reviewed = self.guarded_review(guard)
        self.db.lose_commit_reply = True
        with self.assertRaises(self.c.OutcomeUnknown):
            self.guarded_publish(reviewed, guard)
        grants = copy.deepcopy(self.db.data[self.c.GRANTS])
        self.assertEqual(3, len(grants))
        self.db.lose_commit_reply = False
        events.clear()
        self.assertEqual("committed", self.guarded_proof(guard)["outcome"])
        self.assertEqual("committed", self.guarded_publish(reviewed, guard)["outcome"])
        self.assertTrue(all(e[1] == "proof" for e in events))
        self.assertEqual(grants, self.db.data[self.c.GRANTS])

    def test_changed_authority_after_guard_cannot_replace_reviewed_source(self):
        reviewed = self.review()
        before = copy.deepcopy(self.db.data)
        def change_final(call, view):
            if call == 2:
                view._db.rows["users"][0]["authority_revision"] += 1
        guard, events, _ = self.instrument(write=True, mutate=change_final)
        with self.assertRaises(self.c.OutcomeUnknown):
            self.guarded_publish(reviewed, guard)
        self.assertEqual(before, self.db.data)
        self.assertEqual(2, sum(e[0] == "guard" for e in events))
        self.assertNotIn("insert:horse_access_grants", self.db.writes)


if __name__ == "__main__":
    # A single finite admitted run only. No external runner or retry loop.
    def deadline(signum, frame):
        raise SystemExit(124)
    signal.signal(signal.SIGALRM, deadline)
    signal.alarm(120)
    try:
        unittest.main(verbosity=2)
    finally:
        signal.alarm(0)
