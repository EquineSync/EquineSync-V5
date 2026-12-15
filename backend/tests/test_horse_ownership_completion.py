"""Finite synthetic kernel tests, not action authority or real Mongo proof.

The in-memory transaction models rollback only to exercise write contracts.
No app, Mongo client, HTTP endpoint, provider or permission substitute is used.
"""
import copy
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bson import ObjectId
from bson.int64 import Int64
from core import horse_ownership_transfers as hlc


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def inputs(action="complete", physical_id="physical-horse"):
    key = {"actor_id": "manager" if action == "complete" else "B", "barn_id": "barn",
           "adapter": hlc.ADAPTER, "action": action, "request_id": "synthetic-op-001"}
    key["_id"] = digest(key)
    horse = {"_id": physical_id, "id": "horse", "barn_id": "barn", "owner_id": "A",
             "primary_owner_id": "A", "owner_user_id": "A", "secondary_owner_ids": [],
             "owner_user_ids": ["A"], "ownership_effect_epoch": 3}
    context = {"adapter": hlc.ADAPTER, "subject_id": "horse",
               "record_id": "new" if action == "complete" else "request", "source_version": "test-source-v1"}
    data = {"receipt_key": key, "fingerprint": "f" * 64, "context": context,
            "base_version": "b" * 64, "horse": horse, "source_owner_id": "A", "target_owner_id": "B",
            "recorded_at": "2026-10-24T00:00:00+00:00", "reason": "synthetic transfer"}
    if action == "accept":
        data["transfer"] = {"_id": "physical-request", "id": "request", "horse_id": "horse",
                            "source_barn_id": "barn", "destination_barn_id": "barn",
                            "from_owner_user_id": "A", "to_owner_user_id": "B",
                            "status": "pending_acceptance", "requires_barn_approval": False,
                            "categories": ["identity_public"], "policy_version": "test-policy-v1",
                            "ownership_source_witness": {"schema_version": 1,
                                "horse": hlc._observe(horse, hlc._HORSE_FIELDS)}}
        data["archive_snapshot"] = {"identity_public": {"name": "Synthetic horse"}}
    return data


def matches(row, query):
    if "$and" in query:
        return all(matches(row, item) for item in query["$and"])
    if "$expr" in query:
        def evaluate(expr):
            if type(expr) is str and expr.startswith("$"):
                return row.get(expr[1:])
            if type(expr) is dict:
                if "$literal" in expr: return expr["$literal"]
                if "$type" in expr:
                    return hlc._bson_type(evaluate(expr["$type"]))
                if "$eq" in expr:
                    left, right = map(evaluate, expr["$eq"])
                    return left == right
                if "$and" in expr: return all(evaluate(item) for item in expr["$and"])
            return expr
        return evaluate(query["$expr"])
    for key, predicate in query.items():
        if "$exists" in predicate and (key in row) != predicate["$exists"]:
            return False
        if "$eq" in predicate and (key not in row or row[key] != predicate["$eq"]):
            return False
    return True


class Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def record(self, verb, session):
        if session is not self.db.session or not session.in_transaction:
            raise AssertionError("Every kernel operation must use this active session")
        self.db.calls.append((self.name, verb, session))
        if self.db.fail == (self.name, verb):
            raise RuntimeError("Injected synthetic failure")

    def find(self, query, projection, *, session):
        # The care boundary resolves the named accounts and contacts inside this transaction.
        self.record("find", session)
        # By id (the care boundary's accounts and contacts), or by equality or $in (a horse's recorded changes of hands
        # and the profiles merged into it).
        if isinstance(query.get("id"), dict):
            found = [row for row in self.db.rows[self.name] if row["id"] in query["id"]["$in"]]
        else:
            found = [row for row in self.db.rows[self.name]
                     if all(row.get(k) in v["$in"] if isinstance(v, dict) else row.get(k) == v for k, v in query.items())]
        rows = [{key: copy.deepcopy(row[key]) for key, show in projection.items() if show and key in row} for row in found]

        async def to_list(limit):
            return rows[:limit]

        return SimpleNamespace(to_list=to_list)

    async def find_one(self, query, *, session):
        self.record("find", session)
        found = [row for row in self.db.rows[self.name] if matches(row, query)]
        if len(found) > 1:
            raise AssertionError("Synthetic fixture has duplicate physical keys")
        return copy.deepcopy(found[0]) if found else None

    async def update_one(self, query, change, *, session):
        self.record("update", session)
        found = [row for row in self.db.rows[self.name] if matches(row, query)]
        if self.db.zero_match == self.name:
            found = []
        if found:
            found[0].update(copy.deepcopy(change["$set"]))
        return SimpleNamespace(acknowledged=self.db.ack, matched_count=len(found))

    async def insert_one(self, document, *, session):
        self.record("insert", session)
        if any(row["_id"] == document["_id"] for row in self.db.rows[self.name]):
            raise RuntimeError("Synthetic duplicate key")
        self.db.rows[self.name].append(copy.deepcopy(document))
        return SimpleNamespace(acknowledged=self.db.ack, inserted_id=document["_id"])


class Session:
    def __init__(self, db):
        self.db, self.in_transaction = db, True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.in_transaction = False

    async def with_transaction(self, callback, **options):
        self.db.transaction_options = options
        before = copy.deepcopy(self.db.rows)
        for attempt in range(2 if self.db.retry else 1):
            try:
                result = await callback(self)
                if self.db.retry and attempt == 0:
                    self.db.rows = copy.deepcopy(before)  # synthetic aborted first attempt
                    continue
                if self.db.unknown_commit:
                    raise TimeoutError("Synthetic commit acknowledged too late")
                self.db.committed = True
                return result
            except Exception:
                if not self.db.unknown_commit:
                    self.db.rows = copy.deepcopy(before)
                raise


class Store:
    def __init__(self, data):
        self.rows = {name: [] for name in ("horses", "horse_transfer_requests", "horse_transfers",
                     "horse_transfer_archives", "horse_lifecycle_events", "independent_grants")}
        self.rows["horses"] = [copy.deepcopy(data["horse"])]
        if data.get("transfer"):
            self.rows["horse_transfer_requests"] = [copy.deepcopy(data["transfer"])]
        self.rows["independent_grants"] = [{"_id": "grant", "grantee": "A"}]
        self.calls = []
        self.fail, self.zero_match, self.ack = None, None, True
        self.retry = self.unknown_commit = self.committed = False
        self.session = Session(self)
        self.client = self

    def __getattr__(self, name):
        if name in self.rows:
            return Collection(self, name)
        raise AttributeError(name)

    async def start_session(self):
        return self.session


class OwnershipKernelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Any accidental live transport attempt fails instead of reaching data.
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    async def test_someone_the_owner_removed_who_receives_the_horse_comes_off_the_list(self):
        data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data)
        db.rows["horses"][0]["removed_custodian_user_ids"] = ["B", "C"]
        await hlc._run_initial_transaction(db, plan=plan)
        self.assertEqual(db.rows["horses"][0]["owner_id"], "B")
        self.assertEqual(db.rows["horses"][0]["removed_custodian_user_ids"], ["C"])

    async def test_recoverable_completion_ends_the_previous_owner_vet_instruction(self):
        data = inputs()
        data["horse"]["emergency_vet_authorization"] = {"authorized": True, "max_amount": 400}
        plan = hlc.compile_ownership_plan(**data)
        for known_people, confirmed in ((["A", "B"], True), (["A"], False)):
            with self.subTest(known_people=known_people):
                db = Store(data)
                db.rows.update({"owners": [], "users": [{"id": person} for person in known_people]})
                await hlc._run_initial_transaction(db, plan=plan)
                horse = db.rows["horses"][0]
                self.assertIsNone(horse["emergency_vet_authorization"])
                self.assertEqual(horse["emergency_vet_owner_change"], {
                    "transfer_id": horse["ownership_transfer_last_id"], "at": horse["ownership_transfer_last_at"],
                    "ended_record": True, "owner_change_confirmed": confirmed})

    async def test_management_postimage_history_proof_and_grants(self):
        data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data)
        result = await hlc._run_initial_transaction(db, plan=plan)
        self.assertIsInstance(result, hlc._CommittedEffect)
        self.assertTrue(db.committed)
        horse = db.rows["horses"][0]
        self.assertEqual([horse[name] for name in hlc._OWNER_NAMES], ["B", "B", "B", [], ["B"]])
        self.assertEqual(horse["ownership_effect_epoch"], 4)
        self.assertEqual(db.rows["independent_grants"], [{"_id": "grant", "grantee": "A"}])
        history = db.rows["horse_transfers"][0]
        self.assertEqual(history["ownership_effect_proof"]["plan_digest"], plan.digest)
        self.assertEqual(history["ownership_effect_proof"]["case_closure"], "unverified")
        self.assertNotIn("ownership_effect_proof", db.rows["horse_lifecycle_events"][0]["payload"])
        self.assertEqual(db.transaction_options["read_concern"].level, "snapshot")
        self.assertEqual(db.transaction_options["write_concern"].document, {"w": "majority"})
        self.assertEqual(db.transaction_options["max_commit_time_ms"], 10000)

    async def test_controlled_accept_stages_archive_and_request_together(self):
        data = inputs("accept"); db = Store(data); plan = hlc.compile_ownership_plan(**data)
        staged = await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        self.assertIsInstance(staged, hlc._StagedEffect)
        self.assertFalse(db.committed)
        request = db.rows["horse_transfer_requests"][0]
        self.assertEqual(request["status"], "accepted")
        self.assertEqual(db.rows["horse_transfer_archives"][0]["snapshot"], data["archive_snapshot"])
        self.assertEqual(request["archive_id"], db.rows["horse_transfer_archives"][0]["_id"])
        self.assertEqual(request["ownership_effect_proof"]["operation_id"], data["receipt_key"]["_id"])

    async def test_every_mandatory_insert_failure_aborts_synthetic_transaction(self):
        for action, collection in [("complete", "horse_transfers"), ("complete", "horse_lifecycle_events"),
                                   ("accept", "horse_transfer_archives")]:
            with self.subTest(action=action, collection=collection):
                data = inputs(action); db = Store(data); before = copy.deepcopy(db.rows)
                db.fail = (collection, "insert")
                with self.assertRaises(hlc.OwnershipOutcomeUnknown):
                    await hlc._run_initial_transaction(db, plan=hlc.compile_ownership_plan(**data))
                self.assertEqual(db.rows, before)

    async def test_request_zero_match_cannot_leave_accepted_or_changed_horse(self):
        data = inputs("accept"); db = Store(data); before = copy.deepcopy(db.rows)
        db.zero_match = "horse_transfer_requests"
        with self.assertRaises(hlc.OwnershipOutcomeUnknown):
            await hlc._run_initial_transaction(db, plan=hlc.compile_ownership_plan(**data))
        self.assertEqual(db.rows, before)

    async def test_horse_zero_match_stops_other_effects(self):
        data = inputs(); db = Store(data); db.zero_match = "horses"
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc._apply_plan_in_session(db, session=db.session, plan=hlc.compile_ownership_plan(**data))
        self.assertFalse(db.rows["horse_transfers"])

    async def test_missing_is_distinct_from_null_in_source_cas(self):
        data = inputs(); del data["horse"]["owner_user_id"]
        plan = hlc.compile_ownership_plan(**data); db = Store(data)
        db.rows["horses"][0]["owner_user_id"] = None
        with self.assertRaisesRegex(hlc.OwnershipHeld, "horse_source_changed"):
            await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        self.assertFalse(any(verb != "find" for _, verb, _ in db.calls))

    async def test_source_owner_barn_epoch_and_request_changes_hold(self):
        for field, value in [("owner_user_ids", ["A", "C"]), ("barn_id", "elsewhere"),
                             ("ownership_effect_epoch", 4)]:
            data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data)
            db.rows["horses"][0][field] = value
            with self.subTest(field=field), self.assertRaises(hlc.OwnershipHeld):
                await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        data = inputs("accept"); plan = hlc.compile_ownership_plan(**data); db = Store(data)
        db.rows["horse_transfer_requests"][0]["requires_barn_approval"] = True
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc._apply_plan_in_session(db, session=db.session, plan=plan)

    async def test_competing_stale_plan_does_not_transfer_the_winners_horse(self):
        data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data)
        await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        before = copy.deepcopy(db.rows)
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        self.assertEqual(before, db.rows)

    async def test_driver_retry_uses_same_plan_ids_once(self):
        data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data); db.retry = True
        await hlc._run_initial_transaction(db, plan=plan)
        self.assertEqual(len(db.rows["horse_transfers"]), 1)
        self.assertEqual(len(db.rows["horse_lifecycle_events"]), 1)
        self.assertEqual(db.rows["horse_transfers"][0]["id"], plan.document()["transfer_id"])

    async def test_lost_commit_ack_remains_unknown_even_when_rows_exist(self):
        data = inputs(); db = Store(data); db.unknown_commit = True
        with self.assertRaises(hlc.OwnershipOutcomeUnknown):
            await hlc._run_initial_transaction(db, plan=hlc.compile_ownership_plan(**data))
        self.assertEqual(len(db.rows["horse_transfers"]), 1)
        self.assertFalse(db.committed)

    async def test_unacknowledged_write_never_reports_committed(self):
        data = inputs(); db = Store(data); db.ack = False
        with self.assertRaises(hlc.OwnershipOutcomeUnknown):
            await hlc._run_initial_transaction(db, plan=hlc.compile_ownership_plan(**data))
        self.assertFalse(db.committed)

    async def test_inactive_or_missing_session_is_refused(self):
        data = inputs(); db = Store(data); plan = hlc.compile_ownership_plan(**data)
        for session in [None, SimpleNamespace(in_transaction=False)]:
            with self.assertRaisesRegex(hlc.OwnershipHeld, "explicit_session_required"):
                await hlc._apply_plan_in_session(db, session=session, plan=plan)
        self.assertFalse(db.calls)

    async def test_public_integration_and_receipt_entry_touch_nothing(self):
        class UnavailableDB:
            def __getattr__(self, name):
                raise AssertionError("unbound entry touched database")
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc.complete_ownership_effect(UnavailableDB(), user={"authorized": True},
                                               operation={}, data={})
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc.read_ownership_effect(UnavailableDB(), {"authorized": True}, {},
                                           expected_fingerprint="f" * 64)

    async def test_actual_object_id_preserved_in_cas(self):
        key = ObjectId("0123456789abcdef01234567")
        data = inputs(physical_id=key); db = Store(data)
        await hlc._apply_plan_in_session(db, session=db.session, plan=hlc.compile_ownership_plan(**data))
        self.assertEqual(db.rows["horses"][0]["_id"], key)

    async def test_returned_scalar_to_array_or_number_type_drift_is_held(self):
        # A deliberately loose source double models the dangerous field-query
        # match; the kernel must compare the actual typed returned preimage.
        for field, changed in [("owner_id", ["A"]), ("ownership_effect_epoch", 3.0)]:
            data = inputs(); plan = hlc.compile_ownership_plan(**data); db = Store(data)
            db.rows["horses"][0][field] = changed
            async def loose_find(collection, query, *, session):
                collection.record("find", session)
                return copy.deepcopy(collection.db.rows[collection.name][0])
            with self.subTest(field=field), patch.object(Collection, "find_one", loose_find):
                with self.assertRaises(hlc.OwnershipHeld):
                    await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
                self.assertFalse(any(verb != "find" for _, verb, _ in db.calls))

    async def test_bson_long_epoch_preserves_typed_preimage(self):
        data = inputs(); data["horse"]["ownership_effect_epoch"] = Int64(3)
        plan = hlc.compile_ownership_plan(**data); db = Store(data)
        self.assertEqual(plan.document()["horse"]["fields"]["ownership_effect_epoch"]["bson_type"], "long")
        await hlc._apply_plan_in_session(db, session=db.session, plan=plan)
        self.assertEqual(db.rows["horses"][0]["ownership_effect_epoch"], 4)


class OwnershipPlanTests(unittest.TestCase):
    def test_plan_is_detached_from_mutable_input_and_has_stable_ids(self):
        data = inputs(); plan = hlc.compile_ownership_plan(**data)
        data["horse"]["owner_user_ids"].append("C")
        self.assertEqual(plan, hlc.compile_ownership_plan(**inputs()))
        copy_of_plan = plan.document(); copy_of_plan["horse_after"]["owner_id"] = "C"
        self.assertEqual(plan.document()["horse_after"]["owner_id"], "B")

    def test_tampered_rehashed_postimage_is_not_a_write_plan(self):
        plan = hlc.compile_ownership_plan(**inputs()); doc = plan.document()
        doc["horse_after"]["owner_id"] = "intruder"
        text = json.dumps(doc, sort_keys=True, separators=(",", ":"))
        forged = hlc.OwnershipWritePlan(text, hashlib.sha256(text.encode()).hexdigest())
        with self.assertRaises(hlc.OwnershipHeld):
            hlc._validated_plan(forged)

    def test_coowner_and_stale_alias_are_not_erased_by_planning(self):
        for field, value in [("secondary_owner_ids", ["C"]), ("owner_user_id", "C")]:
            data = inputs(); data["horse"][field] = value; before = copy.deepcopy(data)
            with self.subTest(field=field), self.assertRaises(hlc.OwnershipHeld):
                hlc.compile_ownership_plan(**data)
            self.assertEqual(data, before)

    def test_epoch_type_overflow_and_context_identity_are_checked(self):
        for epoch in [True, -1, 2**63-1, "3"]:
            data = inputs(); data["horse"]["ownership_effect_epoch"] = epoch
            with self.subTest(epoch=epoch), self.assertRaises(hlc.OwnershipHeld):
                hlc.compile_ownership_plan(**data)
        data = inputs(); data["context"]["subject_id"] = "other"
        with self.assertRaises(hlc.OwnershipHeld):
            hlc.compile_ownership_plan(**data)
        data = inputs(); data["receipt_key"]["actor_id"] = "changed"
        with self.assertRaises(hlc.OwnershipHeld):
            hlc.compile_ownership_plan(**data)

    def test_legacy_missing_source_witness_and_cross_barn_stay_held(self):
        for change in ["witness", "barn", "approval"]:
            data = inputs("accept")
            if change == "witness": del data["transfer"]["ownership_source_witness"]
            elif change == "barn": data["transfer"]["destination_barn_id"] = "destination"
            else: data["transfer"]["requires_barn_approval"] = True
            with self.subTest(change=change), self.assertRaises(hlc.OwnershipHeld):
                hlc.compile_ownership_plan(**data)

    def test_snapshot_budget_and_nonfinite_data_are_rejected(self):
        for snapshot in [{"large": "x" * 65536}, {"value": float("nan")}]:
            data = inputs("accept"); data["archive_snapshot"] = snapshot
            with self.assertRaises(hlc.OwnershipHeld):
                hlc.compile_ownership_plan(**data)

    def test_malformed_envelopes_are_holds_not_incidental_type_errors(self):
        for change in ["horse", "action", "categories"]:
            data = inputs("accept")
            if change == "horse": data["horse"] = []
            elif change == "action": data["receipt_key"]["action"] = []
            else: data["transfer"]["categories"] = [{}]
            with self.subTest(change=change), self.assertRaises(hlc.OwnershipHeld):
                hlc.compile_ownership_plan(**data)


class ReceiptRows:
    """Fixed in-memory claim store, with no domain/identity authority fixture."""
    def __init__(self, operation, plan=None):
        self.row = {**copy.deepcopy(operation["receipt_key"]),
                    **{k: copy.deepcopy(v) for k, v in operation.items() if k != "receipt_key"},
                    "state": "pending"}
        if plan:
            self.row.update(operation_plan=plan.document(), operation_plan_digest=plan.digest)
        self.calls = []
        self.ack = True

    def __getitem__(self, name):
        assert name == "registered_editor_command_receipts"
        return self

    async def find_one(self, query, *, session=None):
        self.calls.append(("find", session))
        if self.row is None:
            return None
        for key, expected in query.items():
            if type(expected) is dict and set(expected) == {"$exists"}:
                if (key in self.row) != expected["$exists"]:
                    return None
            elif self.row.get(key) != expected:
                return None
        return copy.deepcopy(self.row)

    async def update_one(self, query, change, *, session=None):
        self.calls.append(("update", session))
        found = await self.find_one(query, session=session)
        if found:
            self.row.update(copy.deepcopy(change["$set"]))
        return SimpleNamespace(acknowledged=self.ack, matched_count=int(bool(found)))

    async def insert_one(self, *args, **kwargs):
        raise AssertionError("Held integration must never acquire a new claim")


class OwnershipSharedInterfaceTests(unittest.IsolatedAsyncioTestCase):
    """Real composed P0 code; domain policy stays closed, no app/service runs.

    Run against G3's actual shared postimage. The old base intentionally has no
    domain_receipt_locator, and must not receive a permissive compatibility stub.
    """
    def setUp(self):
        from core import editor_commands
        self.commands = editor_commands
        # Accessing the actual symbol makes an uncomposed dependency explicit.
        self.commands.domain_receipt_locator
        self.network = patch("socket.socket.connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def operation(self, action="complete"):
        data = inputs(action)
        return {key: copy.deepcopy(data[key]) for key in (
            "receipt_key", "fingerprint", "context", "base_version")}

    async def test_both_plans_freeze_against_actual_original_p0_claim(self):
        for action in ("accept", "complete"):
            with self.subTest(action=action):
                operation = self.operation(action)
                plan = hlc.compile_ownership_plan(**inputs(action))
                db = ReceiptRows(operation)
                frozen = await hlc._freeze_ownership_operation(db, operation=operation, plan=plan)
                self.assertEqual(frozen, plan)
                self.assertEqual(db.row["operation_plan_digest"], plan.digest)
                self.assertTrue(all(session is None for _, session in db.calls))

    async def test_existing_different_plan_never_replaced(self):
        operation = self.operation()
        plan = hlc.compile_ownership_plan(**inputs())
        changed = inputs(); changed["reason"] = "other original intent"
        other = hlc.compile_ownership_plan(**changed)
        db = ReceiptRows(operation, other)
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            await hlc._freeze_ownership_operation(db, operation=operation, plan=plan)
        self.assertEqual(db.row["operation_plan"], other.document())
        self.assertFalse(any(verb == "update" for verb, _ in db.calls))

    async def test_unacknowledged_freeze_holds_even_if_plan_landed(self):
        db = ReceiptRows(self.operation()); db.ack = False
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            await hlc._freeze_ownership_operation(db, operation=self.operation(),
                                                  plan=hlc.compile_ownership_plan(**inputs()))
        self.assertIn("operation_plan", db.row)

    async def test_same_session_descriptor_read_ignores_completed_cache(self):
        for action in ("accept", "complete"):
            operation = self.operation(action); plan = hlc.compile_ownership_plan(**inputs(action))
            db = ReceiptRows(operation, plan)
            db.row.update(state="completed", result={"private": "never read"})
            session = SimpleNamespace(in_transaction=True)
            evidence = await hlc._read_ownership_operation(
                db, locator=operation["receipt_key"], session=session,
                expected_fingerprint=operation["fingerprint"])
            self.assertEqual(evidence.plan, plan)
            self.assertEqual(evidence.receipt_state, "completed")
            self.assertNotIn("result", evidence.scope_json)
            self.assertTrue(all(seen is session for _, seen in db.calls))

    async def test_missing_or_changed_operation_is_not_no_effect(self):
        from fastapi import HTTPException
        for mode in ("absent", "fingerprint", "plan", "digest"):
            operation = self.operation(); plan = hlc.compile_ownership_plan(**inputs())
            db = ReceiptRows(operation, plan)
            if mode == "absent": db.row = None
            elif mode == "fingerprint": db.row["fingerprint"] = "e" * 64
            elif mode == "plan": db.row.pop("operation_plan")
            else: db.row["operation_plan_digest"] = "e" * 64
            with self.subTest(mode=mode), self.assertRaises((HTTPException, hlc.OwnershipHeld)):
                await hlc._read_ownership_operation(db, locator=operation["receipt_key"],
                    session=SimpleNamespace(in_transaction=True), expected_fingerprint=operation["fingerprint"])

    async def test_descriptor_read_requires_active_session_before_db(self):
        db = ReceiptRows(self.operation())
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc._read_ownership_operation(db, locator=self.operation()["receipt_key"], session=None)
        self.assertFalse(db.calls)

    async def test_closed_domain_receipt_projection_matches_real_care_envelope(self):
        for action in ("accept", "complete"):
            operation = self.operation(action); plan = hlc.compile_ownership_plan(**inputs(action))
            evidence = hlc._OwnershipOperationEvidence(hlc._json(operation), "pending", plan)
            proof = hlc._proof(plan.document(), plan.digest)
            internal = hlc._ownership_receipt_envelope(evidence, domain_proof=proof)
            public = self.commands._domain_response(internal, operation["receipt_key"],
                                                     operation["fingerprint"], operation)
            self.assertEqual(public, {"state": "completed", "result": {
                "operation_id": operation["receipt_key"]["_id"], "proof_id": plan.document()["proof_id"],
                "effect": "ownership", "effect_state": "committed"}})
            self.assertEqual(set(public["result"]), {"operation_id", "proof_id", "effect", "effect_state"})
            self.assertNotIn("context", public)
            self.assertNotIn("horse_before", public["result"])

    async def test_missing_proof_and_wrong_winner_never_complete_from_cache(self):
        operation = self.operation(); plan = hlc.compile_ownership_plan(**inputs())
        evidence = hlc._OwnershipOperationEvidence(hlc._json(operation), "completed", plan)
        self.assertEqual(hlc._ownership_receipt_envelope(evidence, domain_proof=None),
                         {"operation": operation, "response": {"state": "unknown"}})
        for value in [hlc._CommittedEffect(plan.document()["receipt_id"], plan.document()["proof_id"]),
                      {**hlc._proof(plan.document(), plan.digest), "operation_id": "different-winner"},
                      {**hlc._proof(plan.document(), plan.digest), "private_extra": "must not escape"}]:
            with self.assertRaises(hlc.OwnershipHeld):
                hlc._ownership_receipt_envelope(evidence, domain_proof=value)

    async def test_command_operation_preserves_original_raw_scope_and_is_detached(self):
        from fastapi import Request
        request = Request({"type": "http", "headers": []})
        operation = self.operation()
        setattr(request.state, "_registered_editor_domain_operation", operation)
        got = hlc.ownership_command_operation(request, action="complete", context=operation["context"],
            base_version=operation["base_version"], request_id=operation["receipt_key"]["request_id"])
        self.assertEqual(got, operation)
        got["receipt_key"]["barn_id"] = "other"
        self.assertEqual(operation["receipt_key"]["barn_id"], "barn")
        with self.assertRaises(hlc.OwnershipHeld):
            hlc.ownership_command_operation(request, action="accept", context=operation["context"],
                base_version=operation["base_version"], request_id=operation["receipt_key"]["request_id"])

    async def test_both_unmounted_adapters_never_claim_or_disclose(self):
        from fastapi import APIRouter, HTTPException, Request, Response
        for action in ("accept", "complete"):
            operation = self.operation(action)
            user = {"id": operation["receipt_key"]["actor_id"], "barn_id": "barn"}
            for state in (None, "pending", "completed"):
                db = ReceiptRows(operation, hlc.compile_ownership_plan(**inputs(action)))
                if state is None: db.row = None
                else: db.row.update(state=state, result={"private": "must not release"})
                router = APIRouter()
                async def current_user():
                    raise AssertionError("No authentication runtime in direct endpoint test")
                hlc.register_ownership_editor(router, db=db, get_current_user=current_user, action=action)
                self.assertEqual(len(router.routes), 2)
                body = self.commands.DomainCommand.model_validate({
                    "request_id": operation["receipt_key"]["request_id"],
                    "original_scope": {"actor_id": user["id"], "barn_id": "barn"},
                    "context": {k: v for k, v in operation["context"].items() if k != "adapter"},
                    "base_version": operation["base_version"],
                    "data": {} if action == "accept" else {"to_owner_id": "B", "reason": "test"}})
                with self.subTest(action=action, state=state), self.assertRaises(HTTPException) as raised:
                    await router.routes[0].endpoint(body, Request({"type": "http", "headers": []}), Response(), user)
                self.assertEqual(raised.exception.status_code, 409)
                with self.assertRaises(HTTPException):
                    await router.routes[1].endpoint(operation["receipt_key"]["request_id"], Response(),
                        user["id"], "barn", {"id": "current-different-reader", "barn_id": "elsewhere"})
                self.assertFalse(any(verb == "update" for verb, _ in db.calls))

    async def test_router_level_mutation_dependencies_cannot_precede_receipt_read(self):
        from fastapi import APIRouter, Depends
        async def mutation_only(): raise AssertionError("must not run")
        with self.assertRaises(ValueError):
            hlc.register_ownership_editor(APIRouter(dependencies=[Depends(mutation_only)]),
                db=ReceiptRows(self.operation()), get_current_user=mutation_only, action="complete")


class OwnershipIdentityInterfaceTests(unittest.IsolatedAsyncioTestCase):
    """Actual Identity dataclasses and closed resolver; no readiness stand-in.

    The isolated runner excludes the real core.db at import using the retained
    fail-closed sentinel. No app/auth module or live store is needed or allowed.
    """
    def setUp(self):
        from core import recovery_care_editors as identity
        self.identity = identity

    def principal(self, logical_id, physical_id):
        from types import MappingProxyType
        identity = self.identity
        original = identity.PrincipalContext(logical_id, None, "barn", "owner", "barn", "owner")
        # Real containers, synthetic immutable facts only. _attempt is NOT an
        # actual resolver witness, and cannot pass revalidation/authorization.
        return identity.CanonicalPrincipal(original, physical_id, MappingProxyType({}),
            None, MappingProxyType({}), False, object())

    async def test_real_principal_types_keep_objectid_and_string_keys_distinct(self):
        physical = ObjectId("0123456789abcdef01234567")
        a = self.principal("A", physical); b = self.principal("B", str(physical))
        projected_a = hlc.ownership_principal_evidence(a)
        projected_b = hlc.ownership_principal_evidence(b)
        self.assertIs(projected_a.principal, a)
        self.assertIsInstance(projected_a.physical_user_id, ObjectId)
        self.assertIsNot(projected_a.physical_user_id, a.physical_user_id)
        self.assertIsNot(projected_a.mapping_row()["_id"], projected_a.physical_user_id)
        self.assertIs(type(projected_b.physical_user_id), str)
        self.assertIsInstance(projected_a.mapping_row()["_id"], ObjectId)
        self.assertEqual(projected_a.mapping_row()["_id"], physical)
        self.assertIs(type(projected_b.mapping_row()["_id"]), str)
        self.assertEqual(projected_b.mapping_row()["_id"], str(physical))
        self.assertNotEqual(projected_a.mapping_row()["_id"], projected_b.mapping_row()["_id"])
        self.assertEqual(projected_a.mapping_row()["id"], "A")
        row = projected_a.mapping_row(); row["id"] = "other"
        self.assertEqual(projected_a.mapping_row()["id"], "A")

    async def test_maximum_string_physical_key_fits_pure_mapper_evidence(self):
        projected = hlc.ownership_principal_evidence(self.principal("A", "x" * 256))
        self.assertEqual(projected.physical_user_id, "x" * 256)
        self.assertLessEqual(len(projected.mapping_row()["_id"]), 256)
        witness = hlc.resolve_owner_witness({"id": "horse", "barn_id": "barn", "owner_id": "A"}, "barn", [], [projected.mapping_row()])
        self.assertEqual(witness.state, "candidate")
        self.assertEqual(witness.principal_id, "A")

    async def test_unadmitted_driver_key_type_stays_held_without_coercion(self):
        from bson.int64 import Int64
        for key in (3, Int64(3), b"physical", {"physical": "key"}):
            with self.subTest(key=key), self.assertRaises(hlc.OwnershipHeld):
                hlc.ownership_principal_evidence(self.principal("A", key))

    async def test_actor_projection_does_not_synthesize_other_owner(self):
        projected = hlc.ownership_principal_evidence(self.principal("manager", "physical-manager"))
        witness = hlc.resolve_owner_witness({"id": "horse", "barn_id": "barn", "owner_id": "A"}, "barn", [], [projected.mapping_row()])
        self.assertEqual(witness.state, "held")
        self.assertEqual(witness.reason, "unresolved_owner_reference")
        self.assertIsNone(witness.principal_id)

    async def test_plain_dict_is_not_a_canonical_principal(self):
        with self.assertRaises(hlc.OwnershipHeld):
            hlc.ownership_principal_evidence({"context": {"actor_id": "A"}, "physical_user_id": "physical"})

    async def test_real_resolver_stays_unbound_without_touching_database(self):
        from core.account_memberships import PrincipalStorageUnavailable
        class NoDatabase:
            def __getattr__(self, name): raise AssertionError("Identity readiness must fail before DB")
        original = self.principal("current-reader", "physical").context
        with self.assertRaises(PrincipalStorageUnavailable):
            await hlc._resolve_ownership_principal(NoDatabase(), original=original,
                                                  session=SimpleNamespace(in_transaction=True))
        with self.assertRaises(hlc.OwnershipHeld):
            await hlc._resolve_ownership_principal(NoDatabase(), original={"actor_id": "original-command-actor"},
                                                  session=SimpleNamespace(in_transaction=True))


_EVIDENCE_MISSING = object()


def _evidence_bson_type(value):
    """Finite query evaluator for this fixture; unsupported syntax must fail."""
    if value is _EVIDENCE_MISSING:
        return "missing"
    kinds = {str: "string", Int64: "long", int: "int", bool: "bool",
             dict: "object", list: "array", type(None): "null", ObjectId: "objectId"}
    if type(value) not in kinds:
        raise AssertionError("Unsupported synthetic BSON value")
    return kinds[type(value)]


def _evidence_expression(row, expression):
    if type(expression) is str and expression.startswith("$"):
        return row.get(expression[1:], _EVIDENCE_MISSING)
    if type(expression) is not dict:
        return expression
    if set(expression) == {"$type"}:
        return _evidence_bson_type(_evidence_expression(row, expression["$type"]))
    if set(expression) == {"$eq"}:
        left, right = expression["$eq"]
        return _evidence_expression(row, left) == _evidence_expression(row, right)
    if set(expression) == {"$and"}:
        return all(_evidence_expression(row, item) for item in expression["$and"])
    raise AssertionError("Unsupported synthetic query expression")


def _evidence_matches(row, query):
    for name, predicate in query.items():
        if name == "$and":
            if not all(_evidence_matches(row, item) for item in predicate):
                return False
        elif name == "$expr":
            if not _evidence_expression(row, predicate):
                return False
        elif name.startswith("$"):
            raise AssertionError("Unsupported synthetic query operator")
        elif type(predicate) is dict and any(key.startswith("$") for key in predicate):
            if not set(predicate) <= {"$exists", "$eq", "$type"}:
                raise AssertionError("Unsupported synthetic field predicate")
            if "$exists" in predicate and (name in row) is not predicate["$exists"]:
                return False
            if "$eq" in predicate and (name not in row or row[name] != predicate["$eq"]):
                return False
            if "$type" in predicate and _evidence_bson_type(row.get(name, _EVIDENCE_MISSING)) != predicate["$type"]:
                return False
        elif name not in row or row[name] != predicate:
            return False
    return True


class _EvidenceCursor:
    def __init__(self, collection, query, projection, session):
        self.collection, self.query = collection, copy.deepcopy(query)
        self.projection, self.session = copy.deepcopy(projection), session
        self.cap = None

    def limit(self, cap):
        if cap != 2:
            raise AssertionError("Only the real principal uniqueness probe is modeled")
        self.cap = cap
        return self

    async def to_list(self, *, length):
        if self.cap != 2 or length != 2 or any(value != 1 for value in self.projection.values()):
            raise AssertionError("Unexpected principal projection or cursor bound")
        collection = self.collection
        collection.db.record(collection.name, "find", self.session, self.query)
        found = [copy.deepcopy({key: row[key] for key in self.projection if key in row})
                 for row in collection.rows if _evidence_matches(row, self.query)][:length]
        collection.db.finish(collection.name, "find")
        return found


class _EvidenceCollection:
    def __init__(self, db, name, rows):
        self.db, self.name, self.rows = db, name, rows
        self.acknowledged = True
        self.match_writes = True
        self.modified_count = 1

    def find(self, query, projection, *, session):
        if self.name != "users":
            raise AssertionError("No domain enumeration is permitted")
        return _EvidenceCursor(self, query, projection, session)

    async def find_one(self, query, *, session):
        if self.name != "registered_editor_command_receipts":
            raise AssertionError("Only the existing shared claim may be read")
        self.db.record(self.name, "find", session, query)
        result = next((copy.deepcopy(row) for row in self.rows if _evidence_matches(row, query)), None)
        self.db.finish(self.name, "find")
        return result

    async def update_one(self, query, changes, *, session, upsert=False):
        if upsert is not False:
            raise AssertionError("Evidence must never insert a claim or principal")
        if self.name == "users":
            expected = {"$inc": {"_care_authority_guard_rev": Int64(1)}}
            if changes != expected or type(changes["$inc"]["_care_authority_guard_rev"]) is not Int64:
                raise AssertionError("Only the actual Identity witness counter may change")
        elif (set(changes) != {"$set"} or set(changes["$set"]) != {"_domain_guard_revision"}
              or type(changes["$set"]["_domain_guard_revision"]) is not Int64):
            raise AssertionError("No plan freeze, completion, receipt cache or domain effect is allowed")
        self.db.record(self.name, "update", session, query, changes)
        row = next((row for row in self.rows if _evidence_matches(row, query)), None)
        matched = int(row is not None and self.match_writes)
        if matched:
            if self.name == "users":
                row["_care_authority_guard_rev"] = Int64(row.get("_care_authority_guard_rev", 0) + 1)
            else:
                row.update(copy.deepcopy(changes["$set"]))
        result = SimpleNamespace(acknowledged=self.acknowledged, matched_count=matched,
                                 modified_count=self.modified_count if matched else 0)
        self.db.finish(self.name, "update")
        return result


class _EvidenceSession:
    def __init__(self, client):
        self.client, self.in_transaction, self.has_ended = client, True, False
        self.delegate = SimpleNamespace(_server_session=SimpleNamespace(transaction_id=7))


class _EvidenceView:
    def __init__(self, db, session):
        self._db, self._session = db, session
        self.active = True


class _EvidenceStore:
    """Synthetic fence acknowledgements only; no transaction/Mongo proof.

    Failed or cancelled calls deliberately retain any simulated counter write.
    These tests do not infer rollback or no-effect from an uncertain result.
    """
    def __init__(self, operation, plan, actor, barn):
        self.client = object()
        self.session = _EvidenceSession(self.client)
        self.events, self.after_event = [], None
        self.users = _EvidenceCollection(self, "users", [{
            "_id": "physical-" + actor, "id": actor, "barn_id": barn, "role": "horse_owner",
            "_care_authority_guard_rev": Int64(0)}])
        self.receipts = _EvidenceCollection(self, "registered_editor_command_receipts", [{
            **copy.deepcopy(operation["receipt_key"]),
            **{key: copy.deepcopy(value) for key, value in operation.items() if key != "receipt_key"},
            "state": "pending", "operation_plan": plan.document(),
            "operation_plan_digest": plan.digest, "_domain_guard_revision": Int64(0),
            "result": {"private": "synthetic cached acknowledgement must remain undisclosed"}}])

    def __getitem__(self, name):
        if name != "registered_editor_command_receipts":
            raise AssertionError("No domain proof read, effects, index or other collection access")
        return self.receipts

    def record(self, name, verb, session, query, changes=None):
        if (session is not self.session or session.client is not self.client
                or session.in_transaction is not True or session.has_ended is not False):
            raise AssertionError("Every access must use the exact active fixture session")
        self.events.append((name, verb, session, copy.deepcopy(query), copy.deepcopy(changes)))

    def finish(self, name, verb):
        if self.after_event is not None:
            self.after_event(name, verb)

    def count(self, name, verb):
        return sum(event[:2] == (name, verb) for event in self.events)


class OwnershipCurrentAttemptEvidenceTests(unittest.IsolatedAsyncioTestCase):
    """Actual 2654714 Identity/P0 APIs with scoped, synthetic storage bindings.

    No Care policy registration, production readiness, fresh-claim provenance,
    permission, completion or end-to-end acceptance is established here. The
    public HLC gates stay closed. The owning runner supplies composed modules;
    this file must not replace missing dependencies with permissive API stubs.
    """
    def setUp(self):
        from core import account_memberships, editor_commands, recovery_care_editors
        from fastapi import HTTPException
        self.memberships, self.commands, self.identity = account_memberships, editor_commands, recovery_care_editors
        self.HTTPException = HTTPException
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        # Evidence preparation may read the frozen plan, never freeze it or
        # run a transaction, effect kernel or acknowledgement projection.
        for name in ("_freeze_ownership_operation", "_apply_plan_in_session",
                     "_run_initial_transaction", "_ownership_receipt_envelope"):
            self.enterContext(patch.object(hlc, name, side_effect=AssertionError("evidence-only boundary")))

    def fixture(self, action="complete", *, reader=False):
        from types import MappingProxyType
        data = inputs(action)
        operation = {key: copy.deepcopy(data[key]) for key in (
            "receipt_key", "fingerprint", "context", "base_version")}
        plan = hlc.compile_ownership_plan(**data)
        actor = "current-reader" if reader else operation["receipt_key"]["actor_id"]
        barn = "reader-barn" if reader else operation["receipt_key"]["barn_id"]
        db = _EvidenceStore(operation, plan, actor, barn)
        view = _EvidenceView(db, db.session)
        context = self.identity.PrincipalContext(actor, None, barn, "horse_owner", barn, "horse_owner")
        user = {"id": actor, "home_barn_id": barn, "home_role": "horse_owner",
                "barn_id": barn, "role": "horse_owner"}
        readiness = self.memberships._PrincipalReadiness(
            db, self.memberships.PRINCIPAL_STORAGE_VERSION,
            "SYNTHETIC identity shape", "SYNTHETIC unique-key evidence", "SYNTHETIC driver evidence")
        self.enterContext(patch.object(self.memberships, "_PRINCIPAL_BINDINGS", MappingProxyType({
            self.memberships.PRINCIPAL_STORAGE_VERSION: readiness})))

        def attempt_id(candidate_db, session, candidate_view):
            if (candidate_db is not db or session is not db.session or candidate_view is not view
                    or view.active is not True):
                raise RuntimeError("Synthetic view is not active in its original attempt")
            number = session.delegate._server_session.transaction_id
            if type(number) is not int or number < 0:
                raise RuntimeError("Synthetic native transaction is invalid")
            return ("synthetic-attempt-" + str(number)).encode("ascii")

        guard_binding = self.commands._DomainGuardBinding(
            db=db, session_type=_EvidenceSession, attempt_id=attempt_id,
            contracts={name: digest("SYNTHETIC " + name) for name in self.commands._DOMAIN_GUARD_CONTRACTS})
        self.enterContext(patch.object(self.commands, "_DOMAIN_GUARD_BINDINGS", (guard_binding,)))
        return SimpleNamespace(db=db, session=db.session, view=view, context=context, user=user,
                               operation=operation, plan=plan, data=data)

    async def action_evidence(self, fixture):
        return await hlc._prepare_ownership_action_evidence(
            fixture.db, authenticated_user=fixture.user, operation=fixture.operation,
            plan=fixture.plan, session=fixture.session, view=fixture.view)

    async def reader_evidence(self, fixture):
        return await hlc._prepare_ownership_reader_evidence(
            fixture.db, authenticated_user=fixture.user, locator=fixture.operation["receipt_key"],
            expected_fingerprint=fixture.operation["fingerprint"], session=fixture.session, view=fixture.view)

    async def revalidate(self, fixture, evidence, *, purpose=None, **changes):
        args = {"evidence": evidence, "purpose": purpose or evidence.purpose,
                "session": fixture.session, "view": fixture.view, **changes}
        return await hlc._revalidate_ownership_attempt(fixture.db, **args)

    def require_evaluation(self, fixture, handle):
        return self.identity.require_principal_evaluation(
            handle, db=fixture.db, view=fixture.view, session=fixture.session,
            actor_id=fixture.user["id"], barn_id=fixture.user["barn_id"])

    def handles_for_view(self, fixture):
        # Observe actual minted handles solely to check failure cleanup. Never
        # insert, replace or emulate an Identity registry entry.
        return [handle for handle, record in self.identity._PRINCIPAL_EVALUATIONS.items()
                if record.view is fixture.view]

    def assert_only_fences(self, fixture):
        self.assertEqual(fixture.db.receipts.rows[0]["operation_plan"], fixture.plan.document())
        self.assertEqual(fixture.db.receipts.rows[0]["operation_plan_digest"], fixture.plan.digest)
        self.assertEqual(fixture.db.receipts.rows[0]["result"], {
            "private": "synthetic cached acknowledgement must remain undisclosed"})
        self.assertTrue(all(event[2] is fixture.session for event in fixture.db.events))
        for name, verb, _, _, changes in fixture.db.events:
            if verb == "update":
                field = "_care_authority_guard_rev" if name == "users" else "_domain_guard_revision"
                self.assertEqual(set(next(iter(changes.values()))), {field})

    async def test_both_actions_preserve_original_scope_and_plan_in_one_attempt(self):
        for action in ("accept", "complete"):
            with self.subTest(action=action):
                fixture = self.fixture(action)
                evidence = await self.action_evidence(fixture)
                self.assertEqual(evidence.purpose, "action")
                self.assertIs(type(evidence.principal), self.identity.CanonicalPrincipal)
                self.assertEqual(evidence.principal.context, fixture.context)
                self.assertIs(self.require_evaluation(fixture, evidence.principal_evaluation), evidence.principal)
                self.assertEqual(json.loads(evidence.operation.scope_json), fixture.operation)
                self.assertEqual(evidence.operation.plan, fixture.plan)
                self.assertEqual(evidence.operation.receipt_state, "pending")
                self.assertEqual(fixture.db.count("users", "update"), 1)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 1)
                self.assertIsNone(await self.revalidate(fixture, evidence))
                self.assertEqual(fixture.db.count("users", "update"), 2)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 1)
                self.assert_only_fences(fixture)

    async def test_independent_current_reader_keeps_original_actor_barn_and_cached_result_private(self):
        for action in ("accept", "complete"):
            for state in ("pending", "completed"):
                with self.subTest(action=action, state=state):
                    fixture = self.fixture(action, reader=True)
                    fixture.db.receipts.rows[0]["state"] = state
                    evidence = await self.reader_evidence(fixture)
                    self.assertEqual(evidence.purpose, "proof_read")
                    self.assertEqual(evidence.principal.context.actor_id, "current-reader")
                    self.assertEqual(evidence.principal.context.barn_id, "reader-barn")
                    self.assertNotEqual(fixture.context.actor_id, fixture.operation["receipt_key"]["actor_id"])
                    self.assertNotEqual(fixture.context.barn_id, fixture.operation["receipt_key"]["barn_id"])
                    self.assertEqual(json.loads(evidence.operation.scope_json), fixture.operation)
                    self.assertEqual(evidence.operation.receipt_state, state)
                    self.assertNotIn("result", evidence.operation.scope_json)
                    self.assertFalse(hasattr(evidence, "result"))
                    self.assertIsNone(await self.revalidate(fixture, evidence))
                    self.assert_only_fences(fixture)

    async def test_action_actor_or_effective_barn_mismatch_holds_before_database_access(self):
        for field, value in (("actor_id", "other-actor"), ("barn_id", "other-barn")):
            with self.subTest(field=field):
                fixture = self.fixture()
                if field == "actor_id":
                    fixture.user["id"] = value
                else:
                    fixture.user.update(home_barn_id=value, barn_id=value)
                with self.assertRaisesRegex(hlc.OwnershipHeld, "action_principal_scope_changed"):
                    await self.action_evidence(fixture)
                self.assertEqual(fixture.db.events, [])

    async def test_action_requires_pending_claim_but_pending_is_not_fresh_claim_proof(self):
        for action in ("accept", "complete"):
            with self.subTest(action=action):
                fixture = self.fixture(action)
                fixture.db.receipts.rows[0]["state"] = "completed"
                with self.assertRaisesRegex(hlc.OwnershipHeld, "action_claim_not_pending"):
                    await self.action_evidence(fixture)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 0)
                self.assert_only_fences(fixture)

    async def test_reader_retag_cannot_bypass_action_principal_or_pending_checks(self):
        from dataclasses import replace
        for independent in (True, False):
            with self.subTest(independent_reader=independent):
                fixture = self.fixture(reader=independent)
                if not independent:
                    fixture.db.receipts.rows[0]["state"] = "completed"
                evidence = await self.reader_evidence(fixture)
                before = len(fixture.db.events)
                reason = "action_principal_scope_changed" if independent else "action_claim_not_pending"
                with self.assertRaisesRegex(hlc.OwnershipHeld, reason):
                    await self.revalidate(fixture, replace(evidence, purpose="action"))
                self.assertEqual(len(fixture.db.events), before)

    async def test_revalidation_rejects_other_database_session_view_and_attempt_before_access(self):
        for mode in ("database", "session", "view", "ended_view", "retry", "ended_session", "client"):
            with self.subTest(mode=mode):
                fixture = self.fixture()
                evidence = await self.action_evidence(fixture)
                before = len(fixture.db.events)
                target_db, session, view = fixture.db, fixture.session, fixture.view
                if mode == "database": target_db = SimpleNamespace(client=fixture.db.client)
                elif mode == "session": session = _EvidenceSession(fixture.db.client)
                elif mode == "view": view = _EvidenceView(fixture.db, fixture.session)
                elif mode == "ended_view": fixture.view.active = False
                elif mode == "retry": fixture.session.delegate._server_session.transaction_id += 1
                elif mode == "ended_session": fixture.session.has_ended = True
                else: fixture.db.client = object()
                with self.assertRaises(self.HTTPException) as held:
                    await hlc._revalidate_ownership_attempt(
                        target_db, evidence=evidence, purpose="action", session=session, view=view)
                self.assertEqual(held.exception.status_code, 409)
                self.assertEqual(len(fixture.db.events), before)

    async def test_guard_is_rechecked_after_awaited_principal_revalidation(self):
        fixture = self.fixture()
        evidence = await self.action_evidence(fixture)
        def end_view_after_principal_guard(name, verb):
            if (name, verb) == ("users", "update"):
                fixture.view.active = False
        fixture.db.after_event = end_view_after_principal_guard
        with self.assertRaises(self.HTTPException) as held:
            await self.revalidate(fixture, evidence)
        self.assertEqual(held.exception.status_code, 409)
        self.assertEqual(fixture.db.count("users", "update"), 2)
        with self.assertRaises(self.identity.CareAuthorityUnavailable):
            self.require_evaluation(fixture, evidence.principal_evaluation)
        self.assert_only_fences(fixture)

    async def test_principal_fact_physical_key_and_role_changes_hold_on_revalidation(self):
        for field, value in (("disabled", True), ("_id", "replacement-physical-user"), ("role", "trainer")):
            with self.subTest(field=field):
                fixture = self.fixture()
                evidence = await self.action_evidence(fixture)
                fixture.db.users.rows[0][field] = value
                with self.assertRaises(self.identity.CareAuthorityUnavailable):
                    await self.revalidate(fixture, evidence)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 1)
                self.assert_only_fences(fixture)

    async def test_changed_frozen_winner_between_descriptor_and_guard_holds_without_repair(self):
        for reader in (False, True):
            with self.subTest(reader=reader):
                fixture = self.fixture(reader=reader)
                changed = copy.deepcopy(fixture.data)
                changed["reason"] = "different stored winner"
                other = hlc.compile_ownership_plan(**changed)
                def replace_after_descriptor(name, verb):
                    if ((name, verb) == ("registered_editor_command_receipts", "find")
                            and fixture.db.count(name, verb) == 2):
                        fixture.db.receipts.rows[0].update(
                            operation_plan=other.document(), operation_plan_digest=other.digest)
                fixture.db.after_event = replace_after_descriptor
                with self.assertRaises(self.HTTPException) as held:
                    await (self.reader_evidence(fixture) if reader else self.action_evidence(fixture))
                self.assertEqual(held.exception.status_code, 409)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 0)
                self.assertEqual(fixture.db.receipts.rows[0]["operation_plan_digest"], other.digest)

    async def test_missing_malformed_and_exhausted_claim_revisions_are_never_initialized(self):
        for revision in (_EVIDENCE_MISSING, None, 0, False, "0", Int64(-1), Int64(2**63 - 1)):
            with self.subTest(revision=revision):
                fixture = self.fixture()
                row = fixture.db.receipts.rows[0]
                if revision is _EVIDENCE_MISSING:
                    del row["_domain_guard_revision"]
                else:
                    row["_domain_guard_revision"] = revision
                with self.assertRaises(self.HTTPException) as held:
                    await self.action_evidence(fixture)
                self.assertEqual(held.exception.status_code, 409)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 0)
                self.assert_only_fences(fixture)

    async def test_unacknowledged_or_conflicting_claim_cas_is_not_success_or_no_effect(self):
        for mode in ("unacknowledged", "unmatched", "unmodified"):
            with self.subTest(mode=mode):
                fixture = self.fixture()
                if mode == "unacknowledged": fixture.db.receipts.acknowledged = False
                elif mode == "unmatched": fixture.db.receipts.match_writes = False
                else: fixture.db.receipts.modified_count = 0
                with self.assertRaises(self.HTTPException) as held:
                    await self.action_evidence(fixture)
                self.assertEqual(held.exception.status_code, 409)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 1)
                # In the unacknowledged case the synthetic write landed. No
                # successful witness, rollback or completion may be inferred.
                self.assertEqual(fixture.db.receipts.rows[0]["_domain_guard_revision"],
                                 Int64(0 if mode == "unmatched" else 1))
                self.assert_only_fences(fixture)

    async def test_claim_guard_rechecks_attempt_after_awaited_cas(self):
        fixture = self.fixture()
        def retry_after_cas(name, verb):
            if (name, verb) == ("registered_editor_command_receipts", "update"):
                fixture.session.delegate._server_session.transaction_id += 1
        fixture.db.after_event = retry_after_cas
        with self.assertRaises(self.HTTPException) as held:
            await self.action_evidence(fixture)
        self.assertEqual(held.exception.status_code, 409)
        self.assertEqual(fixture.db.receipts.rows[0]["_domain_guard_revision"], Int64(1))
        self.assert_only_fences(fixture)

    async def test_missing_identity_or_claim_binding_stays_closed(self):
        from types import MappingProxyType
        for missing in ("identity", "claim"):
            with self.subTest(missing=missing):
                fixture = self.fixture()
                if missing == "identity":
                    with patch.object(self.memberships, "_PRINCIPAL_BINDINGS", MappingProxyType({})):
                        with self.assertRaises(self.memberships.PrincipalStorageUnavailable):
                            await self.action_evidence(fixture)
                    self.assertEqual(fixture.db.events, [])
                else:
                    with patch.object(self.commands, "_DOMAIN_GUARD_BINDINGS", ()):
                        with self.assertRaises(self.HTTPException):
                            await self.action_evidence(fixture)
                    self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 0)

    async def test_cancellation_during_fence_await_propagates_without_effect_or_receipt(self):
        import asyncio
        for collection in ("users", "registered_editor_command_receipts"):
            with self.subTest(collection=collection):
                fixture = self.fixture()
                def cancel_after_write(name, verb):
                    if (name, verb) == (collection, "update"):
                        raise asyncio.CancelledError()
                fixture.db.after_event = cancel_after_write
                with self.assertRaises(asyncio.CancelledError):
                    await self.action_evidence(fixture)
                counter = "_care_authority_guard_rev" if collection == "users" else "_domain_guard_revision"
                rows = fixture.db.users.rows if collection == "users" else fixture.db.receipts.rows
                self.assertEqual(rows[0][counter], Int64(1))
                self.assertEqual(self.handles_for_view(fixture), [])
                self.assertNotIn(id(fixture.view), self.identity._PRINCIPAL_PREPARATIONS)
                self.assert_only_fences(fixture)

    async def test_missing_or_changed_original_scope_holds_without_freeze_or_effect(self):
        for mode in ("missing", "fingerprint", "context", "base_version"):
            with self.subTest(mode=mode):
                fixture = self.fixture()
                if mode == "missing": fixture.db.receipts.rows.clear()
                elif mode == "context": fixture.db.receipts.rows[0]["context"]["subject_id"] = "other-horse"
                else: fixture.db.receipts.rows[0][mode] = "a" * 64
                with self.assertRaises((self.HTTPException, hlc.OwnershipHeld)):
                    await self.action_evidence(fixture)
                self.assertEqual(fixture.db.count("registered_editor_command_receipts", "update"), 0)

    async def test_invalid_evidence_or_purpose_holds_before_access(self):
        fixture = self.fixture()
        evidence = await self.action_evidence(fixture)
        before = len(fixture.db.events)
        for value, purpose in (({}, "action"), (evidence, "proof_read"), (evidence, "allow")):
            with self.subTest(purpose=purpose), self.assertRaises(hlc.OwnershipHeld):
                await hlc._revalidate_ownership_attempt(
                    fixture.db, evidence=value, purpose=purpose, session=fixture.session, view=fixture.view)
        self.assertEqual(len(fixture.db.events), before)

    async def test_public_completion_and_read_stay_closed_even_after_synthetic_evidence(self):
        for action in ("accept", "complete"):
            with self.subTest(action=action):
                fixture = self.fixture(action)
                await self.action_evidence(fixture)
                await self.reader_evidence(fixture)
                before = len(fixture.db.events)
                with self.assertRaisesRegex(hlc.OwnershipHeld, "ownership_action_read_and_writer_contracts_unbound"):
                    await hlc.complete_ownership_effect(
                        fixture.db, user={"id": fixture.context.actor_id},
                        operation=fixture.operation, data=fixture.data)
                with self.assertRaisesRegex(hlc.OwnershipHeld, "ownership_action_read_and_writer_contracts_unbound"):
                    await hlc.read_ownership_effect(
                        fixture.db, {"id": fixture.context.actor_id}, fixture.operation["receipt_key"],
                        expected_fingerprint=fixture.operation["fingerprint"])
                self.assertEqual(len(fixture.db.events), before)
                self.assert_only_fences(fixture)

    async def test_authenticated_user_projection_never_falls_back_to_original_home_selectors(self):
        for missing in ("home_barn_id", "home_role"):
            with self.subTest(missing=missing):
                fixture = self.fixture(reader=True)
                del fixture.user[missing]
                # A lookup selector cannot fill an absent current server fact.
                fixture.user["original_scope"] = copy.deepcopy(fixture.operation["receipt_key"])
                with self.assertRaises(self.identity.CareAuthorityUnavailable):
                    await self.reader_evidence(fixture)
                self.assertEqual(fixture.db.events, [])
                self.assertEqual(self.handles_for_view(fixture), [])

    async def test_reader_handle_binds_authenticated_current_user_despite_original_selectors(self):
        fixture = self.fixture(reader=True)
        fixture.user.update(actor_id=fixture.operation["receipt_key"]["actor_id"],
                            original_scope=copy.deepcopy(fixture.operation["receipt_key"]))
        evidence = await self.reader_evidence(fixture)
        principal = self.require_evaluation(fixture, evidence.principal_evaluation)
        self.assertIs(principal, evidence.principal)
        self.assertEqual(principal.context, fixture.context)
        self.assertEqual(principal.context.actor_id, "current-reader")
        self.assertEqual(principal.context.barn_id, "reader-barn")
        self.assertEqual(json.loads(evidence.operation.scope_json), fixture.operation)
        self.assert_only_fences(fixture)

    async def test_new_preparation_supersedes_old_handle_without_replacing_it_during_revalidation(self):
        fixture = self.fixture()
        previous = await self.action_evidence(fixture)
        current = await self.action_evidence(fixture)
        self.assertIsNot(previous.principal_evaluation, current.principal_evaluation)
        before = len(fixture.db.events)
        with self.assertRaises(self.identity.CareAuthorityUnavailable):
            await self.revalidate(fixture, previous)
        self.assertEqual(len(fixture.db.events), before)
        # Cleanup of stale evidence must not discard the replacement handle.
        self.assertIs(self.require_evaluation(fixture, current.principal_evaluation), current.principal)
        handle = current.principal_evaluation
        self.assertIsNone(await self.revalidate(fixture, current))
        self.assertIs(current.principal_evaluation, handle)
        self.assertIs(self.require_evaluation(fixture, handle), current.principal)
        self.assertEqual(self.handles_for_view(fixture), [handle])
        self.assert_only_fences(fixture)

    async def test_discard_is_idempotent_local_cleanup_and_never_a_storage_rollback(self):
        fixture = self.fixture()
        evidence = await self.action_evidence(fixture)
        before = len(fixture.db.events)
        self.assertIsNone(hlc._discard_ownership_attempt(evidence))
        self.assertIsNone(hlc._discard_ownership_attempt(evidence))
        with self.assertRaises(self.identity.CareAuthorityUnavailable):
            await self.revalidate(fixture, evidence)
        with self.assertRaises(hlc.OwnershipHeld):
            hlc._discard_ownership_attempt({"principal_evaluation": evidence.principal_evaluation})
        self.assertEqual(len(fixture.db.events), before)
        self.assertEqual(self.handles_for_view(fixture), [])
        self.assertEqual(fixture.db.users.rows[0]["_care_authority_guard_rev"], Int64(1))
        self.assertEqual(fixture.db.receipts.rows[0]["_domain_guard_revision"], Int64(1))
        self.assert_only_fences(fixture)

    async def test_unminted_handle_and_structurally_equal_replacement_principal_cannot_be_consumed(self):
        from dataclasses import replace
        for mode in ("unminted_handle", "replacement_principal"):
            with self.subTest(mode=mode):
                fixture = self.fixture()
                evidence = await self.action_evidence(fixture)
                if mode == "unminted_handle":
                    # Deliberately unregistered, never a synthetic positive
                    # handle. Actual Identity require must reject it.
                    forged = object.__new__(self.identity.PrincipalEvaluation)
                    altered = replace(evidence, principal_evaluation=forged)
                    error = self.identity.CareAuthorityUnavailable
                else:
                    replacement = replace(evidence.principal)
                    self.assertIsNot(replacement, evidence.principal)
                    altered = replace(evidence, principal=replacement)
                    error = hlc.OwnershipHeld
                before = len(fixture.db.events)
                with self.assertRaises(error):
                    await self.revalidate(fixture, altered)
                self.assertEqual(len(fixture.db.events), before)
                if mode == "replacement_principal":
                    self.assertEqual(self.handles_for_view(fixture), [])
                else:
                    hlc._discard_ownership_attempt(evidence)

    async def test_claim_failure_discards_actual_minted_handle_without_claiming_rollback(self):
        fixture = self.fixture()
        captured = []
        def observe_handle(name, verb):
            if (name, verb) == ("registered_editor_command_receipts", "update"):
                captured.extend(self.handles_for_view(fixture))
        fixture.db.after_event = observe_handle
        fixture.db.receipts.acknowledged = False
        with self.assertRaises(self.HTTPException) as held:
            await self.action_evidence(fixture)
        self.assertEqual(held.exception.status_code, 409)
        self.assertEqual(len(captured), 1)
        self.assertEqual(self.handles_for_view(fixture), [])
        with self.assertRaises(self.identity.CareAuthorityUnavailable):
            self.require_evaluation(fixture, captured[0])
        self.assertEqual(fixture.db.receipts.rows[0]["_domain_guard_revision"], Int64(1))
        self.assert_only_fences(fixture)


if __name__ == "__main__":
    unittest.main()
