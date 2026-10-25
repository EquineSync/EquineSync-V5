"""Focused synthetic PCL01-B consumers. No app, pytest, Mongo or network.

Run directly in isolation. Reuse the preserved A test's in-memory transaction
model without collecting/running its tests. Load only the two exact domain
modules, and AST-extract notify_inbox plus the two dormant recovery wrappers.
Fake authority is explicitly synthetic; it certifies no product policy or DB
concurrency. All temporary module/package state is restored.
"""
import ast
import asyncio
import copy
import hashlib
import importlib.util
import json
import signal
import sys
import unittest
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType, ModuleType, SimpleNamespace
from typing import Any, Iterable, Mapping, Optional, Tuple, cast

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 24, tzinfo=timezone.utc)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def functions_only(path, names, namespace):
    tree = ast.parse(path.read_text())
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert {n.name for n in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


@contextmanager
def isolated_modules():
    names = ("_pcl01b_a_fixture", "core", "core.provider_client_decisions", "core.provider_client_decision_commands")
    sentinel = object()
    old = {name: sys.modules.get(name, sentinel) for name in names}
    try:
        fixture = load(names[0], ROOT / "tests" / "test_provider_client_decisions.py")
        with fixture.isolated_core() as a:
            core = ModuleType("core")
            core.__path__ = []
            core.provider_client_decisions = a
            sys.modules.update({"core": core, "core.provider_client_decisions": a})
            b = load(names[-1], ROOT / "core" / "provider_client_decision_commands.py")
            core.provider_client_decision_commands = b
            helper = functions_only(ROOT / "core" / "provider_kyc.py", {"notify_inbox"},
                                    {"datetime": datetime, "iso": lambda t: t.astimezone(timezone.utc).isoformat(),
                                     "uuid": uuid})["notify_inbox"]
            recovery = functions_only(ROOT / "core" / "recovery_provider_editors.py",
                                      {"validate_decision_payload", "authorize_decision_snapshot"}, {})
            yield a, b, fixture, helper, recovery
    finally:
        for name, previous in old.items():
            if previous is sentinel:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def version(value):
    # Test stand-in for the admitted shared engine function, not a production key.
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def identity(actor, barn, adapter, action, original):
    return version([actor, barn, adapter, action, original])


class ProviderDecisionSpecifications(unittest.TestCase):
    def setUp(self):
        self.scope = isolated_modules()
        self.a, self.b, self.f, self.notify, self.recovery = self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)
        a, b, f = self.a, self.b, self.f

        class Collection(f.Collection):
            async def find_one(inner, query, *, session=None):
                if session is not None:
                    inner.database.require_session(session)
                if inner.database.fail_reads:
                    raise RuntimeError("synthetic unavailable")
                return next((copy.deepcopy(r) for r in inner.database.rows.get(inner.name, []) if f.matches(r, query)), None)

            async def insert_one(inner, document, *, session=None):
                if session is not None:
                    result = await super().insert_one(document, session=session)
                else:
                    assert inner.name == "notifications", "only legacy notice fixture writes without a transaction"
                    inner.database.write("insert:notifications")
                    inner.database.rows.setdefault(inner.name, []).append(copy.deepcopy(document))
                    result = SimpleNamespace(inserted_id=document["id"])
                result.acknowledged = inner.database.notice_ack
                return result

        class Session(f.Session):
            @property
            def in_transaction(inner):
                return inner.database.active_session is inner and inner.database.working is not None

        class Database(f.Database):
            notice_ack = True

            async def start_session(inner):
                if inner.unsupported:
                    raise RuntimeError("synthetic unsupported transaction")
                return Session(inner)

            def __getitem__(inner, name):
                return Collection(inner, name)

            @property
            def notifications(inner):
                return inner["notifications"]

        data = f.fixture()
        data[a.REQUESTS][0]["expires_at"] = (NOW + timedelta(days=1)).isoformat()
        data["users"][1].update(synthetic_proof_read=True, synthetic_terminal=True)
        data["users"][0]["synthetic_terminal"] = True
        data["synthetic_operations"] = []
        self.db = Database(data)

        class Adapter(f.SyntheticAdapter):
            fields = b.RECEIPT_FIELDS

            async def terminal(inner, view, operation, now):
                actor = await view.observe("users", operation.actor_id, ("synthetic_terminal", "authority_revision"))
                provider = await view.observe("users", operation.provider_id, ("synthetic_provider", "authority_revision"))
                row = await view.observe(a.REQUESTS, operation.request_id, (
                    "owner_user_id", "provider_user_id", "status", "expires_at", a.PROOF, b.TERMINAL_PROOF))
                if inner.invalid_basis:
                    return True
                if not actor.values.get("synthetic_terminal") or not provider.values.get("synthetic_provider"):
                    raise a.ContractError("synthetic terminal authority denied")
                bindings = tuple(x for x in (a.Binding("actor", actor), a.Binding("provider", provider),
                                              a.Binding("request", row)) if x.purpose != inner.omit_binding)
                return b.TerminalAuthority("provider_client." + operation.action, operation.actor_id,
                                           operation.request_id, operation.addressed_owner_id, operation.provider_id,
                                           ("synthetic terminal authority only",), bindings)

            async def read_access(inner, view, reader_id, request_id, purpose, now):
                reader = await view.observe("users", reader_id, ("synthetic_proof_read", "authority_revision"))
                row = await view.observe(a.REQUESTS, request_id, ("owner_user_id", "provider_user_id"))
                if not reader.values.get("synthetic_proof_read"):
                    raise a.ContractError("synthetic independent read denied")
                return b.ReadAccess(reader_id, request_id, purpose, ("synthetic read scope",),
                                    (a.Binding("reader", reader), a.Binding("request", row)), inner.fields)

            async def verify_original(inner, view, operation, expected_source_digest, now):
                row = await view.observe("synthetic_operations", operation.key, ("descriptor", "source", "fingerprint"))
                if row.values != {"descriptor": operation.descriptor_digest, "source": expected_source_digest,
                                  "fingerprint": operation.common_fingerprint}:
                    raise a.ContractError("synthetic original descriptor changed")
                return (a.Binding("original_operation", row),)

            async def recovery_access(inner, view, reader_id, context, payload, now):
                original_fields = inner.fields
                inner.fields = frozenset(payload)
                try:
                    access = await inner.read_access(view, reader_id, context["subject_id"], "whole_recovery_snapshot", now)
                finally:
                    inner.fields = original_fields
                bindings = list(access.bindings)
                for horse in payload["form"].get("horse_ids", []):
                    observed = await view.observe("horses", horse, ("synthetic_approver",))
                    if observed.values.get("synthetic_approver") != reader_id:
                        raise a.ContractError("synthetic reference revoked")
                    bindings.append(a.Binding("horse:" + horse, observed))
                return replace(access, bindings=tuple(bindings))

        self.adapter = Adapter(a)

    def run_async(self, value):
        return asyncio.run(value)

    def operation(self, action="approve", *, original="raw-op-001", barn="barn-A", data=None):
        actor = "provider" if action == "cancel" else "owner"
        context = {"adapter": self.b.ADAPTER, "subject_id": "request", "record_id": action,
                   "source_version": self.b.SOURCE_VERSION}
        data = ({"horse_ids": ["H2", "H1", "H1"]} if action == "approve" else {}) if data is None else data
        envelope = {"context": context, "data": data, "base_version": "reviewed-version"}
        return self.b.bind_original_operation(
            key=identity(actor, barn, self.b.ADAPTER, action, original), original_request_id=original,
            actor_id=actor, original_barn_id=barn, addressed_owner_id="owner", provider_id="provider",
            context=context, data=data, base_version="reviewed-version", common_fingerprint=version(envelope),
            common_identity=identity, common_version=version)

    def review(self, operation=None):
        op = operation or self.operation()
        result = self.run_async(self.b.review_decision(self.db, adapter=self.adapter, operation=op, clock=lambda: NOW))
        # Model source review -> exact raw command construction. No operation
        # identity changes; a fresh source digest is never substituted at publish.
        envelope = json.loads(op.envelope_json)
        envelope["base_version"] = self.b.reviewed_base_version(result, common_version=version)
        op = self.b.bind_original_operation(
            key=op.key, original_request_id=op.original_request_id, actor_id=op.actor_id,
            original_barn_id=op.original_barn_id, addressed_owner_id=op.addressed_owner_id,
            provider_id=op.provider_id, context=envelope["context"], data=envelope["data"],
            base_version=envelope["base_version"], common_fingerprint=version(envelope),
            common_identity=identity, common_version=version)
        result = replace(result, operation=op)
        self.db.data["synthetic_operations"].append({"_id": op.key, "id": op.key,
            "descriptor": op.descriptor_digest, "source": result.source_digest, "fingerprint": op.common_fingerprint})
        return result

    def publish(self, reviewed):
        return self.run_async(self.b.publish_decision(self.db, adapter=self.adapter, reviewed=reviewed,
                                                     common_version=version, clock=lambda: NOW))

    def read(self, reviewed, reader="owner"):
        return self.run_async(self.b.read_decision(self.db, adapter=self.adapter, reviewed=reviewed,
                                                  reader_id=reader, clock=lambda: NOW))

    def test_original_key_and_raw_fingerprint_are_distinct_from_normalized_intent(self):
        one, other_barn = self.operation(), self.operation(barn="barn-B")
        normalized = self.operation(data={"horse_ids": ["H1", "H2"]})
        self.assertNotEqual(one.key, other_barn.key)
        self.assertEqual(one.original_request_id, other_barn.original_request_id)
        self.assertEqual(one.horse_ids, normalized.horse_ids)
        self.assertNotEqual(one.common_fingerprint, normalized.common_fingerprint)
        self.assertNotEqual(one.descriptor_digest, normalized.descriptor_digest)
        self.assertEqual(one.key, one.approval_intent().operation_id)

    def test_strict_context_and_action_payloads(self):
        for action, data in (("approve", {}), ("approve", {"horse_ids": []}),
                             ("approve", {"horse_ids": [False]}), ("decline", {"horse_ids": []}),
                             ("cancel", {"extra": True})):
            with self.assertRaises(self.a.ContractError, msg=f"{action}: {data!r}"):
                self.operation(action, data=data)
        with self.assertRaises(self.a.ContractError):
            replace(self.operation("cancel"), actor_id="owner")

    def test_old_submitted_base_cannot_be_silently_refreshed(self):
        reviewed = self.review(self.operation("decline"))
        envelope = json.loads(reviewed.operation.envelope_json)
        envelope["base_version"] = "old-submitted-version"
        stale = replace(reviewed, operation=replace(reviewed.operation,
            envelope_json=self.a._json(envelope), common_fingerprint=version(envelope)))
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.ContractError):
            self.publish(stale)
        self.assertEqual(before, self.db.data)
        self.assertEqual([], self.db.writes)
        self.assertNotEqual(self.b.reviewed_base_version(reviewed, common_version=version),
            self.b.reviewed_base_version(replace(reviewed, structured_basis_json=reviewed.structured_basis_json + ' '), common_version=version))

    def test_approval_reuses_A_and_returns_only_business_fields(self):
        reviewed = self.review()
        result = self.publish(reviewed)
        self.assertEqual("committed", result["outcome"])
        self.assertEqual("approved", result["receipt"]["decision_status"])
        self.assertEqual("held", result["receipt"]["notice_state"])
        self.assertEqual("unknown", result["receipt"]["audit_state"])
        self.assertLessEqual(set(result["receipt"]), self.b.RECEIPT_FIELDS)
        self.assertNotIn("operation_id", result["receipt"])
        self.assertEqual(3, len(self.db.data[self.a.GRANTS]))
        before = copy.deepcopy(self.db.data)
        self.assertEqual(result, self.read(reviewed))
        self.assertEqual(before, self.db.data)

    def test_decline_and_cancel_create_no_grants_and_have_distinct_witnesses(self):
        for action, status in (("decline", "declined"), ("cancel", "cancelled")):
            self.db.data[self.a.REQUESTS][0] = {"_id": "request", "id": "request", "owner_user_id": "owner",
                "provider_user_id": "provider", "status": "pending", "expires_at": (NOW + timedelta(days=1)).isoformat()}
            reviewed = self.review(self.operation(action))
            grants = copy.deepcopy(self.db.data[self.a.GRANTS])
            result = self.publish(reviewed)
            self.assertEqual(status, result["receipt"]["decision_status"])
            self.assertEqual(grants, self.db.data[self.a.GRANTS])
            self.assertEqual("provider_client." + action, self.db.data[self.a.REQUESTS][0][self.b.TERMINAL_PROOF]["action"])
            if action == "cancel":
                self.assertEqual("not_requested", result["receipt"]["notice_state"])

    def test_owner_deadline_strict_but_provider_cancel_remains_available(self):
        self.db.data[self.a.REQUESTS][0]["expires_at"] = NOW.isoformat()
        self.review(self.operation("decline"))
        self.db.data[self.a.REQUESTS][0]["expires_at"] = (NOW - timedelta(microseconds=1)).isoformat()
        with self.assertRaises(self.a.ContractError):
            self.review(self.operation("decline", original="past-deadline"))
        self.assertEqual("committed", self.publish(self.review(self.operation("cancel")))["outcome"])

    def test_provider_cancel_preserves_awaiting_signup_variant(self):
        self.db.data[self.a.REQUESTS][0]["owner_user_id"] = None
        op = replace(self.operation("cancel"), addressed_owner_id=None)
        reviewed = self.review(op)
        result = self.publish(reviewed)
        self.assertEqual("cancelled", result["receipt"]["decision_status"])
        self.assertIsNone(self.db.data[self.a.REQUESTS][0][self.b.TERMINAL_PROOF]["addressed_owner_id"])
        with self.assertRaises(self.a.ContractError):
            replace(self.operation("decline"), addressed_owner_id=None)

    def test_terminal_winner_prevents_second_action_and_does_not_regrant(self):
        approval_review = self.review()
        cancel_review = self.review(self.operation("cancel"))
        self.publish(cancel_review)
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown):
            self.publish(approval_review)
        self.assertEqual(before, self.db.data)
        read = self.read(approval_review)
        self.assertEqual("conflict", read["outcome"])
        self.assertEqual("cancelled", read["receipt"]["decision_status"])

    def test_lost_commit_reply_reconciles_original_without_second_write(self):
        reviewed = self.review(self.operation("decline"))
        self.db.lose_commit_reply = True
        with self.assertRaises(self.a.OutcomeUnknown):
            self.publish(reviewed)
        self.db.lose_commit_reply = False
        writes = len(self.db.writes)
        self.assertEqual("committed", self.read(reviewed)["outcome"])
        self.assertEqual(writes, len(self.db.writes))

    def test_missing_proof_or_changed_private_descriptor_stays_unknown(self):
        reviewed = self.review(self.operation("decline"))
        self.assertEqual({"outcome": "unknown", "receipt": None}, self.read(reviewed))
        self.publish(reviewed)
        self.db.data["synthetic_operations"][0]["fingerprint"] = "different"
        with self.assertRaises(self.a.OutcomeUnknown):
            self.read(reviewed)

    def test_current_read_revocation_and_field_narrowing_apply_to_same_proof(self):
        reviewed = self.review()
        self.publish(reviewed)
        self.adapter.fields = frozenset({"request_id", "decision_status"})
        self.assertEqual({"request_id": "request", "decision_status": "approved"}, self.read(reviewed)["receipt"])
        self.db.data["users"][0]["synthetic_proof_read"] = False
        with self.assertRaises(self.a.OutcomeUnknown):
            self.read(reviewed)
        provider_read = self.read(reviewed, reader="provider")
        self.assertNotIn("original_request_id", provider_read["receipt"])

    def test_terminal_boolean_missing_binding_and_retry_source_change_fail_closed(self):
        op = self.operation("decline")
        self.adapter.invalid_basis = True
        with self.assertRaises(self.a.ContractError):
            self.review(op)
        self.adapter.invalid_basis = False
        self.adapter.omit_binding = "request"
        with self.assertRaises(self.a.ContractError):
            self.review(op)
        self.adapter.omit_binding = None
        reviewed = self.review(op)
        self.db.retry_callback = True
        self.db.before_retry = lambda db: db.data["users"][0].update(synthetic_terminal=False)
        with self.assertRaises(self.a.OutcomeUnknown):
            self.publish(reviewed)
        self.assertEqual("pending", self.db.data[self.a.REQUESTS][0]["status"])
        self.assertNotIn(self.b.TERMINAL_PROOF, self.db.data[self.a.REQUESTS][0])

    def test_each_terminal_write_failure_rolls_back_synthetic_transaction(self):
        reviewed = self.review(self.operation("decline"))
        pristine = copy.deepcopy(self.db.data)
        self.publish(reviewed)
        boundary_count = len(self.db.writes)
        self.assertGreater(boundary_count, 4)
        for boundary in range(1, boundary_count + 1):
            self.db.data = copy.deepcopy(pristine)
            self.db.writes = []
            self.db.fail_at = boundary
            with self.assertRaises(self.a.OutcomeUnknown, msg=f"terminal write boundary {boundary}"):
                self.publish(reviewed)
            self.assertEqual(pristine, self.db.data, msg=f"rollback at boundary {boundary}")

    def test_malformed_terminal_source_lists_fail_on_read(self):
        reviewed = self.review(self.operation("decline"))
        self.publish(reviewed)
        for value in (None, "source", {}, [], [False], [""], [" padded "]):
            self.db.data[self.a.REQUESTS][0][self.b.TERMINAL_PROOF]["authority_sources"] = value
            with self.assertRaises(self.a.OutcomeUnknown, msg=f"malformed sources {value!r}"):
                self.read(reviewed)

    def test_request_projection_cannot_expose_private_fields(self):
        self.db.data[self.a.REQUESTS][0].update(owner_email="synthetic@example.invalid", private_guardian="secret", pcl01_approval_proof={"secret": True})
        self.adapter.fields = frozenset({"id", "status", "owner_email"})
        async def body(session):
            return await self.b.project_request(self.a.ReadView(self.db, session), adapter=self.adapter,
                reader_id="provider", request_id="request", audience="provider", now=NOW)
        result = self.run_async(self.a._transaction(self.db, body))
        self.assertEqual({"id": "request", "status": "pending", "owner_email": "synthetic@example.invalid"}, result)
        self.adapter.fields |= {"private_guardian"}
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.a._transaction(self.db, body))
        self.adapter.fields = frozenset({"owner_email"})
        for malformed in ({"private_guardian": "secret"}, "x" * 4097):
            self.db.data[self.a.REQUESTS][0]["owner_email"] = malformed
            with self.assertRaises(self.a.ContractError):
                self.run_async(self.a._transaction(self.db, body))

    def payload(self):
        op = self.operation()
        return json.loads(op.envelope_json)["context"], {"form": {"client_request_id": "request", "action": "approve", "horse_ids": ["H1"]}, "baseVersion": "version"}

    def test_recovery_is_whole_snapshot_bound_to_request_action_and_current_references(self):
        context, payload = self.payload()
        self.assertEqual(payload, self.recovery["validate_decision_payload"](payload, context))
        async def body(session):
            return await self.recovery["authorize_decision_snapshot"](self.a.ReadView(self.db, session),
                adapter=self.adapter, reader_id="owner", context=context, payload=payload, now=NOW)
        self.run_async(self.a._transaction(self.db, body))
        self.db.data["horses"][1]["synthetic_approver"] = "successor"
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.a._transaction(self.db, body))
        payload["form"]["client_request_id"] = "another-request"
        with self.assertRaises(self.a.ContractError):
            self.recovery["validate_decision_payload"](payload, context)

    def test_recovery_marker_requires_original_operation_and_is_not_registered(self):
        context, payload = self.payload()
        payload["pendingCreate"] = {"request_id": "raw-op-001", "action": "approve", "state": "unknown",
                                    "original_scope": {"actor_id": "owner", "barn_id": "barn-A"}}
        async def body(session):
            return await self.b.authorize_recovery_snapshot(self.a.ReadView(self.db, session), adapter=self.adapter,
                reader_id="owner", context=context, payload=payload, now=NOW)
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.a._transaction(self.db, body))
        source = (ROOT / "core" / "recovery_provider_editors.py").read_text()
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "FORM_FIELDS" for t in node.targets):
                self.assertNotIn(self.b.ADAPTER, ast.literal_eval(node.value))

    def test_scope_declaration_keeps_legacy_markers_closed_and_decision_unregistered(self):
        # Exercise the actual legacy validator and Care's exact object-shape
        # helper. This is not a full central-registry or HTTP integration test
        # and supplies no positive recovery authority.
        path = ROOT / "core" / "recovery_provider_editors.py"
        tree = ast.parse(path.read_text())
        definitions = {target.id: node for node in tree.body if isinstance(node, ast.Assign)
                       for target in node.targets if isinstance(target, ast.Name)}
        namespace = {"HTTPException": ValueError}
        for name in ("FORM_FIELDS", "FIELDS", "ACTIONS", "ORIGINAL_SCOPE_ADAPTERS"):
            exec(compile(ast.Module(body=[definitions[name]], type_ignores=[]), str(path), "exec"), namespace)
        self.assertEqual({self.b.ADAPTER}, namespace["ORIGINAL_SCOPE_ADAPTERS"])
        self.assertIs(type(namespace["ORIGINAL_SCOPE_ADAPTERS"]), frozenset)
        self.assertNotIn(self.b.ADAPTER, namespace["FIELDS"])
        validator = functions_only(path, {"validate_payload"}, namespace)["validate_payload"]
        name = "core.input_recovery"
        absent = object()
        previous = sys.modules.get(name, absent)
        module = ModuleType(name)
        module._object = functions_only(ROOT / "core" / "input_recovery.py", {"fail", "_object"},
                                        {"HTTPException": ValueError})["_object"]
        sys.modules[name] = module
        try:
            for adapter, actions in namespace["ACTIONS"].items():
                self.assertNotIn(adapter, namespace["ORIGINAL_SCOPE_ADAPTERS"])
                marker = {"request_id": "legacy-op-001", "action": next(iter(actions)), "state": "unknown"}
                payload = {"form": {}, "baseVersion": "base", "pendingCreate": marker}
                self.assertIsNone(validator(adapter, payload))
                with self.assertRaises(ValueError, msg=adapter):
                    validator(adapter, {**payload, "pendingCreate": {
                        **marker, "original_scope": {"actor_id": "owner", "barn_id": "barn-A"}}})
        finally:
            if previous is absent:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous

    async def notice_attempt(self, reviewed, *, title="Decision recorded", stable=True):
        op = reviewed.operation
        projection = {"user_id": "provider", "event_id": "request", "event_type": "provider_client_request.declined",
            "category": "provider_client_request", "title": "Decision recorded", "summary": "The request was declined.",
            "task_id": None, "subject_horse_ids": [], "occurred_at": NOW.isoformat(), "created_at": NOW.isoformat()}
        async def body(session):
            view = self.a.ReadView(self.db, session)
            recipient = await view.observe("users", "provider", ("synthetic_proof_read",))
            request = await view.observe(self.a.REQUESTS, "request", (self.b.TERMINAL_PROOF,))
            original = await view.observe("synthetic_operations", op.key, ("descriptor", "source", "fingerprint"))
            bindings = (self.a.Binding("recipient", recipient), self.a.Binding("request", request),
                self.a.Binding("original_operation", original), self.a.Binding("notice_projection", original),
                self.a.Binding("fresh_admission", original))
            admission = self.b.InboxAdmission(op, view, self.a._json(projection), ("synthetic notice scope only",), bindings, NOW)
            return await self.notify(self.db, "provider", event_type=projection["event_type"], title=title,
                summary=projection["summary"], resource_id="request", now=NOW, category=projection["category"],
                stable_notice=stable, stable_admission=admission)
        return await self.a._transaction(self.db, body)

    def test_notice_stable_identity_preserves_read_state_and_requires_commit_confirmation(self):
        reviewed = self.review(self.operation("decline"))
        self.publish(reviewed)
        first = self.run_async(self.notice_attempt(reviewed))
        self.assertEqual("admission_unknown", first["state"])
        self.assertTrue(first["commit_required"])
        self.assertTrue(first["write_acknowledged"])
        row = self.db.data["notifications"][0]
        row["read_at"] = "already-read"
        saved = copy.deepcopy(row)
        second = self.run_async(self.notice_attempt(reviewed))
        self.assertEqual(first, second)
        self.assertEqual(saved, self.db.data["notifications"][0])
        self.assertEqual(1, len(self.db.data["notifications"]))
        self.assertFalse(set(row) & {"operation_id", "authority_sources", "guardian", "source_digest"})

    def test_notice_missing_binding_changed_projection_and_false_ack_never_succeed(self):
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.notify(self.db, "provider", event_type="x", title="x", summary="x",
                                      resource_id="request", now=NOW, stable_notice=True))
        self.assertEqual([], self.db.writes)
        reviewed = self.review(self.operation("decline"))
        self.publish(reviewed)
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.notice_attempt(reviewed, title="changed"))
        self.db.notice_ack = False
        self.assertEqual({"state": "admission_unknown"}, self.run_async(self.notice_attempt(reviewed)))

    def test_notice_rejects_missing_inactive_and_ended_transactions(self):
        op = self.operation("decline")
        for session in (None, SimpleNamespace(), SimpleNamespace(in_transaction=False),
                        self.run_async(self.db.start_session())):
            admission = self.b.InboxAdmission(op, self.a.ReadView(self.db, session), '{}',
                ("synthetic-only",), (), NOW)
            with self.assertRaises(self.a.ContractError, msg=f"inactive session {type(session).__name__}"):
                self.run_async(self.b.write_stable_inbox(self.db, admission=admission, projection={}))
        self.assertEqual([], self.db.writes)

    def test_legacy_notice_shape_and_none_return_remain_unchanged(self):
        result = self.run_async(self.notify(self.db, "provider", event_type="legacy", title="Title", summary="Summary",
                                           resource_id="resource", now=NOW))
        self.assertIsNone(result)
        row = self.db.data["notifications"][0]
        self.assertEqual("provider_kyc", row["category"])
        self.assertNotIn("_id", row)
        self.assertEqual("resource", row["event_id"])


def extract_contract(path, names, namespace):
    """Execute exact selected definitions; never the app/import closure.

    Real Pydantic model validation is used. Only HTTPException is represented
    by a local error marker. No authority/readiness function is replaced and
    Identity's actual fixed readiness mapping remains empty.
    """
    nodes, found = [], set()
    for node in ast.parse(path.read_text()).body:
        declared = ({node.name} if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    else {t.id for t in node.targets if isinstance(t, ast.Name)}
                    if isinstance(node, ast.Assign) else set())
        if declared & names:
            assert declared <= names, declared
            nodes.append(node)
            found |= declared
    assert found == names, names - found
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)


@contextmanager
def actual_contracts():
    from bson import ObjectId
    from bson.int64 import Int64
    from weakref import WeakKeyDictionary
    from pydantic import BaseModel, ConfigDict, Field
    names = ("core.editor_commands", "core.recovery_care_editors",
             "core.account_memberships", "core.horse_ownership_transfers")
    absent = object()
    core = sys.modules["core"]
    saved = {name: (sys.modules.get(name, absent), getattr(core, name.split(".")[-1], absent))
             for name in names}
    modules = {name: ModuleType(name) for name in names}
    class Held(Exception):
        def __init__(self, status_code, detail):
            self.status_code, self.detail = status_code, detail
    try:
        for name, module in modules.items():
            sys.modules[name] = module
            setattr(core, name.split(".")[-1], module)
        commands, identity_api, memberships, ownership = (modules[n] for n in names)
        commands.__dict__.update(json=json, hashlib=hashlib, HTTPException=Held,
                                  BaseModel=BaseModel, ConfigDict=ConfigDict, Field=Field,
                                  Int64=Int64, WeakKeyDictionary=WeakKeyDictionary)
        extract_contract(ROOT / "core" / "editor_commands.py", {
            "COLLECTION", "Context", "OriginalOperationScope", "version", "_held", "_bounded_json",
            "_operation_scope", "_plan_snapshot", "_stored_plan", "freeze_operation_plan",
            "read_operation_plan", "domain_receipt_locator", "_domain_operation_scope",
            "read_domain_operation", "_DOMAIN_OPERATION_ATTRIBUTE", "command_operation",
            "validate_projection", "_domain_response", "_DOMAIN_GUARD_BINDINGS", "_DOMAIN_GUARD_REVISION",
            "_DOMAIN_GUARD_BSON_TYPES", "_DOMAIN_GUARD_CONTRACTS", "_DomainGuardBinding", "_DomainOperationGuard",
            "_DOMAIN_GUARD_WITNESSES", "_domain_guard_attempt", "_domain_guard_expected",
            "_same_domain_guard_attempt", "guard_domain_operation", "require_domain_operation_guard"}, commands.__dict__)
        identity_api.__dict__.update(_care_dataclass=dataclass, _care_copy=copy.deepcopy,
                                     _CareMappingProxy=MappingProxyType, _CareWeakKeys=WeakKeyDictionary)
        extract_contract(ROOT / "core" / "recovery_care_editors.py", {
            "CareAuthorityUnavailable", "_care_fail", "PrincipalContext", "CanonicalPrincipal",
            "_PRINCIPAL_MEMBERSHIP_FIELDS", "_principal_facts", "_principal_same_facts",
            "_principal_same_context", "resolve_canonical_principal", "revalidate_canonical_principal",
            "principal_context_from_authenticated_user", "_principal_evaluation_view", "current_principal_context",
            "PrincipalEvaluation", "_PrincipalEvaluationRecord", "_PRINCIPAL_EVALUATIONS",
            "_PRINCIPAL_PREPARATIONS", "prepare_principal_evaluation", "require_principal_evaluation",
            "discard_principal_evaluation"},
            identity_api.__dict__)
        memberships.__dict__.update(_principal_copy=copy.deepcopy, _principal_dataclass=dataclass,
                                     _PrincipalMap=MappingProxyType)
        extract_contract(ROOT / "core" / "account_memberships.py", {
            "PRINCIPAL_STORAGE_VERSION", "_PRINCIPAL_GUARD", "_PRINCIPAL_USER_FIELDS",
            "PrincipalStorageUnavailable", "_PrincipalReadiness", "_PRINCIPAL_BINDINGS",
            "_PrincipalAttempt", "_principal_transaction", "_principal_attempt", "_principal_check",
            "_principal_user", "_guard_principal"}, memberships.__dict__)
        ownership.__dict__.update(dataclass=dataclass, Any=Any, Optional=Optional, Tuple=Tuple,
                                  ObjectId=ObjectId, deepcopy=copy.deepcopy)
        extract_contract(ROOT / "core" / "horse_ownership_transfers.py", {
            "OWNER_SCALAR_FIELDS", "OWNER_LIST_FIELDS", "OWNER_FIELDS", "OWNER_LINK_SCALARS",
            "OWNER_LINK_FIELDS", "MIXED_OWNER_FIELDS", "MAX_OWNER_EVIDENCE_ROWS", "MAX_OWNER_TOKEN_LENGTH",
            "OwnerWitness", "_owner_token", "_owner_physical_key", "_owner_freeze", "_owner_preimage", "_owner_rows_preimage",
            "_owner_field_tokens", "resolve_owner_witness"}, ownership.__dict__)
        yield commands, identity_api, memberships, ownership
    finally:
        for name, (module, attribute) in saved.items():
            short = name.split(".")[-1]
            if module is absent:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
            if attribute is absent:
                if hasattr(core, short):
                    delattr(core, short)
            else:
                setattr(core, short, attribute)


class ActualConsumerContractSpecifications(unittest.TestCase):
    # Reuse only the isolated set-up, not inherited tests or test execution.
    setUp = ProviderDecisionSpecifications.setUp
    run_async = ProviderDecisionSpecifications.run_async
    operation = ProviderDecisionSpecifications.operation

    def contracts(self):
        scope = actual_contracts()
        result = scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        return result

    def real_review(self, commands, action="approve"):
        actor = "provider" if action == "cancel" else "owner"
        data = {"horse_ids": ["H2", "H1", "H2"]} if action == "approve" else {}
        context = {"adapter": self.b.ADAPTER, "subject_id": "request", "record_id": action,
                   "source_version": self.b.SOURCE_VERSION}
        locator = self.b.shared_receipt_locator(actor_id=actor, barn_id="barn-A", action=action,
                                               original_request_id="real-op-001")
        scope = {"receipt_key": locator, "context": context, "base_version": "source-review-pending"}
        scope["fingerprint"] = commands.version({"context": context, "data": data, "base_version": scope["base_version"]})
        request = SimpleNamespace(state=SimpleNamespace(**{commands._DOMAIN_OPERATION_ATTRIBUTE: scope}))
        operation = self.b.bind_command_operation(request, raw_data=data, addressed_owner_id="owner", provider_id="provider")
        reviewed = self.run_async(self.b.review_decision(self.db, adapter=self.adapter, operation=operation, clock=lambda: NOW))
        scope["base_version"] = self.b.reviewed_base_version(reviewed, common_version=commands.version)
        scope["fingerprint"] = commands.version({"context": context, "data": data, "base_version": scope["base_version"]})
        operation = self.b.bind_command_operation(request, raw_data=data, addressed_owner_id="owner", provider_id="provider")
        return replace(reviewed, operation=operation), request, data

    def claims(self, commands, scope):
        fixture = self.f
        class Claims:
            def __init__(inner):
                inner.row = {**copy.deepcopy(scope["receipt_key"]),
                             **{k: copy.deepcopy(scope[k]) for k in ("fingerprint", "context", "base_version")},
                             "state": "pending"}
                inner.calls, inner.writes = [], 0
                inner.acknowledged = True
            def __getitem__(inner, name):
                assert name == commands.COLLECTION
                return inner
            async def find_one(inner, query, *, session):
                inner.calls.append(("read", session))
                return copy.deepcopy(inner.row) if inner.row and fixture.matches(inner.row, query) else None
            async def update_one(inner, query, changes, *, session):
                inner.calls.append(("write", session))
                matched = bool(inner.row and fixture.matches(inner.row, query))
                if matched:
                    inner.writes += 1
                    inner.row.update(copy.deepcopy(changes["$set"]))
                return SimpleNamespace(acknowledged=inner.acknowledged, matched_count=int(matched))
        return Claims()

    def test_actual_P0_locator_and_execute_scope_keep_original_identity(self):
        commands, *_ = self.contracts()
        reviewed, request, data = self.real_review(commands)
        operation = reviewed.operation
        scope = commands.command_operation(request)
        self.assertEqual(scope, self.b.shared_operation_scope(operation))
        self.assertEqual("barn-A", scope["receipt_key"]["barn_id"])
        self.assertEqual(("H1", "H2"), operation.horse_ids)
        self.assertEqual(["H2", "H1", "H2"], json.loads(operation.envelope_json)["data"]["horse_ids"])
        request.state.current_barn = "new-reader-barn"
        self.assertEqual(operation, self.b.bind_command_operation(request, raw_data=data,
                         addressed_owner_id="owner", provider_id="provider"))
        self.assertEqual([], self.db.writes)

    def test_actual_P0_missing_scope_or_normalized_raw_data_cannot_bind(self):
        commands, *_ = self.contracts()
        reviewed, request, data = self.real_review(commands)
        with self.assertRaises(Exception):
            self.b.bind_command_operation(SimpleNamespace(state=SimpleNamespace()), raw_data=data,
                                           addressed_owner_id="owner", provider_id="provider")
        with self.assertRaises(self.a.ContractError):
            self.b.bind_command_operation(request, raw_data={"horse_ids": ["H1", "H2"]},
                                           addressed_owner_id="owner", provider_id="provider")
        for operation_id in ("short", "has space", "has/slash", "x" * 129):
            with self.assertRaises(self.a.ContractError, msg=operation_id):
                self.b.shared_receipt_locator(actor_id="owner", barn_id="barn-A", action="approve",
                                               original_request_id=operation_id)

    def test_actual_shared_plan_roundtrip_preserves_all_three_actions(self):
        commands, *_ = self.contracts()
        for action in ("approve", "decline", "cancel"):
            reviewed, request, _ = self.real_review(commands, action)
            plan = self.b.decision_plan(reviewed)
            restored = self.b.decode_decision_plan({"plan": plan, "digest": commands.version(plan)},
                                                   scope=commands.command_operation(request))
            self.assertEqual(reviewed, restored, action)
            self.assertEqual(reviewed.operation.key, plan["receipt_id"], action)
        self.assertEqual([], self.db.writes)

    def test_actual_freeze_replay_is_one_plan_write_and_historical_read_only(self):
        commands, *_ = self.contracts()
        reviewed, request, _ = self.real_review(commands)
        scope = commands.command_operation(request)
        db = self.claims(commands, scope)
        for _ in range(2):
            self.assertEqual(reviewed, self.run_async(self.b.freeze_command_decision_plan(db, request=request, reviewed=reviewed)))
        self.assertEqual(1, db.writes)
        self.assertEqual(reviewed, self.run_async(self.b.read_historical_decision_plan(db, scope=scope)))
        self.assertTrue(all(session is None for _, session in db.calls))
        self.assertEqual([], self.db.writes)
        self.assertNotIn("id", db.row)  # Never synthesize A's logical ID on shared claims.

    def test_actual_plan_landed_false_ack_stays_unknown_without_automatic_retry(self):
        commands, *_ = self.contracts()
        reviewed, request, _ = self.real_review(commands)
        scope = commands.command_operation(request)
        db = self.claims(commands, scope)
        db.acknowledged = False
        with self.assertRaises(self.a.OutcomeUnknown):
            self.run_async(self.b.freeze_command_decision_plan(db, request=request, reviewed=reviewed))
        self.assertEqual(1, db.writes)
        self.assertEqual(reviewed, self.run_async(self.b.read_historical_decision_plan(db, scope=scope)))
        self.assertEqual(1, db.writes)
        self.assertEqual([], self.db.writes)

    def test_plan_corruption_or_different_original_scope_is_held(self):
        commands, *_ = self.contracts()
        reviewed, request, _ = self.real_review(commands)
        scope = commands.command_operation(request)
        plan = self.b.decision_plan(reviewed)
        for field, value in (("source_digest", "0" * 64), ("kind", "another-domain"),
                             ("proof_id", "changed"), ("schema_version", True), ("extra", "private")):
            changed = {**copy.deepcopy(plan), field: value}
            with self.assertRaises(self.a.ContractError, msg=field):
                self.b.decode_decision_plan({"plan": changed, "digest": commands.version(changed)}, scope=scope)
        changed_scope = copy.deepcopy(scope)
        changed_scope["receipt_key"]["barn_id"] = "reader-barn"
        with self.assertRaises(self.a.ContractError):
            self.b.decode_decision_plan({"plan": plan, "digest": commands.version(plan)}, scope=changed_scope)

    def test_actual_shared_missing_or_conflicting_plan_never_publishes_decision(self):
        commands, *_ = self.contracts()
        reviewed, request, _ = self.real_review(commands)
        scope = commands.command_operation(request)
        db = self.claims(commands, scope)
        with self.assertRaises(Exception):
            self.run_async(self.b.read_historical_decision_plan(db, scope=scope))
        alternate = self.b.decision_plan(reviewed)
        alternate["proof_id"] = "other-frozen-plan"
        db.row.update(operation_plan=alternate, operation_plan_digest=commands.version(alternate))
        with self.assertRaises(self.a.OutcomeUnknown):
            self.run_async(self.b.freeze_command_decision_plan(db, request=request, reviewed=reviewed))
        self.assertEqual(0, db.writes)
        self.assertEqual([], self.db.writes)

    def test_actual_Identity_empty_readiness_remains_closed_without_storage(self):
        _, identity_api, memberships, _ = self.contracts()
        original = identity_api.PrincipalContext("owner", None, "barn-A", "owner", "barn-A", "owner")
        class NoStorage:
            def __getattr__(self, name):
                raise AssertionError("No storage permitted: " + name)
        view = self.a.ReadView(NoStorage(), SimpleNamespace(in_transaction=True))
        with self.assertRaisesRegex(memberships.PrincipalStorageUnavailable, "principal_readiness_unbound"):
            self.run_async(self.b.resolve_bound_principal(view, original=original, actor_id="owner", barn_id="barn-A"))
        self.assertEqual({}, dict(memberships._PRINCIPAL_BINDINGS))

    def test_Identity_adapter_rejects_wrong_context_and_inactive_attempt(self):
        _, identity_api, _, _ = self.contracts()
        original = identity_api.PrincipalContext("owner", None, "barn-A", "owner", "barn-A", "owner")
        for session, actor, barn in ((SimpleNamespace(in_transaction=False), "owner", "barn-A"),
                                     (SimpleNamespace(in_transaction=True), "other", "barn-A"),
                                     (SimpleNamespace(in_transaction=True), "owner", "new-barn")):
            with self.assertRaises(self.a.ContractError, msg=str((actor, barn))):
                self.run_async(self.b.resolve_bound_principal(self.a.ReadView(self.db, session),
                               original=original, actor_id=actor, barn_id=barn))
        with self.assertRaisesRegex(identity_api.CareAuthorityUnavailable, "principal_context_unbound"):
            self.run_async(self.b.revalidate_bound_principal(
                self.a.ReadView(self.db, SimpleNamespace(in_transaction=True)), principal=True))
        self.assertEqual([], self.db.writes)

    def test_actual_HLC_selected_candidates_keep_stale_alias_and_record_holds(self):
        commands, _, _, ownership = self.contracts()
        reviewed, _, _ = self.real_review(commands)
        horses = [{"_id": "physical-a", "id": "H1", "barn_id": "barn-A", "owner_user_id": "owner"},
                  {"_id": "physical-b", "id": "H2", "barn_id": "barn-A", "owner_user_id": "owner",
                   "primary_owner_id": "successor"}]
        identities = [{"_id": "physical-owner", "id": "owner"}, {"_id": "physical-next", "id": "successor"}]
        result = self.b.selected_ownership_candidates(reviewed.operation, horses=horses,
                                                       owner_rows=[], identity_principals=identities)
        self.assertEqual(("H1", "H2"), tuple(key for key, _ in result))
        self.assertEqual("candidate", result[0][1].state)
        self.assertEqual("held", result[1][1].state)
        self.assertEqual("multiple_source_principals", result[1][1].reason)
        horse = {**horses[0], "owner_id": "owner-record"}
        record = {"_id": "physical-record", "id": "owner-record", "barn_id": "barn-A", "user_id": "owner"}
        held = self.b.selected_ownership_candidates(reviewed.operation, horses=[horse, horses[1]],
                                                     owner_rows=[record], identity_principals=identities)
        self.assertEqual("linked_owner_unbound", held[0][1].reason)
        self.assertIsInstance(result[0][1], ownership.OwnerWitness)
        self.assertEqual([], self.db.writes)

    def test_actual_HLC_typed_physical_keys_stay_detached_and_distinct_from_strings(self):
        commands, _, _, ownership = self.contracts()
        reviewed, _, _ = self.real_review(commands)
        key = ownership.ObjectId("0123456789abcdef01234567")
        horses = [{"id": horse_id, "barn_id": "barn-A", "owner_user_id": "owner"}
                  for horse_id in ("H1", "H2")]
        identities = [{"_id": key, "id": "owner"}]
        before = copy.deepcopy((horses, identities))
        typed = self.b.selected_ownership_candidates(reviewed.operation, horses=horses,
                                                      owner_rows=[], identity_principals=identities)
        strings = self.b.selected_ownership_candidates(reviewed.operation, horses=horses,
                    owner_rows=[], identity_principals=[{"_id": str(key), "id": "owner"}])
        for (_, witness), (_, string_witness) in zip(typed, strings):
            self.assertEqual("candidate", witness.state)
            self.assertEqual("candidate", string_witness.state)
            self.assertEqual("owner", witness.principal_id)
            frozen_key = dict((field, value) for field, _, value in witness.identity_rows[0])["_id"]
            self.assertEqual("ObjectId", frozen_key[0])
            self.assertIs(type(frozen_key[1]), ownership.ObjectId)
            self.assertEqual(key, frozen_key[1])
            self.assertIsNot(key, frozen_key[1])
            self.assertNotEqual(witness.identity_rows, string_witness.identity_rows)
        self.assertEqual(before, (horses, identities))
        identities[0]["_id"] = "replaced-after-read"
        self.assertEqual(key, dict((field, value) for field, _, value in typed[0][1].identity_rows[0])["_id"][1])
        # Record-backed ownership still holds, with its native key preserved too.
        record = {"_id": key, "id": "owner-record", "barn_id": "barn-A", "user_id": "owner"}
        recorded = self.b.selected_ownership_candidates(reviewed.operation,
            horses=[{**horse, "owner_id": "owner-record"} for horse in horses], owner_rows=[record],
            identity_principals=[{"_id": "physical-owner", "id": "owner"}])
        self.assertEqual("linked_owner_unbound", recorded[0][1].reason)
        record_key = next(field[2] for field in recorded[0][1].owner_rows[0] if field[0] == "_id")
        self.assertIs(type(record_key[1]), ownership.ObjectId)
        self.assertEqual(key, record_key[1])
        self.assertIsNot(key, record_key[1])
        self.assertEqual([], self.db.writes)

    def test_selected_candidate_set_rejects_missing_duplicate_or_unselected_rows(self):
        commands, *_ = self.contracts()
        reviewed, _, _ = self.real_review(commands)
        horse = {"id": "H1", "barn_id": "barn-A", "owner_user_id": "owner"}
        for rows in ([horse], [horse, horse], [horse, {**horse, "id": "not-selected"}]):
            with self.assertRaises(self.a.ContractError, msg=str(rows)):
                self.b.selected_ownership_candidates(reviewed.operation, horses=rows, owner_rows=[], identity_principals=[])

    def test_recovery_original_selectors_are_retained_and_never_inferred(self):
        context, payload = ProviderDecisionSpecifications.payload(self)
        marker = {"request_id": "raw-op-001", "action": "approve", "state": "unknown",
                  "original_scope": {"actor_id": "original-actor", "barn_id": "old-barn"}}
        payload["pendingCreate"] = marker
        clean = self.b.validate_recovery_payload(payload, context)
        self.assertEqual(marker, clean["pendingCreate"])
        self.assertIsNot(marker, clean["pendingCreate"])
        for selectors in (None, {"barn_id": "new-barn"}, {"actor_id": "owner", "barn_id": "x" * 257}):
            payload["pendingCreate"] = {**marker, "original_scope": selectors}
            with self.assertRaises(self.a.ContractError, msg=str(selectors)):
                self.b.validate_recovery_payload(payload, context)

    def receipt_fixture(self, commands, reviewed):
        """Synthetic protected-plan binding; not the missing real _id bridge."""
        scope = self.b.shared_operation_scope(reviewed.operation)
        claims = self.claims(commands, scope)
        self.db.data[commands.COLLECTION] = [claims.row]
        op = reviewed.operation
        self.db.data["synthetic_operations"].append({"_id": op.key, "id": op.key,
            "descriptor": op.descriptor_digest, "source": reviewed.source_digest, "fingerprint": op.common_fingerprint})
        async def reviewed_from_original(view, *, scope, now):
            self.assertIs(view._db, self.db)
            self.assertIs(view._session, self.db.active_session)
            self.assertTrue(view._session.in_transaction)
            self.assertEqual(self.b.shared_operation_scope(op), scope)
            return reviewed
        self.adapter.reviewed_from_original = reviewed_from_original
        return scope, self.b.make_receipt_handler(adapter=self.adapter, clock=lambda: NOW)

    def test_actual_P0_receipt_missing_proof_stays_unknown_without_execution(self):
        commands, *_ = self.contracts()
        reviewed, _, _ = self.real_review(commands, "decline")
        scope, handler = self.receipt_fixture(commands, reviewed)
        result = self.run_async(handler(self.db, {"id": "owner", "barn_id": "changed-barn"}, scope["receipt_key"],
                                       expected_fingerprint=scope["fingerprint"]))
        public = commands._domain_response(result, scope["receipt_key"], scope["fingerprint"], scope)
        self.assertEqual({"state": "unknown"}, public)
        self.assertEqual([], self.db.writes)
        self.assertNotIn("operation", public)

    def test_actual_P0_receipt_different_current_reader_and_revocation(self):
        commands, *_ = self.contracts()
        reviewed, _, _ = self.real_review(commands, "decline")
        scope, handler = self.receipt_fixture(commands, reviewed)
        self.run_async(self.b.publish_decision(self.db, adapter=self.adapter, reviewed=reviewed,
                                              common_version=commands.version, clock=lambda: NOW))
        self.db.data["users"][1]["synthetic_proof_read"] = True  # Explicit synthetic provider-reader scope.
        result = self.run_async(handler(self.db, {"id": "provider", "barn_id": "other-barn"}, scope["receipt_key"]))
        public = commands._domain_response(result, scope["receipt_key"], None)
        self.assertEqual("completed", public["state"])
        self.assertEqual("declined", public["result"]["decision_status"])
        self.assertNotIn("original_request_id", public["result"])
        self.assertEqual("unknown", public["result"]["audit_state"])
        self.assertEqual("held", public["result"]["notice_state"])
        self.db.data["users"][1]["synthetic_proof_read"] = False
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown):
            self.run_async(handler(self.db, {"id": "provider"}, scope["receipt_key"]))
        self.assertEqual(before, self.db.data)

    def test_actual_P0_receipt_conflicting_terminal_winner_is_not_completion(self):
        commands, *_ = self.contracts()
        grants_before = copy.deepcopy(self.db.data[self.a.GRANTS])
        declined, _, _ = self.real_review(commands, "decline")
        cancelled, _, _ = self.real_review(commands, "cancel")
        _, _ = self.receipt_fixture(commands, declined)
        self.run_async(self.b.publish_decision(self.db, adapter=self.adapter, reviewed=declined,
                                              common_version=commands.version, clock=lambda: NOW))
        scope, handler = self.receipt_fixture(commands, cancelled)
        self.db.data["users"][1]["synthetic_proof_read"] = True
        result = self.run_async(handler(self.db, {"id": "provider"}, scope["receipt_key"]))
        public = commands._domain_response(result, scope["receipt_key"], None)
        self.assertEqual("conflict", public["state"])
        self.assertEqual("declined", public["result"]["decision_status"])
        self.assertNotIn("original_request_id", public["result"])
        self.assertEqual(grants_before, self.db.data[self.a.GRANTS])

    def test_actual_P0_lost_commit_receipt_reconciles_same_key_without_effect_retry(self):
        commands, *_ = self.contracts()
        grants_before = copy.deepcopy(self.db.data[self.a.GRANTS])
        reviewed, _, _ = self.real_review(commands, "decline")
        scope, handler = self.receipt_fixture(commands, reviewed)
        self.db.lose_commit_reply = True
        with self.assertRaises(self.a.OutcomeUnknown):
            self.run_async(self.b.publish_decision(self.db, adapter=self.adapter, reviewed=reviewed,
                                                  common_version=commands.version, clock=lambda: NOW))
        self.db.lose_commit_reply = False
        winner = copy.deepcopy(self.db.data[self.a.REQUESTS][0][self.b.TERMINAL_PROOF])
        result = self.run_async(handler(self.db, {"id": "owner"}, scope["receipt_key"],
                                       expected_fingerprint=scope["fingerprint"]))
        public = commands._domain_response(result, scope["receipt_key"], scope["fingerprint"])
        self.assertEqual("completed", public["state"])
        self.assertEqual(reviewed.operation.original_request_id, public["result"]["original_request_id"])
        self.assertEqual(winner, self.db.data[self.a.REQUESTS][0][self.b.TERMINAL_PROOF])
        self.assertEqual([], self.db.data.get("notifications", []))
        self.assertEqual(grants_before, self.db.data[self.a.GRANTS])


class OriginalObservationSpecifications(unittest.TestCase):
    setUp = ProviderDecisionSpecifications.setUp
    run_async = ProviderDecisionSpecifications.run_async
    contracts = ActualConsumerContractSpecifications.contracts
    real_review = ActualConsumerContractSpecifications.real_review
    claims = ActualConsumerContractSpecifications.claims

    def observation_fixture(self):
        commands, *_ = self.contracts()
        reviewed, _, _ = self.real_review(commands, "decline")
        scope = self.b.shared_operation_scope(reviewed.operation)
        db = self.claims(commands, scope)
        plan = self.b.decision_plan(reviewed)
        db.row.update(operation_plan=plan, operation_plan_digest=commands.version(plan))
        db.client = db
        session = SimpleNamespace(client=db, in_transaction=True,
                                  _server_session=SimpleNamespace(transaction_id=7))
        view = self.a.ReadView(db, session)
        return commands, reviewed, scope, db, session, view

    def observe(self, view, scope):
        return self.run_async(self.b.observe_original_operation(
            view, scope=scope, expected_fingerprint=scope["fingerprint"]))

    def test_real_Care_reads_share_session_and_preserve_native_claim_key(self):
        _, reviewed, scope, db, session, view = self.observation_fixture()
        token = self.observe(view, scope)
        self.assertIs(type(token), self.b.OriginalOperationObservation)
        self.assertEqual([("read", session), ("read", session)], db.calls)
        data = self.b.require_original_operation_observed(view, token, reviewed)
        self.assertEqual(scope["receipt_key"]["_id"], data["physical_id"])
        self.assertIs(type(data["physical_id"]), str)
        self.assertEqual(scope, data["scope"])
        self.assertEqual("pending", data["claim_state"])
        self.assertEqual(0, db.writes)
        self.assertNotIn("id", db.row)
        self.assertEqual({}, view._records)

    def test_observation_returns_detached_data_and_never_an_A_binding(self):
        _, reviewed, scope, db, _, view = self.observation_fixture()
        token = self.observe(view, scope)
        first = self.b.require_original_operation_observed(view, token, reviewed)
        first["scope"]["receipt_key"]["barn_id"] = "changed"
        first["snapshot"]["plan"]["authority_contract"] = "changed"
        again = self.b.require_original_operation_observed(view, token, reviewed)
        self.assertEqual(scope, again["scope"])
        self.assertEqual(reviewed.contract_id, again["snapshot"]["plan"]["authority_contract"])
        with self.assertRaises(self.a.ContractError):
            self.a._bindings(view, (self.a.Binding("original_operation", token),), {})
        self.assertEqual({}, view._records)
        self.assertEqual(0, db.writes)

    def test_constructor_forged_copied_and_serialized_handles_are_rejected(self):
        import pickle
        _, reviewed, scope, _, _, view = self.observation_fixture()
        with self.assertRaises(self.a.ContractError):
            self.b.OriginalOperationObservation()
        forged = object.__new__(self.b.OriginalOperationObservation)
        with self.assertRaises(self.a.ContractError):
            self.b.require_original_operation_observed(view, forged, reviewed)
        token = self.observe(view, scope)
        for copy_operation in (copy.copy, copy.deepcopy, pickle.dumps):
            with self.assertRaises(self.a.ContractError, msg=copy_operation.__name__):
                copy_operation(token)
        self.assertEqual(scope, self.b.require_original_operation_observed(view, token, reviewed)["scope"])

    def test_different_view_invalidates_token_even_with_same_database_session(self):
        _, reviewed, scope, db, session, view = self.observation_fixture()
        token = self.observe(view, scope)
        with self.assertRaises(self.a.ContractError):
            self.b.require_original_operation_observed(self.a.ReadView(db, session), token, reviewed)
        with self.assertRaises(self.a.ContractError):
            self.b.require_original_operation_observed(view, token, reviewed)
        self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_retried_or_ended_attempt_cannot_revive_an_invalidated_observation(self):
        for cause in ("retry", "ended"):
            _, reviewed, scope, _, session, view = self.observation_fixture()
            token = self.observe(view, scope)
            if cause == "retry":
                session._server_session.transaction_id = 8
            else:
                session.in_transaction = False
            with self.assertRaises(self.a.ContractError, msg=cause):
                self.b.require_original_operation_observed(view, token, reviewed)
            session._server_session.transaction_id = 7
            session.in_transaction = True
            with self.assertRaises(self.a.ContractError, msg=cause + " revived"):
                self.b.require_original_operation_observed(view, token, reviewed)
        self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_changed_database_client_session_native_or_server_identity_holds(self):
        for component in ("database", "client", "session", "native", "server"):
            _, reviewed, scope, db, session, view = self.observation_fixture()
            token = self.observe(view, scope)
            if component == "database":
                view._db = SimpleNamespace(client=db)
            elif component == "client":
                db.client = object()
            elif component == "session":
                view._session = SimpleNamespace(client=db, in_transaction=True,
                                                _server_session=session._server_session)
            elif component == "native":
                session.delegate = SimpleNamespace(_server_session=session._server_session)
            else:
                session._server_session = SimpleNamespace(transaction_id=7)
            with self.assertRaises(self.a.ContractError, msg=component):
                self.b.require_original_operation_observed(view, token, reviewed)
        self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_attempt_change_during_either_actual_Care_read_mints_nothing(self):
        for changed_read in (1, 2):
            _, _, scope, db, session, view = self.observation_fixture()
            original_find = db.find_one
            async def changed(query, *, session):
                row = await original_find(query, session=session)
                if len(db.calls) == changed_read:
                    session._server_session.transaction_id += 1
                return row
            db.find_one = changed
            with self.assertRaises(self.a.ContractError, msg=str(changed_read)):
                self.observe(view, scope)
            self.assertEqual(changed_read, len(db.calls))
            self.assertEqual(0, db.writes)
            self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_missing_changed_or_rejected_frozen_winner_never_mints_observation(self):
        for cause in ("missing", "digest", "source", "rejected"):
            commands, _, scope, db, _, view = self.observation_fixture()
            if cause == "missing":
                db.row.pop("operation_plan")
            elif cause == "digest":
                db.row["operation_plan_digest"] = "0" * 64
            elif cause == "source":
                db.row["operation_plan"]["source_digest"] = "0" * 64
                db.row["operation_plan_digest"] = commands.version(db.row["operation_plan"])
            else:
                db.row["state"] = "rejected"
            with self.assertRaises(Exception, msg=cause):
                self.observe(view, scope)
            self.assertEqual(0, len(self.b._ORIGINAL_READS))
            self.assertEqual(0, db.writes)

    def test_changed_reviewed_descriptor_source_or_contract_discards_observation(self):
        for cause in ("contract", "source", "descriptor"):
            _, reviewed, scope, _, _, view = self.observation_fixture()
            token = self.observe(view, scope)
            if cause == "contract":
                changed = replace(reviewed, contract_id="different-contract")
            elif cause == "source":
                changed = replace(reviewed, structured_basis_json='{"changed":true}')
            else:
                changed = replace(reviewed, operation=replace(reviewed.operation, provider_id="another-provider"))
            with self.assertRaises(self.a.ContractError, msg=cause):
                self.b.require_original_operation_observed(view, token, changed)
            with self.assertRaises(self.a.ContractError, msg=cause + " original retry"):
                self.b.require_original_operation_observed(view, token, reviewed)

    def test_read_error_or_cancellation_has_no_token_or_automatic_retry(self):
        for cancelled in (False, True):
            _, _, scope, db, _, view = self.observation_fixture()
            original_find = db.find_one
            async def failed(query, *, session):
                row = await original_find(query, session=session)
                if len(db.calls) == 2:
                    if cancelled:
                        raise asyncio.CancelledError()
                    raise RuntimeError("synthetic plan read unavailable")
                return row
            db.find_one = failed
            with self.assertRaises(asyncio.CancelledError if cancelled else Exception):
                self.observe(view, scope)
            self.assertEqual(2, len(db.calls))
            self.assertEqual(0, db.writes)
            self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_explicit_discard_and_weak_token_lifetime_clear_private_records(self):
        import gc
        import weakref
        _, reviewed, scope, _, _, view = self.observation_fixture()
        token = self.observe(view, scope)
        self.b.discard_original_operation_observation(token)
        with self.assertRaises(self.a.ContractError):
            self.b.require_original_operation_observed(view, token, reviewed)
        token = self.observe(view, scope)
        reference = weakref.ref(token)
        self.assertEqual(1, len(self.b._ORIGINAL_READS))
        del token
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_missing_foreign_or_malformed_driver_attempt_fails_before_reads(self):
        for cause in ("inactive", "foreign_client", "missing_server", "boolean", "negative"):
            _, _, scope, db, session, view = self.observation_fixture()
            if cause == "inactive":
                session.in_transaction = False
            elif cause == "foreign_client":
                session.client = object()
            elif cause == "missing_server":
                del session._server_session
            else:
                session._server_session.transaction_id = True if cause == "boolean" else -1
            with self.assertRaises(self.a.ContractError, msg=cause):
                self.observe(view, scope)
            self.assertEqual([], db.calls)
            self.assertEqual(0, len(self.b._ORIGINAL_READS))

    def test_wrong_fingerprint_or_original_scope_never_uses_current_barn(self):
        _, _, scope, db, _, view = self.observation_fixture()
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.b.observe_original_operation(view, scope=scope, expected_fingerprint="0" * 64))
        self.assertEqual([], db.calls)
        changed = copy.deepcopy(scope)
        changed["receipt_key"]["barn_id"] = "current-reader-barn"
        with self.assertRaises(Exception):
            self.observe(view, changed)
        self.assertEqual(0, len(self.b._ORIGINAL_READS))
        self.assertEqual(0, db.writes)


class GuardedConsumerSpecifications(unittest.TestCase):
    setUp = ProviderDecisionSpecifications.setUp
    run_async = ProviderDecisionSpecifications.run_async
    operation = ProviderDecisionSpecifications.operation
    contracts = ActualConsumerContractSpecifications.contracts
    real_review = ActualConsumerContractSpecifications.real_review

    def prepared(self, action="decline", *, care_ready=True, identity_ready=True, source_only=False):
        """Real selected helpers; explicitly synthetic driver/registries/rows.

        No fixture binding is installed into product modules or persistent data.
        The pre-freeze source review here is synthetic, not a qualified route.
        """
        commands, identity_api, memberships, ownership = self.contracts()
        Int64, ObjectId = commands.Int64, ownership.ObjectId
        f, a, b, outer = self.f, self.a, self.b, self
        def kind(value):
            return {str: "string", dict: "object", list: "array", Int64: "long",
                    int: "int", bool: "bool", type(None): "null"}.get(type(value), "other")
        def equal(left, right):
            if type(left) is not type(right):
                return False
            if type(left) is dict:
                return left.keys() == right.keys() and all(equal(left[k], right[k]) for k in left)
            if type(left) is list:
                return len(left) == len(right) and all(equal(x, y) for x, y in zip(left, right))
            return left == right
        def matches(row, query):
            for key, expected in query.items():
                if key == "$and":
                    if not all(matches(row, part) for part in expected): return False
                elif key == "$expr":
                    for expr in expected["$and"]:
                        field, expected_type = expr["$eq"]
                        if kind(row.get(field["$type"][1:])) != expected_type: return False
                elif type(expected) is dict and any(k.startswith("$") for k in expected):
                    if "$exists" in expected and (key in row) is not expected["$exists"]: return False
                    if "$eq" in expected and (key not in row or not equal(row[key], expected["$eq"])): return False
                    if "$type" in expected and kind(row.get(key)) != expected["$type"]: return False
                elif key not in row or not equal(row[key], expected): return False
            return True
        class Cursor(f.Cursor):
            def limit(inner, n):
                inner.rows = inner.rows[:n]
                return inner
        class Collection:
            def __init__(inner, database, name): inner.db, inner.name = database, name
            def find(inner, query, projection, *, session):
                inner.db.require_session(session)
                rows = [copy.deepcopy(row) for row in inner.db.rows.get(inner.name, []) if matches(row, query)]
                if projection and any(projection.values()):
                    rows = [{k: v for k, v in row.items() if projection.get(k)} for row in rows]
                elif projection:
                    rows = [{k: v for k, v in row.items() if projection.get(k, 1)} for row in rows]
                return Cursor(rows)
            async def find_one(inner, query, *, session):
                if session is None and inner.name == commands.COLLECTION and getattr(inner.db, "allow_plan_preflight", False):
                    rows = inner.db.data  # Only the opt-in frozen-plan preflight, never domain/read authority.
                else:
                    inner.db.require_session(session)
                    rows = inner.db.rows
                return next((copy.deepcopy(row) for row in rows.get(inner.name, []) if matches(row, query)), None)
            async def update_one(inner, query, update, *, session, upsert=False):
                inner.db.require_session(session)
                assert not upsert
                rows = [row for row in inner.db.rows.get(inner.name, []) if matches(row, query)]
                if not rows: return SimpleNamespace(acknowledged=True, matched_count=0, modified_count=0)
                assert len(rows) == 1
                row = rows[0]; before = copy.deepcopy(row)
                inner.db.write("update:" + inner.name)
                for op, fields in update.items():
                    for key, value in fields.items():
                        if op == "$set": row[key] = copy.deepcopy(value)
                        elif op == "$inc":
                            total = row.get(key, 0) + value
                            row[key] = Int64(total) if type(value) is Int64 else total
                        elif op == "$addToSet":
                            if value not in row.setdefault(key, []): row[key].append(value)
                        else: raise AssertionError(op)
                if inner.db.after_update: inner.db.after_update(inner.name, query, session)
                if getattr(inner.db, "native_unacknowledged", False):
                    # Use the actual driver's unreadable-count semantics, not
                    # an impossible unacknowledged result with readable 1/1.
                    return outer.native_result.UpdateResult(
                        {"n": 1, "nModified": int(before != row)}, acknowledged=False)
                counts = getattr(inner.db, "identity_result_counts", None) if inner.name == "users" else None
                matched, modified = counts if counts is not None else (1, int(before != row))
                return SimpleNamespace(acknowledged=inner.db.ack, matched_count=matched, modified_count=modified)
            async def insert_one(inner, document, *, session):
                inner.db.require_session(session)
                inner.db.write("insert:" + inner.name)
                inner.db.rows.setdefault(inner.name, []).append({"_id": document["id"], **copy.deepcopy(document)})
                return SimpleNamespace(acknowledged=True, inserted_id=document["id"])
        class Session(f.Session):
            def __init__(inner, database):
                super().__init__(database)
                inner.client = database.client
                inner._server_session = SimpleNamespace(transaction_id=0)
                inner.has_ended = False
            @property
            def in_transaction(inner): return inner.database.active_session is inner and inner.database.working is not None
            async def __aexit__(inner, *args):
                inner.has_ended = True
                return await super().__aexit__(*args)
            async def with_transaction(inner, callback, **options):
                assert options["read_concern"].value == "snapshot"
                assert options["write_concern"].value == "majority"
                db = inner.database
                for attempt in range(2 if db.retry_callback else 1):
                    inner._server_session.transaction_id += 1
                    db.working, db.active_session = copy.deepcopy(db.data), inner
                    try:
                        result = await callback(inner)
                        db.attempt_documents.append(copy.deepcopy(db.working))
                        if db.retry_callback and attempt == 0:
                            if getattr(db, "other_winner_after_abort", False):
                                # Synthetic concurrent winner between attempts; this is
                                # not a claim that the aborted first attempt committed.
                                db.data = copy.deepcopy(db.working)
                            continue
                        db.data = db.working
                        if db.lose_commit_reply: raise RuntimeError("synthetic lost commit reply")
                        return result
                    finally:
                        db.working, db.active_session = None, None
        class Database(f.Database):
            ack = True
            after_update = None
            def __getitem__(inner, name): return Collection(inner, name)
            @property
            def users(inner): return inner["users"]
            @property
            def account_memberships(inner): return inner["account_memberships"]
            async def start_session(inner): return Session(inner)
        data = copy.deepcopy(self.db.data)
        for index, row in enumerate(data["users"]):
            row.update(_id=ObjectId(f"{index + 1:024x}"), barn_id="barn-A",
                       role="owner" if row["id"] == "owner" else "service_provider",
                       _care_authority_guard_rev=Int64(0))
        data["users"].append({"_id": ObjectId("000000000000000000000003"), "id": "reader",
            "barn_id": "barn-B", "role": "owner", "synthetic_proof_read": True,
            "authority_revision": 1, "_care_authority_guard_rev": Int64(0)})
        data["account_memberships"] = []
        self.db = Database(data)
        if source_only:
            # A true pre-freeze fixture: construct only raw identity/input, never
            # a ReviewedDecision, original claim, frozen plan or domain proof.
            original = self.operation(action)
            envelope = json.loads(original.envelope_json)
            scope = {"receipt_key": b.shared_receipt_locator(actor_id=original.actor_id,
                barn_id=original.original_barn_id, action=action,
                original_request_id=original.original_request_id),
                "context": envelope["context"], "base_version": "source-review-pending"}
            scope["fingerprint"] = commands.version({"context": scope["context"],
                "data": envelope["data"], "base_version": scope["base_version"]})
            self.source_operation = b._bind_shared_scope(scope, data=envelope["data"],
                addressed_owner_id="owner", provider_id="provider")
            reviewed = None
        else:
            reviewed, request, _ = self.real_review(commands, action)
            scope = b.shared_operation_scope(reviewed.operation)
            plan = b.decision_plan(reviewed)
            self.db.data[commands.COLLECTION] = [{**copy.deepcopy(scope["receipt_key"]),
                **{k: copy.deepcopy(scope[k]) for k in ("fingerprint", "context", "base_version")},
                "state": "pending", "operation_plan": plan, "operation_plan_digest": commands.version(plan),
                commands._DOMAIN_GUARD_REVISION: Int64(0)}]
        def attempt(db, session, view):
            if view._db is not db or view._session is not session or session.in_transaction is not True:
                raise ValueError("synthetic attempt changed")
            return str(session._server_session.transaction_id).encode()
        if care_ready:
            commands._DOMAIN_GUARD_BINDINGS = (commands._DomainGuardBinding(db=self.db,
                session_type=Session, attempt_id=attempt, contracts={k: "1" * 64 for k in commands._DOMAIN_GUARD_CONTRACTS}),)
        if identity_ready:
            memberships._PRINCIPAL_BINDINGS = MappingProxyType({memberships.PRINCIPAL_STORAGE_VERSION:
                memberships._PrincipalReadiness(self.db, memberships.PRINCIPAL_STORAGE_VERSION,
                    "synthetic identity", "synthetic index", "synthetic driver",
                    "synthetic membership index", "synthetic participants")})
        legacy, events = self.adapter, []
        class Policy:
            contract_id = legacy.contract_id
            tamper_attempt = False
            fake_original = False
            async def call(inner, method, view, actor, *args, principal):
                outer.assertIs(type(principal), identity_api.CanonicalPrincipal)
                outer.assertEqual(actor, principal.context.actor_id)
                outer.assertIs(type(principal.physical_user_id), ObjectId)
                before = list(outer.db.writes)
                events.append((method, view, actor, principal))
                value = await getattr(legacy, method)(view, *args)
                outer.assertEqual(before, outer.db.writes, "policy callbacks must remain read-only")
                if inner.tamper_attempt: view._session._server_session.transaction_id += 1
                if inner.fake_original:
                    value = replace(value, bindings=(*value.bindings, a.Binding("original_operation", value.bindings[0].row)))
                return value
            async def approval(inner, view, intent, now, *, principal):
                return await inner.call("approval", view, intent.actor_id, intent, now, principal=principal)
            async def terminal(inner, view, op, now, *, principal):
                return await inner.call("terminal", view, op.actor_id, op, now, principal=principal)
            async def read_access(inner, view, reader, request_id, purpose, now, *, principal):
                return await inner.call("read_access", view, reader, reader, request_id, purpose, now, principal=principal)
        self.commands, self.identity_api, self.memberships = commands, identity_api, memberships
        self.policy, self.policy_events = Policy(), events
        self.legacy_policy = legacy
        self.reviewed, self.scope_value = reviewed, scope
        return reviewed

    def context(self, actor):
        role, barn = ("service_provider", "barn-A") if actor == "provider" else ("owner", "barn-B" if actor == "reader" else "barn-A")
        return self.identity_api.PrincipalContext(actor, None, barn, role, barn, role)

    def publish_guarded(self):
        return self.run_async(self.b.publish_guarded_decision(self.db, adapter=self.policy,
            reviewed=self.reviewed, principal_context=self.context(self.reviewed.operation.actor_id),
            common_version=self.commands.version, clock=lambda: NOW))

    def read_guarded(self, reader="reader"):
        return self.run_async(self.b.read_guarded_decision(self.db, adapter=self.policy,
            reviewed=self.reviewed, reader_id=reader, principal_context=self.context(reader), clock=lambda: NOW))

    def test_actual_guards_all_three_actions_preserve_private_claim_and_policy_boundaries(self):
        for action in ("approve", "decline", "cancel"):
            self.setUp(); self.prepared(action)
            result = self.publish_guarded()
            self.assertEqual("committed", result["outcome"])
            self.assertLessEqual(set(result["receipt"]), self.b.RECEIPT_FIELDS)
            claim = self.db.data[self.commands.COLLECTION][0]
            self.assertNotIn("id", claim)
            self.assertEqual(3, claim[self.commands._DOMAIN_GUARD_REVISION])
            self.assertEqual(self.scope_value["receipt_key"]["_id"], claim["_id"])
            self.assertEqual(3 if action == "approve" else 1, len(self.db.data[self.a.GRANTS]))
            self.assertTrue(self.policy_events)
            self.assertTrue(all(self.commands.COLLECTION not in {record[0].collection for record in view._records.values()}
                                for _, view, _, _ in self.policy_events))

    def test_empty_care_readiness_holds_without_policy_or_fallback(self):
        self.prepared(care_ready=False); before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
        self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)
        self.assertEqual([], self.db.writes)

    def test_empty_identity_readiness_aborts_already_attempted_claim_guard(self):
        self.prepared(identity_ready=False); before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
        self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)
        self.assertEqual(["update:" + self.commands.COLLECTION], self.db.writes)

    def test_missing_or_wrong_revision_and_ack_hold_without_domain_writes(self):
        for variant in ("missing", None, False, 0, "0", "negative", "exhausted", "ack"):
            self.setUp(); self.prepared()
            row = self.db.data[self.commands.COLLECTION][0]; field = self.commands._DOMAIN_GUARD_REVISION
            if variant == "missing": row.pop(field)
            elif variant == "ack": self.db.ack = False
            else: row[field] = self.commands.Int64(-1 if variant == "negative" else 2**63 - 1) if variant in ("negative", "exhausted") else variant
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.a.OutcomeUnknown, msg=repr(variant)): self.publish_guarded()
            self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)

    def test_identity_resolve_and_revalidate_attempt_changes_abort_before_policy(self):
        for boundary in (1, 2):
            self.setUp(); self.prepared(); before = copy.deepcopy(self.db.data); calls = [0]
            def change(name, query, session):
                if name == "users":
                    calls[0] += 1
                    if calls[0] == boundary: session._server_session.transaction_id += 1
            self.db.after_update = change
            with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
            self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)

    def test_native_guard_and_observation_cannot_cross_view_or_retry(self):
        self.prepared()
        async def check(session):
            view = self.a.ReadView(self.db, session)
            guard = self.b._DecisionEvaluationGuard(self.reviewed, self.context("owner"))
            await guard.before_terminal(view, self.reviewed.operation, NOW)
            self.assertEqual("owner", guard.require(view, "owner").context.actor_id)
            with self.assertRaises(self.a.ContractError): guard.require(self.a.ReadView(self.db, session), "owner")
            session._server_session.transaction_id += 1
            with self.assertRaises(Exception): guard.require(view, "owner")
            session._server_session.transaction_id -= 1
            with self.assertRaises(self.a.ContractError): guard.require(view, "owner")
        self.run_async(self.a._transaction(self.db, check))

    def test_actual_guard_witness_cannot_be_replaced_with_detached_or_forged_value(self):
        self.prepared()
        async def check(session):
            view = self.a.ReadView(self.db, session)
            guard = self.b._DecisionEvaluationGuard(self.reviewed, self.context("owner"))
            await guard.before_terminal(view, self.reviewed.operation, NOW)
            saved = guard._records[view]
            guard._records[view] = replace(saved, physical_guard={"guarded": True})
            with self.assertRaises(Exception): guard.require(view, "owner")
            with self.assertRaises(self.a.ContractError): copy.copy(guard)
        self.run_async(self.a._transaction(self.db, check))

    def test_policy_await_cannot_change_attempt_or_fabricate_original_A_binding(self):
        for mode in ("tamper_attempt", "fake_original"):
            self.setUp(); self.prepared(); setattr(self.policy, mode, True)
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
            self.assertEqual(before, self.db.data)
            self.assertNotIn("insert:" + self.a.GRANTS, self.db.writes)
            if mode == "fake_original":
                async def reject_exactly(session):
                    view = self.a.ReadView(self.db, session)
                    guard = self.b._DecisionEvaluationGuard(self.reviewed, self.context("owner"))
                    await guard.before_terminal(view, self.reviewed.operation, NOW)
                    consumer = self.b._GuardedPolicy(self.policy, guard)
                    with self.assertRaisesRegex(self.a.ContractError,
                            "native claim witness cannot be represented by an A binding"):
                        await consumer.terminal(view, self.reviewed.operation, NOW)
                    raise self.a.ContractError("synthetic rollback after exact rejection")
                with self.assertRaisesRegex(self.a.ContractError, "synthetic rollback after exact rejection"):
                    self.run_async(self.a._transaction(self.db, reject_exactly))
                self.assertEqual(before, self.db.data)

    def test_missing_or_changed_frozen_plan_and_physical_identity_hold(self):
        for field in ("operation_plan", "operation_plan_digest", "_id", "fingerprint"):
            self.setUp(); self.prepared(); row = self.db.data[self.commands.COLLECTION][0]
            if field == "operation_plan": row[field]["proof_id"] = "wrong-winner"
            else: row[field] = "changed"
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.a.OutcomeUnknown, msg=field): self.publish_guarded()
            self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)

    def test_native_guards_do_not_authorize_denied_action_or_current_read(self):
        self.prepared(); self.db.data["users"][0]["synthetic_terminal"] = False
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
        self.assertEqual(before, self.db.data)
        self.db.data["users"][0]["synthetic_terminal"] = True
        self.publish_guarded()
        self.db.data["users"][2]["synthetic_proof_read"] = False
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown): self.read_guarded()
        self.assertEqual(before, self.db.data)

    def test_retry_gets_new_real_helper_witnesses_and_same_domain_winner(self):
        self.prepared("approve"); self.db.retry_callback = True; self.db.attempt_documents.clear()
        self.assertEqual("committed", self.publish_guarded()["outcome"])
        self.assertEqual(self.db.attempt_documents[0], self.db.attempt_documents[1])
        principal_attempts = {p._attempt.transaction_id for _, _, _, p in self.policy_events}
        self.assertEqual({1, 2}, principal_attempts)
        self.assertEqual(3, len(self.db.data[self.a.GRANTS]))

    def test_unknown_commit_reconciliation_keeps_current_reader_and_original_actor_separate(self):
        self.prepared("approve"); self.db.lose_commit_reply = True
        with self.assertRaises(self.a.OutcomeUnknown): self.publish_guarded()
        grants = copy.deepcopy(self.db.data[self.a.GRANTS]); self.db.lose_commit_reply = False
        self.policy_events.clear(); result = self.read_guarded()
        self.assertEqual("committed", result["outcome"])
        self.assertNotIn("original_request_id", result["receipt"])
        self.assertTrue(all(actor == "reader" and p.context.barn_id == "barn-B" for _, _, actor, p in self.policy_events))
        self.assertEqual(grants, self.db.data[self.a.GRANTS])
        self.policy_events.clear(); self.assertEqual("committed", self.publish_guarded()["outcome"])
        self.assertTrue(all(name == "read_access" for name, *_ in self.policy_events))
        self.assertEqual(grants, self.db.data[self.a.GRANTS])

    def test_actual_guarded_receipt_reads_exact_plan_and_returns_only_current_projection(self):
        self.prepared(); self.publish_guarded()
        async def current(view, user, now): return self.context(user["id"])
        handler = self.b.make_guarded_receipt_handler(adapter=self.policy, current_principal_context=current, clock=lambda: NOW)
        result = self.run_async(handler(self.db, {"id": "reader"}, self.scope_value["receipt_key"],
            expected_fingerprint=self.scope_value["fingerprint"]))
        self.assertEqual(self.scope_value, result["operation"])
        self.assertEqual("completed", result["response"]["state"])
        self.assertLessEqual(set(result["response"]["result"]), self.b.RECEIPT_FIELDS)
        self.assertNotIn("original_request_id", result["response"]["result"])

    def test_required_contexts_never_substitute_original_actor_or_default_guard(self):
        self.prepared()
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.b.publish_guarded_decision(self.db, adapter=self.policy, reviewed=self.reviewed,
                principal_context=None, common_version=self.commands.version, clock=lambda: NOW))
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.b.read_guarded_decision(self.db, adapter=self.policy, reviewed=self.reviewed,
                reader_id="reader", principal_context=self.context("owner"), clock=lambda: NOW))
        with self.assertRaises(self.a.ContractError):
            self.b.make_guarded_receipt_handler(adapter=self.policy, current_principal_context=None, clock=lambda: NOW)
        self.assertEqual([], self.db.writes)

    def test_cancellation_during_native_guard_preparation_propagates_without_effects(self):
        self.prepared(); before = copy.deepcopy(self.db.data)
        def cancel(name, query, session):
            if name == "users": raise asyncio.CancelledError("synthetic canceled resolver write")
        self.db.after_update = cancel
        with self.assertRaises(asyncio.CancelledError): self.publish_guarded()
        self.assertEqual(before, self.db.data)
        self.assertEqual([], self.policy_events)
        self.assertIsNone(self.db.active_session)

    def test_unavailable_current_membership_selection_holds_after_claim_guard(self):
        self.prepared()
        context = self.identity_api.PrincipalContext("reader", "missing-barn", "barn-B", "owner", "missing-barn", "owner", "missing")
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.OutcomeUnknown):
            self.run_async(self.b.read_guarded_decision(self.db, adapter=self.policy, reviewed=self.reviewed,
                reader_id="reader", principal_context=context, clock=lambda: NOW))
        self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)


def native_update_result_types():
    """Select real value/error classes without importing the driver package.

    A's isolation intentionally replaces pymongo with a closed fake package.
    Distribution metadata locates installed source, not a live client; no
    top-level driver initialization or dependency imports are executed.
    """
    from importlib.metadata import distribution
    package = distribution("pymongo")
    namespace = {"Optional": Optional, "Iterable": Iterable, "Mapping": Mapping,
                 "Any": Any, "cast": cast}
    extract_contract(Path(package.locate_file("pymongo/errors.py")),
                     {"PyMongoError", "InvalidOperation"}, namespace)
    extract_contract(Path(package.locate_file("pymongo/results.py")),
                     {"_WriteResult", "UpdateResult"}, namespace)
    return SimpleNamespace(UpdateResult=namespace["UpdateResult"],
                           InvalidOperation=namespace["InvalidOperation"])


class SourceReviewSpecifications(unittest.TestCase):
    setUp = ProviderDecisionSpecifications.setUp
    run_async = ProviderDecisionSpecifications.run_async
    operation = ProviderDecisionSpecifications.operation
    contracts = ActualConsumerContractSpecifications.contracts
    real_review = ActualConsumerContractSpecifications.real_review
    prepared = GuardedConsumerSpecifications.prepared
    context = GuardedConsumerSpecifications.context

    def setup_source(self, action="approve", *, identity_ready=True):
        self.native_result = native_update_result_types()
        self.prepared(action, care_ready=False, identity_ready=identity_ready, source_only=True)
        self.assertNotIn(self.commands.COLLECTION, self.db.data)
        self.assertEqual({}, dict(self.identity_api._PRINCIPAL_EVALUATIONS))
        self.assertEqual({}, self.identity_api._PRINCIPAL_PREPARATIONS)

    def source_review(self, context=None):
        return self.run_async(self.b.review_guarded_decision(self.db, adapter=self.policy,
            operation=self.source_operation,
            principal_context=context or self.context(self.source_operation.actor_id), clock=lambda: NOW))

    def assert_clean_handles(self):
        self.assertEqual({}, dict(self.identity_api._PRINCIPAL_EVALUATIONS))
        self.assertEqual({}, self.identity_api._PRINCIPAL_PREPARATIONS)
        self.assertIsNone(self.db.active_session)

    def successful_source(self, action):
        self.setup_source(action)
        original_rows = copy.deepcopy(self.db.data)
        result = self.source_review()
        self.assertIs(type(result), self.b.ReviewedDecision)
        self.assertEqual(self.source_operation, result.operation)
        self.assertEqual(self.policy.contract_id, result.contract_id)
        self.assertEqual(["update:users"], self.db.writes)
        self.assertEqual(original_rows[self.a.REQUESTS], self.db.data[self.a.REQUESTS])
        self.assertEqual(original_rows[self.a.GRANTS], self.db.data[self.a.GRANTS])
        self.assertNotIn(self.commands.COLLECTION, self.db.data)
        self.assertEqual((), self.commands._DOMAIN_GUARD_BINDINGS)
        self.assertEqual(1, len(self.policy_events))
        self.assertEqual(action if action == "approve" else "terminal",
                         "approve" if self.policy_events[0][0] == "approval" else self.policy_events[0][0])
        self.assertNotIn("_care_authority_guard_rev", result.structured_basis_json)
        self.assertNotIn("PrincipalEvaluation", result.structured_basis_json)
        # Full structured basis and source token remain equal to an independently
        # observed legacy basis; a guard revision is not reviewed business data.
        legacy = self.run_async(self.b.review_decision(self.db, adapter=self.legacy_policy,
            operation=self.source_operation, clock=lambda: NOW))
        self.assertEqual(legacy, result)
        self.assertEqual(self.b.reviewed_base_version(legacy, common_version=self.commands.version),
                         self.b.reviewed_base_version(result, common_version=self.commands.version))
        self.assert_clean_handles()

    def test_source_approve_prepares_real_identity_without_claim_or_plan(self):
        self.successful_source("approve")

    def test_source_decline_prepares_real_identity_without_claim_or_plan(self):
        self.successful_source("decline")

    def test_source_cancel_prepares_actual_provider_before_read_only_policy(self):
        self.successful_source("cancel")

    def test_source_missing_or_mismatched_context_has_no_legacy_fallback(self):
        self.setup_source()
        for context in (None, True, self.context("provider"),
                        replace(self.context("owner"), barn_id="other-barn")):
            with self.assertRaises(self.a.ContractError):
                self.run_async(self.b.review_guarded_decision(self.db, adapter=self.policy,
                    operation=self.source_operation, principal_context=context, clock=lambda: NOW))
        self.assertEqual([], self.db.writes)
        self.assertEqual([], self.policy_events)
        self.assert_clean_handles()

    def test_source_empty_identity_readiness_remains_closed(self):
        self.setup_source(identity_ready=False)
        with self.assertRaisesRegex(self.memberships.PrincipalStorageUnavailable, "principal_readiness_unbound"):
            self.source_review()
        self.assertEqual([], self.db.writes)
        self.assertEqual([], self.policy_events)
        self.assert_clean_handles()

    def test_source_guard_is_not_action_or_selected_horse_permission(self):
        for action in ("approve", "decline", "cancel"):
            self.setUp(); self.setup_source(action)
            if action == "approve":
                next(row for row in self.db.data["horses"] if row["id"] == "H1")["synthetic_approver"] = "other"
            else:
                actor = self.source_operation.actor_id
                next(row for row in self.db.data["users"] if row["id"] == actor)["synthetic_terminal"] = False
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.a.ContractError): self.source_review()
            self.assertEqual(before, self.db.data)
            self.assert_clean_handles()

    def test_source_stale_attempt_after_policy_await_aborts_and_discards(self):
        self.setup_source(); self.policy.tamper_attempt = True
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.memberships.PrincipalStorageUnavailable): self.source_review()
        self.assertEqual(before, self.db.data)
        self.assert_clean_handles()

    def test_source_actual_handle_invalidation_during_policy_is_detected(self):
        self.setup_source(); original = self.policy.approval
        async def invalidated(view, intent, now, *, principal):
            value = await original(view, intent, now, principal=principal)
            handle, = self.identity_api._PRINCIPAL_EVALUATIONS
            self.identity_api.discard_principal_evaluation(handle)
            return value
        self.policy.approval = invalidated
        before = copy.deepcopy(self.db.data)
        with self.assertRaisesRegex(self.identity_api.CareAuthorityUnavailable, "principal_evaluation_unavailable"):
            self.source_review()
        self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_false_guard_ack_aborts_before_policy(self):
        self.setup_source(); self.db.native_unacknowledged = True
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.native_result.InvalidOperation): self.source_review()
        self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)
        self.assert_clean_handles()

    def test_source_acknowledged_count_conflicts_abort_before_policy(self):
        for counts in ((0, 1), (1, 0)):
            self.setUp(); self.setup_source(); self.db.identity_result_counts = counts
            before = copy.deepcopy(self.db.data)
            with self.assertRaisesRegex(self.memberships.PrincipalStorageUnavailable, "principal_guard_conflict"):
                self.source_review()
            self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)
            self.assert_clean_handles()

    def test_source_cancelled_preparation_rolls_back_and_propagates(self):
        self.setup_source(); before = copy.deepcopy(self.db.data)
        def cancel(name, query, session): raise asyncio.CancelledError("source preparation canceled")
        self.db.after_update = cancel
        with self.assertRaises(asyncio.CancelledError): self.source_review()
        self.assertEqual(before, self.db.data); self.assertEqual([], self.policy_events)
        self.assert_clean_handles()

    def test_source_cancelled_policy_rolls_back_and_discards_exact_handle(self):
        self.setup_source(); before = copy.deepcopy(self.db.data)
        async def cancel(*args, **kwargs): raise asyncio.CancelledError("source policy canceled")
        self.policy.approval = cancel
        with self.assertRaises(asyncio.CancelledError): self.source_review()
        self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_policy_exception_and_malformed_authority_cleanup(self):
        for action in ("approve", "decline"):
            self.setUp(); self.setup_source(action); self.legacy_policy.invalid_basis = True
            before = copy.deepcopy(self.db.data)
            with self.assertRaises(self.a.ContractError): self.source_review()
            self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_fabricated_original_binding_is_rejected(self):
        self.setup_source("decline"); self.policy.fake_original = True
        before = copy.deepcopy(self.db.data)
        with self.assertRaisesRegex(self.a.ContractError, "cannot fabricate an original claim binding"):
            self.source_review()
        self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_retry_uses_fresh_view_handle_and_same_basis(self):
        self.setup_source(); self.db.retry_callback = True
        handles = []; original = self.policy.approval
        async def capture(view, intent, now, *, principal):
            handle, = self.identity_api._PRINCIPAL_EVALUATIONS
            handles.append((view, handle, principal))
            return await original(view, intent, now, principal=principal)
        self.policy.approval = capture
        result = self.source_review()
        self.assertEqual(2, len(handles))
        self.assertIsNot(handles[0][0], handles[1][0]); self.assertIsNot(handles[0][1], handles[1][1])
        self.assertEqual([1, 2], [x[2]._attempt.transaction_id for x in handles])
        self.assertEqual(self.db.attempt_documents[0], self.db.attempt_documents[1])
        self.assertEqual(self.source_operation, result.operation); self.assert_clean_handles()

    def test_source_replacement_cleanup_cannot_discard_new_exact_handle(self):
        self.setup_source()
        async def exercise(session):
            view = self.a.ReadView(self.db, session)
            guard = self.b._SourceReviewGuard(self.source_operation, self.context("owner"))
            try:
                await guard.prepare(view, self.source_operation)
                old = guard.handles[view]
                await guard.prepare(view, self.source_operation)
                new = guard.handles[view]
                self.assertIsNot(old, new)
                guard.discard(view, old)
                self.assertIs(new, guard.handles[view])
                self.assertIs(type(guard.require(view, new, "owner")), self.identity_api.CanonicalPrincipal)
                with self.assertRaises(self.a.ContractError): guard.require(view, old, "owner")
            finally:
                guard.close()
            raise self.a.ContractError("controlled lifecycle rollback")
        before = copy.deepcopy(self.db.data)
        with self.assertRaisesRegex(self.a.ContractError, "controlled lifecycle rollback"):
            self.run_async(self.a._transaction(self.db, exercise))
        self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_failed_replacement_invalidates_old_evidence_and_aborts(self):
        self.setup_source()
        async def exercise(session):
            view = self.a.ReadView(self.db, session)
            guard = self.b._SourceReviewGuard(self.source_operation, self.context("owner"))
            try:
                await guard.prepare(view, self.source_operation)
                old = guard.handles[view]
                self.db.native_unacknowledged = True
                try:
                    await guard.prepare(view, self.source_operation)
                except self.native_result.InvalidOperation:
                    self.assertNotIn(view, guard.handles)
                    with self.assertRaises(self.a.ContractError): guard.require(view, old, "owner")
                    raise
                self.fail("failed guard acknowledgement was accepted")
            finally:
                guard.close()
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.native_result.InvalidOperation):
            self.run_async(self.a._transaction(self.db, exercise))
        self.assertEqual(before, self.db.data); self.assert_clean_handles()

    def test_source_transaction_commit_reply_loss_is_not_a_returned_review(self):
        self.setup_source(); self.db.lose_commit_reply = True
        with self.assertRaisesRegex(RuntimeError, "synthetic lost commit reply"): self.source_review()
        self.assertNotIn(self.commands.COLLECTION, self.db.data)
        self.assertEqual("pending", self.db.data[self.a.REQUESTS][0]["status"])
        self.assert_clean_handles()


class PrivateInvocationSpecifications(unittest.TestCase):
    setUp = ProviderDecisionSpecifications.setUp
    run_async = ProviderDecisionSpecifications.run_async
    operation = ProviderDecisionSpecifications.operation
    contracts = ActualConsumerContractSpecifications.contracts
    real_review = ActualConsumerContractSpecifications.real_review
    prepared = GuardedConsumerSpecifications.prepared
    context = GuardedConsumerSpecifications.context
    publish_guarded = GuardedConsumerSpecifications.publish_guarded
    read_guarded = GuardedConsumerSpecifications.read_guarded

    def setup_execute(self, action="approve"):
        self.prepared(action)
        self.db.allow_plan_preflight = True
        self.request = SimpleNamespace(state=SimpleNamespace(**{
            self.commands._DOMAIN_OPERATION_ATTRIBUTE: copy.deepcopy(self.scope_value)}))
        self.consumptions, self.handles, self.full_proofs = [], [], []
        original = self.b._consume_decision_invocation
        def consume(trace, result):
            self.handles.append(trace)
            self.full_proofs.append(json.loads(self.b._DECISION_INVOCATIONS[trace]["winner"]["proof_json"]))
            value = original(trace, result)
            self.consumptions.append(value)
            with self.assertRaises(self.a.ContractError): original(trace, result)
            return value
        self.b._consume_decision_invocation = consume
        self.addCleanup(setattr, self.b, "_consume_decision_invocation", original)
        async def prepare(*args):
            return self.reviewed, self.context(self.reviewed.operation.actor_id)
        self.prepare = prepare
        self.execute = self.b.make_private_decision_execute(db=self.db, adapter=self.policy,
                                                           prepare=prepare, clock=lambda: NOW)

    def args(self):
        return (SimpleNamespace(normalized_only=True), self.request,
                {"id": self.reviewed.operation.actor_id}, copy.deepcopy(self.scope_value["context"]),
                self.scope_value["base_version"], self.reviewed.operation.original_request_id)

    def invoke(self):
        return self.run_async(self.execute(*self.args()))

    def clean(self):
        self.assertEqual({}, dict(self.b._DECISION_INVOCATIONS))
        for handle in self.handles:
            with self.assertRaises(self.a.ContractError): self.b._trace_require(handle)
        self.assertIsNone(self.db.active_session)
        self.assertNotIn("notifications", self.db.data)
        self.assertEqual(self.scope_value, self.commands.command_operation(self.request))

    def test_private_new_approval_consumes_full_proof_once_and_preserves_public_receipt(self):
        # Seed selected-horse reuse BEFORE the reviewed basis and frozen plan.
        # The default fixture has only unrelated H0 and selects new H1/H2 grants.
        existing = self.f.ApprovalSpecifications.reused(
            SimpleNamespace(c=self.a, db=self.db, adapter=self.adapter))
        original_grant = copy.deepcopy(existing)
        original_count = len(self.db.data[self.a.GRANTS])
        self.setup_execute()
        result = self.invoke()
        self.assertEqual("committed", result["outcome"])
        self.assertEqual([True], self.consumptions)
        self.assertEqual(self.reviewed.operation.key, self.full_proofs[0]["operation_id"])
        self.assertEqual(self.reviewed.source_digest, self.full_proofs[0]["source_digest"])
        self.assertTrue(any(not grant["created"] for grant in self.full_proofs[0]["grants"]))
        grants = {grant["horse_id"]: grant for grant in self.full_proofs[0]["grants"]}
        self.assertEqual({"H1", "H2"}, set(grants))
        self.assertEqual({"horse_id": "H1", "grant_id": "existing", "created": False}, grants["H1"])
        self.assertIs(True, grants["H2"]["created"])
        retained = next(g for g in self.db.data[self.a.GRANTS] if g["id"] == "existing")
        self.assertEqual(original_grant, {k: v for k, v in retained.items() if k != self.a.FENCE})
        self.assertEqual(original_count + 1, len(self.db.data[self.a.GRANTS]))
        self.assertLessEqual(set(result["receipt"]), self.b.RECEIPT_FIELDS)
        self.assertEqual("held", result["receipt"]["notice_state"])
        self.assertNotIn("proof", result); self.clean()

    def test_private_old_winner_has_receipt_but_no_fresh_eligibility(self):
        self.setup_execute()
        self.publish_guarded()
        result = self.invoke()
        self.assertEqual("committed", result["outcome"])
        self.assertEqual([False], self.consumptions); self.clean()

    def test_private_decline_and_cancel_have_distinct_freshness(self):
        for action, fresh in (("decline", True), ("cancel", False)):
            self.setUp(); self.setup_execute(action)
            result = self.invoke()
            self.assertEqual("committed", result["outcome"])
            self.assertEqual([fresh], self.consumptions, action)
            self.assertEqual("not_requested" if action == "cancel" else "held", result["receipt"]["notice_state"])
            self.clean()

    def test_private_callback_retry_keeps_only_final_new_attempt(self):
        self.setup_execute(); self.db.retry_callback = True
        source_attempts = copy.deepcopy(self.db.attempt_documents)
        self.assertEqual(1, len(source_attempts))
        self.assertEqual("pending", source_attempts[0][self.a.REQUESTS][0]["status"])
        self.assertNotIn(self.a.PROOF, source_attempts[0][self.a.REQUESTS][0])
        self.invoke()
        self.assertEqual(source_attempts, self.db.attempt_documents[:len(source_attempts)])
        publication_attempts = self.db.attempt_documents[len(source_attempts):]
        self.assertEqual(2, len(publication_attempts))
        self.assertEqual(publication_attempts[0], publication_attempts[1])
        self.assertEqual({1, 2}, {p._attempt.transaction_id for _, _, _, p in self.policy_events})
        self.assertEqual([True], self.consumptions); self.clean()

    def test_private_aborted_attempt_then_other_old_winner_does_not_leak(self):
        self.setup_execute(); self.db.retry_callback = True; self.db.other_winner_after_abort = True
        source_attempts = copy.deepcopy(self.db.attempt_documents)
        self.assertEqual(1, len(source_attempts))
        self.assertEqual("pending", source_attempts[0][self.a.REQUESTS][0]["status"])
        self.assertNotIn(self.a.PROOF, source_attempts[0][self.a.REQUESTS][0])
        self.invoke()
        self.assertEqual(source_attempts, self.db.attempt_documents[:len(source_attempts)])
        publication_attempts = self.db.attempt_documents[len(source_attempts):]
        self.assertEqual(2, len(publication_attempts))
        self.assertEqual({1, 2}, {p._attempt.transaction_id for _, _, _, p in self.policy_events})
        final_methods = [method for method, _, _, p in self.policy_events if p._attempt.transaction_id == 2]
        self.assertTrue(final_methods)
        self.assertNotIn("approval", final_methods)
        self.assertEqual(publication_attempts[0][self.a.REQUESTS][0][self.a.PROOF],
                         publication_attempts[1][self.a.REQUESTS][0][self.a.PROOF])
        self.assertEqual([False], self.consumptions); self.clean()

    def test_private_lost_commit_reply_cannot_be_revived_by_receipt(self):
        self.setup_execute("decline"); self.db.lose_commit_reply = True
        with self.assertRaises(self.a.OutcomeUnknown): self.invoke()
        self.assertEqual([], self.consumptions); self.clean()
        self.db.lose_commit_reply = False
        self.assertEqual("committed", self.read_guarded()["outcome"])
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_late_projection_failure_clears_trace(self):
        self.setup_execute()
        original = self.b._trace_winner
        def fail(*args):
            original(*args)
            raise self.a.ContractError("synthetic late projection failure")
        self.b._trace_winner = fail
        self.addCleanup(setattr, self.b, "_trace_winner", original)
        with self.assertRaises(self.a.OutcomeUnknown): self.invoke()
        self.assertEqual([], self.consumptions)
        self.assertEqual("pending", self.db.data[self.a.REQUESTS][0]["status"]); self.clean()

    def test_private_changed_native_attempt_at_final_hook_cannot_promote(self):
        self.setup_execute()
        original = self.b._trace_winner
        def change(trace, view, *rest):
            view._session._server_session.transaction_id += 1
            return original(trace, view, *rest)
        self.b._trace_winner = change
        self.addCleanup(setattr, self.b, "_trace_winner", original)
        with self.assertRaises(self.a.OutcomeUnknown): self.invoke()
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_final_A_projection_mismatch_is_unknown(self):
        self.setup_execute()
        original = self.a.publish_owner_approval
        async def changed(*args, **kwargs):
            result = await original(*args, **kwargs)
            return {**result, "proof": {"request_id": "different"}}
        self.a.publish_owner_approval = changed
        self.addCleanup(setattr, self.a, "publish_owner_approval", original)
        with self.assertRaises(self.a.OutcomeUnknown): self.invoke()
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_changed_original_scope_during_prepare_holds_before_publication(self):
        self.setup_execute()
        async def changed(*args):
            getattr(self.request.state, self.commands._DOMAIN_OPERATION_ATTRIBUTE)["base_version"] = "changed"
            return await self.prepare(*args)
        self.execute = self.b.make_private_decision_execute(db=self.db, adapter=self.policy,
            prepare=changed, clock=lambda: NOW)
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.ContractError): self.invoke()
        self.assertEqual(before, self.db.data)
        self.assertEqual({}, dict(self.b._DECISION_INVOCATIONS))

    def test_private_wrong_caller_is_rejected_before_preparation(self):
        self.setup_execute("decline")
        args = list(self.args()); args[2] = {"id": "another-user"}
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.ContractError): self.run_async(self.execute(*args))
        self.assertEqual(before, self.db.data); self.assertEqual([], self.consumptions); self.clean()

    def test_private_mutated_context_during_prepare_is_rejected(self):
        self.setup_execute("decline")
        async def changed(parsed, request, user, context, base, original):
            context["subject_id"] = "another-request"
            return await self.prepare(parsed, request, user, context, base, original)
        self.execute = self.b.make_private_decision_execute(db=self.db, adapter=self.policy,
            prepare=changed, clock=lambda: NOW)
        before = copy.deepcopy(self.db.data)
        with self.assertRaises(self.a.ContractError): self.invoke()
        self.assertEqual(before, self.db.data); self.assertEqual([], self.consumptions); self.clean()

    def test_private_mutated_caller_after_freeze_is_rejected(self):
        self.setup_execute("decline")
        args = list(self.args()); original = self.b.freeze_command_decision_plan
        async def changed(*values, **kwargs):
            result = await original(*values, **kwargs)
            args[2]["id"] = "another-user"
            return result
        self.b.freeze_command_decision_plan = changed
        self.addCleanup(setattr, self.b, "freeze_command_decision_plan", original)
        with self.assertRaises(self.a.ContractError): self.run_async(self.execute(*args))
        self.assertEqual("pending", self.db.data[self.a.REQUESTS][0]["status"])
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_mutated_context_after_commit_invalidates_trace_not_history(self):
        self.setup_execute("decline")
        args = list(self.args()); original = self.b.publish_guarded_decision
        async def changed(*values, **kwargs):
            result = await original(*values, **kwargs)
            args[3]["subject_id"] = "another-request"
            return result
        self.b.publish_guarded_decision = changed
        self.addCleanup(setattr, self.b, "publish_guarded_decision", original)
        with self.assertRaises(self.a.ContractError): self.run_async(self.execute(*args))
        self.assertEqual("declined", self.db.data[self.a.REQUESTS][0]["status"])
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_argument_mismatch_and_recursive_entry_are_rejected(self):
        self.setup_execute()
        args = list(self.args()); args[-1] = "another-operation"
        with self.assertRaises(self.a.ContractError): self.run_async(self.execute(*args))
        async def recursive(*args):
            await self.execute(*args)
        self.execute = self.b.make_private_decision_execute(db=self.db, adapter=self.policy,
            prepare=recursive, clock=lambda: NOW)
        with self.assertRaises(self.a.ContractError): self.invoke()
        self.assertEqual({}, dict(self.b._DECISION_INVOCATIONS))

    def test_private_cancellation_during_publication_invalidates_lifetime(self):
        self.setup_execute()
        original = self.policy.approval
        async def cancelled(*args, **kwargs):
            await original(*args, **kwargs)
            raise asyncio.CancelledError()
        self.policy.approval = cancelled
        with self.assertRaises(asyncio.CancelledError): self.invoke()
        self.assertEqual([], self.consumptions)
        self.assertEqual("pending", self.db.data[self.a.REQUESTS][0]["status"]); self.clean()

    def test_private_missing_phase_or_tampered_final_lineage_never_seals(self):
        self.setup_execute()
        original = self.b._trace_winner
        def changed(trace, *args):
            original(trace, *args)
            self.b._DECISION_INVOCATIONS[trace]["winner"]["result_json"] = '{}'
        self.b._trace_winner = changed
        self.addCleanup(setattr, self.b, "_trace_winner", original)
        with self.assertRaises(self.a.OutcomeUnknown): self.invoke()
        self.assertEqual([], self.consumptions); self.clean()

    def test_private_detached_handle_and_direct_unguarded_trace_are_rejected(self):
        self.setup_execute()
        with self.assertRaises(self.a.ContractError): self.b._DecisionInvocation()
        forged = object.__new__(self.b._DecisionInvocation)
        for candidate in (forged, object(), {}, self.scope_value):
            with self.assertRaises(self.a.ContractError): self.b._trace_require(candidate)
        with self.assertRaises(self.a.ContractError): copy.copy(forged)
        with self.assertRaises(self.a.ContractError): copy.deepcopy(forged)
        with self.assertRaises(self.a.ContractError):
            self.run_async(self.b.publish_decision(self.db, adapter=self.legacy_policy, reviewed=self.reviewed,
                common_version=self.commands.version, clock=lambda: NOW, _trace=forged))
        self.clean()

    def test_private_callback_is_controlled_entry_not_shared_attestation(self):
        # This directly invoked fixture deliberately assumes the configured
        # server callback boundary. It DOES NOT authenticate fabricated Request
        # objects or prove a real shared insert. Care's accepted source contract
        # supplies that call-graph premise; no new attestation API is claimed.
        self.setup_execute("decline")
        result = self.invoke()
        self.assertEqual({"outcome", "receipt"}, set(result))
        self.assertNotIn("fresh", result); self.assertNotIn("eligibility", result)
        self.assertEqual([True], self.consumptions); self.clean()

    def test_private_Int64_attempt_acceptance_preserves_exact_view_identity(self):
        from bson.int64 import Int64
        self.setup_execute("decline")
        async def inspect(session):
            # Provider-only qualification: no Identity predicate is patched or
            # called with this native number. Its repair belongs to its owner.
            session._server_session.transaction_id = Int64(7)
            view = self.a.ReadView(self.db, session)
            attempt = self.b._original_read_attempt(view)
            self.assertIs(type(attempt.transaction_id), int)
            self.assertEqual(7, attempt.transaction_id)
            self.b._require_original_attempt(view, attempt)
            with self.assertRaises(self.a.ContractError):
                self.b._require_original_attempt(self.a.ReadView(self.db, session), attempt)
            session._server_session.transaction_id = Int64(8)
            with self.assertRaises(self.a.ContractError): self.b._require_original_attempt(view, attempt)
        self.run_async(self.a._transaction(self.db, inspect)); self.clean()

    def test_private_native_number_rejects_spoofing_metaclass_without_callbacks(self):
        self.setup_execute("decline")
        calls = []
        class SpoofingMeta(type):
            def __eq__(cls, other): calls.append("type equality"); return True
            __hash__ = type.__hash__
        class SpoofingNumber(metaclass=SpoofingMeta):
            def __lt__(self, other): calls.append("comparison"); raise AssertionError("comparison called")
            def __int__(self): calls.append("coercion"); raise AssertionError("coercion called")
            def __index__(self): calls.append("index"); raise AssertionError("index called")
        async def inspect(session):
            session._server_session.transaction_id = SpoofingNumber()
            with self.assertRaises(self.a.ContractError):
                self.b._original_read_attempt(self.a.ReadView(self.db, session))
            self.assertEqual([], calls)
        self.run_async(self.a._transaction(self.db, inspect)); self.clean()

    def test_private_native_number_rejects_coercion_missing_and_replaced_identity(self):
        from bson.int64 import Int64
        self.setup_execute("decline")
        class ForeignInt(int): pass
        async def inspect(session):
            view = self.a.ReadView(self.db, session)
            for value in (True, -1, Int64(-1), "7", 7.0, ForeignInt(7), None):
                session._server_session.transaction_id = value
                with self.assertRaises(self.a.ContractError, msg=repr(value)): self.b._original_read_attempt(view)
            session._server_session = SimpleNamespace()
            with self.assertRaises(self.a.ContractError): self.b._original_read_attempt(view)
            session._server_session = SimpleNamespace(transaction_id=7)
            attempt = self.b._original_read_attempt(view)
            session._server_session = SimpleNamespace(transaction_id=7)
            with self.assertRaises(self.a.ContractError): self.b._require_original_attempt(view, attempt)
        self.run_async(self.a._transaction(self.db, inspect)); self.clean()


def native_transaction_source_contract():
    """Extract pinned value/control-flow definitions, never a native client.

    The finite run must pin these installed inputs. No module top level,
    executor initialization, network operation or driver client is executed.
    This is an explicitly synthetic transport beneath exact selected methods.
    """
    from importlib.metadata import distribution
    import time
    from bson.int64 import Int64
    motor = Path(distribution("motor").locate_file("motor/core.py"))
    session = Path(distribution("pymongo").locate_file("pymongo/client_session.py"))
    expected = {motor: "0ab8cf0e0393e58d3405afc404ed05df836102cb0976223a3d94cb0c48c95644",
                session: "be2894aad87570230d0aced33f7f14c7a47ba5133529b4dba5e08fd7bb5f8f39"}
    for path, digest in expected.items():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise AssertionError("Native transaction source changed; requalify before execution: " + str(path))
    errors = {"Optional": Optional, "Iterable": Iterable, "Mapping": Mapping,
              "Any": Any, "cast": cast}
    extract_contract(Path(distribution("pymongo").locate_file("pymongo/errors.py")),
        {"PyMongoError", "ConnectionFailure", "OperationFailure", "WriteConcernError", "WTimeoutError", "InvalidOperation"}, errors)
    ns = {"pymongo": SimpleNamespace(errors=SimpleNamespace(**errors)), "time": time, "Int64": Int64,
          "Optional": Optional, "Callable": Any, "Dict": dict, "Any": Any, "NoReturn": Any, **errors}
    extract_contract(motor, {"_WITH_TRANSACTION_RETRY_TIME_LIMIT", "_within_time_limit",
        "_max_time_expired_error", "_MotorTransactionContext"}, ns)
    extract_contract(session, {"_TxnState", "_reraise_with_unknown_commit"}, ns)
    # OperationFailure code classification is outside these controls; no such
    # branch is simulated. RuntimeError exercises the exact finally path.
    ns["_UNKNOWN_COMMIT_ERROR_CODES"] = frozenset()
    def method(path, owner, name):
        tree = ast.parse(path.read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == owner)
        node = next(n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
        # Preserve the exact body/decorators; postponed annotations avoid
        # importing the native transport types used only for annotations.
        future = ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0)
        module = ast.fix_missing_locations(ast.Module(body=[future, node], type_ignores=[]))
        exec(compile(module, str(path), "exec"), ns)
        return ns[name]
    return SimpleNamespace(with_transaction=method(motor, "AgnosticClientSession", "with_transaction"),
        context=ns["_MotorTransactionContext"], error=errors["PyMongoError"],
        commit=method(session, "ClientSession", "commit_transaction"),
        finish=method(session, "ClientSession", "_finish_transaction_with_retry"),
        transaction_number=method(session, "_ServerSession", "transaction_id"), states=ns["_TxnState"])


class NativeTransactionControlSpecifications(unittest.TestCase):
    def setUp(self):
        self.native = native_transaction_source_contract()

    def session(self, *, commit_error=None, lower_retry=False):
        native = self.native
        class Session:
            in_transaction = False
            starts = commits = aborts = lower_commands = 0
            def start_transaction(inner, *args):
                inner.starts += 1; inner.in_transaction = True
                return native.context(inner)
            async def commit_transaction(inner):
                inner.commits += 1
                inner.lower_commands += 2 if lower_retry else 1
                inner.in_transaction = False
                if commit_error is not None: raise commit_error
            async def abort_transaction(inner):
                inner.aborts += 1; inner.in_transaction = False
        return Session()

    def test_native_context_exit_commit_returns_exact_last_callback_result(self):
        session = self.session(); returned = {"private": object()}
        async def callback(s): self.assertIs(s, session); return returned
        result = asyncio.run(self.native.with_transaction(session, callback))
        self.assertIs(returned, result)
        self.assertEqual((1, 1, 0), (session.starts, session.commits, session.aborts))

    def test_native_callback_transient_retry_replaces_result_and_transaction(self):
        session = self.session(); results = []
        async def callback(s):
            value = {"attempt": s.starts}; results.append(value)
            if s.starts == 1: raise self.native.error("transient", error_labels={"TransientTransactionError"})
            return value
        result = asyncio.run(self.native.with_transaction(session, callback))
        self.assertIs(results[1], result)
        self.assertEqual((2, 1, 1), (session.starts, session.commits, session.aborts))

    def test_native_context_commit_unknown_error_bypasses_later_commit_loop(self):
        error = self.native.error("unknown", error_labels={"UnknownTransactionCommitResult"})
        session = self.session(commit_error=error); calls = []
        async def callback(s): calls.append(s.starts); return {"attempt": s.starts}
        with self.assertRaises(self.native.error): asyncio.run(self.native.with_transaction(session, callback))
        self.assertEqual([1], calls); self.assertEqual(1, session.commits)

    def test_native_lower_commit_retry_does_not_reenter_callback(self):
        session = self.session(lower_retry=True); calls = []
        async def callback(s): calls.append(s.starts); return "same-callback"
        self.assertEqual("same-callback", asyncio.run(self.native.with_transaction(session, callback)))
        self.assertEqual([1], calls); self.assertEqual(2, session.lower_commands)
        # Native lower commit delegation, with transport retry explicitly fake.
        owner = SimpleNamespace()
        commands = []
        def finish(conn, name): commands.append(name); return {"ok": 1}
        def retry(retryable, fn, passed, bulk):
            self.assertTrue(retryable); self.assertIs(owner, passed)
            fn(passed, object(), True)
            return fn(passed, object(), True)
        owner._finish_transaction = finish
        owner._client = SimpleNamespace(_retry_internal=retry)
        self.assertEqual({"ok": 1}, self.native.finish(owner, "commitTransaction"))
        self.assertEqual(["commitTransaction", "commitTransaction"], commands)

    def test_native_COMMITTED_state_is_set_even_when_commit_raises(self):
        native = self.native
        def failed(command): raise RuntimeError("synthetic lost commit reply")
        owner = SimpleNamespace(_check_ended=lambda: None,
            _transaction=SimpleNamespace(state=native.states.IN_PROGRESS), _finish_transaction_with_retry=failed)
        with self.assertRaises(RuntimeError): native.commit(owner)
        self.assertIs(native.states.COMMITTED, owner._transaction.state)

    def test_native_callback_and_commit_cancellation_do_not_return_success(self):
        session = self.session()
        async def cancelled(s): raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError): asyncio.run(self.native.with_transaction(session, cancelled))
        self.assertEqual((1, 0, 1), (session.starts, session.commits, session.aborts))
        session = self.session(commit_error=asyncio.CancelledError())
        async def callback(s): return "candidate"
        with self.assertRaises(asyncio.CancelledError): asyncio.run(self.native.with_transaction(session, callback))
        self.assertEqual(1, session.commits)

    def test_native_server_transaction_property_is_exact_Int64(self):
        from bson.int64 import Int64
        value = self.native.transaction_number.fget(SimpleNamespace(_transaction_id=7))
        self.assertIs(type(value), Int64); self.assertEqual(7, value)


if __name__ == "__main__":
    signal.alarm(120)
    unittest.main(verbosity=2)
