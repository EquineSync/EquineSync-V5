"""FW-01: Identity's A1/R1 authority for the Care W1 hay assignment.

Drives the real dormant Care contract (prepare -> stage -> finalize -> commit
-> resolve) in real replica-set transactions, the way W1 calls it, against a
throwaway database. Also checks both startup switches stay off by default.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import motor.motor_asyncio
import pytest
from pymongo.errors import OperationFailure

from core import account_memberships as memberships
from core import care_authority_policies as policies
from core import editor_commands as commands
from core import recovery_care_editors as care

BARN, OTHER = "barn-w1", "barn-elsewhere"
HORSE, MEAL = "horse-1", "meal-am"


def _client():
    return motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])


async def _replica(client):
    return bool((await client.admin.command("hello")).get("setName"))


@pytest.fixture
def registries():
    saved = (care._CARE_POLICIES, memberships._PRINCIPAL_BINDINGS)
    yield
    care._CARE_POLICIES, memberships._PRINCIPAL_BINDINGS = saved


def _operation(actor, request_id, *, adapter=policies.ADAPTER):
    locator = commands.domain_receipt_locator(original_scope={"actor_id": actor, "barn_id": BARN},
                                              adapter=adapter, action=policies.ACTION, request_id=request_id)
    context = {"adapter": adapter, "subject_id": HORSE, "record_id": "new", "source_version": "horse-v1"}
    return {"receipt_key": locator, "context": context, "base_version": "new",
            "fingerprint": commands.version({"context": context, "data": {"horse": HORSE}, "base_version": "new"})}


def _records(operation, actor, proof_id):
    """The shapes W1 stages: assignment rows, a task, an event, an audit entry, the proof."""
    key = operation["receipt_key"]
    common = {"tenant_id": "default", "barn_id": BARN, "horse_id": HORSE, "feed_template_id": MEAL,
              policies.MARKER: "binding-" + proof_id, "created_at": "2026-10-25T08:00:00Z"}
    result = {"receipt_id": key["_id"], "proof_id": proof_id, "created": 1}
    return [
        ("insert", "care_instruction_bindings", {**common, "_id": "bind-" + proof_id, "state": "scheduled"}),
        ("insert", "task_templates", {**common, "_id": "tpl-" + proof_id, "active": True, "category": "feed"}),
        ("insert", "tasks", {"_id": "task-" + proof_id, "barn_id": BARN, "linked_horse_ids": [HORSE],
                             policies.MARKER: "binding-" + proof_id, "category": "feed"}),
        ("insert", "task_events", {"_id": "event-" + proof_id, "barn_id": BARN, "subject_horse_ids": [HORSE],
                                   "event_type": "task.created"}),
        ("insert", "audit_log", {"_id": "audit-" + proof_id, "barn_id": BARN, "action": policies.AUDIT_ACTION,
                                 "resource_type": "horse", "resource_id": HORSE, "actor_user_id": actor}),
        ("insert", policies.PROOFS, {**common, "_id": proof_id, "operation": operation, "result": result,
                                     "authorization": None}),
    ]


def _expected(operation, actor, proof_id, *, records=None):
    key = operation["receipt_key"]
    records = records if records is not None else _records(operation, actor, proof_id)
    projection = next((r[-1]["result"] for r in records if r[1] == policies.PROOFS), {"receipt_id": key["_id"]})
    return {"operation": tuple(key[k] for k in ("actor_id", "barn_id", "adapter", "action", "request_id")),
            "fingerprint": operation["fingerprint"],
            "expected_postimage": {"context": operation["context"], "base_version": "new", "receipt_id": key["_id"],
                                   "plan_digest": "d" * 64, "records": records, "projection": projection}}


class World:
    def __init__(self, client, db):
        self.client, self.db = client, db

    async def setup(self, *, actor_role="barn_manager", actor_extra=None, horse_barn=BARN, meal_barn=BARN):
        await memberships.ensure_principal_identity_index(self.db)
        await self.db.users.insert_many([
            {"id": "lead", "role": actor_role, "barn_id": BARN, "account_status": "active", **(actor_extra or {})},
            {"id": "reader", "role": "trainer", "barn_id": BARN},
            {"id": "groom", "role": "groom", "barn_id": BARN},
            {"id": "far-lead", "role": "barn_manager", "barn_id": OTHER},
        ])
        await self.db.horses.insert_one({"id": HORSE, "barn_id": horse_barn, "name": "Ruby"})
        await self.db.feed_templates.insert_one({"id": MEAL, "barn_id": meal_barn, "meal": "AM"})
        assert await memberships.bind_principal_readiness(self.db, environ={memberships.PRINCIPAL_READINESS_ENV: "1"}) is None
        assert policies.bind_care_w1_policies({policies.ENV: "1"}) is True

    async def store(self, operation, state="pending"):
        key = operation["receipt_key"]
        await self.db[commands.COLLECTION].update_one({"_id": key["_id"]}, {"$set": {
            **key, "state": state, "fingerprint": operation["fingerprint"],
            "context": operation["context"], "base_version": operation["base_version"]}}, upsert=True)

    def principal(self, actor, *, role=None, home=BARN):
        return care.PrincipalContext(actor, None, home, role, home, role, None)

    async def stage(self, actor="lead", *, request_id="r1", role="barn_manager", operation=None, store="pending",
                    tamper=None, during=None, records=None, expected=None, revalidate=True):
        operation = operation or _operation(actor, request_id)
        if store:
            await self.store(operation, store)
        expected = expected or _expected(operation, actor, "proof-" + request_id, records=records)
        original = self.principal(actor, role=role)
        async with await self.client.start_session() as session:
            async with session.start_transaction():
                canonical = await care.resolve_canonical_principal(self.db, original=original, session=session)
                prepared = await care.prepare_care_action(self.db, actor={"id": actor}, action="A1",
                    binding={"operation": operation, "source": {"barn_id": BARN, "meal_id": MEAL},
                             "principal": original}, expected=expected, session=session)
                try:
                    for op, collection, *rows in expected["expected_postimage"]["records"]:
                        row = dict(tamper(rows[-1]) if tamper else rows[-1])
                        if op == "insert":
                            await self.db[collection].insert_one(row, session=session)
                        else:
                            await self.db[collection].replace_one({"_id": row["_id"]}, row, session=session)
                    if during:
                        await during(session)
                    if revalidate:
                        await care.revalidate_canonical_principal(self.db, principal=canonical, session=session)
                    pending = await care.finalize_care_action(self.db, prepared=prepared,
                        staged_invariant=expected["expected_postimage"], session=session)
                except BaseException:
                    care.discard_care_context(prepared)
                    raise
            # The outcome is resolved after commit, while the session is open.
            return care.resolve_care_decision(self.db, pending=pending, session=session, outcome="committed"), operation

    async def prepare_only(self, actor, principal, *, operation=None, expected=None):
        operation = operation or _operation(actor, "r1")
        await self.store(operation)
        async with await self.client.start_session() as session:
            async with session.start_transaction():
                await care.prepare_care_action(self.db, actor={"id": actor}, action="A1", binding={
                    "operation": operation, "source": {"barn_id": BARN, "meal_id": MEAL}, "principal": principal},
                    expected=expected or _expected(operation, actor, "proof-r1"), session=session)

    async def receipt(self, reader, operation, *, role="trainer"):
        key = operation["receipt_key"]
        original = self.principal(reader, role=role)
        async with await self.client.start_session() as session:
            async with session.start_transaction():
                prepared = await care.prepare_care_receipt_read(self.db, actor={"id": reader},
                    receipt_context={"locator": key, "principal": original}, session=session)
                try:
                    proof = await self.db[policies.PROOFS].find_one({"_id": "proof-" + key["request_id"]}, session=session)
                    pending = await care.finalize_care_receipt_read(self.db, prepared=prepared, exact_proof=proof,
                                                                    session=session)
                except BaseException:
                    care.discard_care_context(prepared)
                    raise
            return care.resolve_care_decision(self.db, pending=pending, session=session, outcome="committed")


def scenario(body, **setup):
    async def run():
        client = _client()
        if not await _replica(client):
            client.close()
            pytest.skip("Care transactions need a replica set")
        db = client["es_w1auth_" + uuid.uuid4().hex[:10]]
        world = World(client, db)
        try:
            await world.setup(**setup)
            return await body(world)
        finally:
            await client.drop_database(db.name)
            client.close()
    return asyncio.run(run())


def refused(body, **setup):
    with pytest.raises(care.CareAuthorityUnavailable) as caught:
        scenario(body, **setup)
    return str(caught.value)


# --------------------------------------------------------------- who may act

@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager", "trainer"])
def test_a_current_barn_lead_assigns_and_the_proof_records_the_decision(registries, role):
    async def body(w):
        projection, operation = await w.stage(role=role)
        assert projection == {"receipt_id": operation["receipt_key"]["_id"], "proof_id": "proof-r1", "created": 1}
        proof = await w.db[policies.PROOFS].find_one({"_id": "proof-r1"})
        decision = proof["authorization"]
        assert decision["policy"] == policies.VERSION and decision["action"] == "A1"
        assert decision["operation"] == ["lead", BARN, policies.ADAPTER, policies.ACTION, "r1"]
        assert decision["contract"] == care.CARE_AUTHORITY_CONTRACT and decision["t_auth"]
        for _, name, row in _records(operation, "lead", "proof-r1"):
            assert await w.db[name].count_documents({"_id": row["_id"]}) == 1
    scenario(body, actor_role=role)


@pytest.mark.parametrize("role", ["groom", "working_student", "horse_owner", "rider", "parent",
                                  "service_provider", "veterinarian", "farrier"])
def test_anyone_but_a_barn_lead_is_refused(registries, role):
    async def body(w):
        await w.stage(role=role)
    assert refused(body, actor_role=role) == "not_a_current_barn_lead"


@pytest.mark.parametrize("extra", [{"account_status": "suspended"}, {"account_status": "deleted"},
                                   {"disabled": True}, {"role_status": "pending_review"}, {"role_status": "rejected"},
                                   {"signup_source": "marketplace"}],
                         ids=["suspended", "deleted", "disabled", "pending", "rejected", "marketplace-unreviewed"])
def test_a_lead_who_is_not_a_current_principal_is_refused(registries, extra):
    async def body(w):
        await w.stage(role="trainer")
    assert refused(body, actor_role="trainer", actor_extra=extra) == "not_a_current_barn_lead"


def test_a_lead_of_another_barn_is_refused_by_the_policy_itself(registries):
    async def body(w):
        # Home-consistent for this barn, so only the policy's barn check refuses.
        await w.prepare_only("far-lead", w.principal("far-lead", role="barn_manager"))
    assert refused(body) == "not_a_current_barn_lead"


@pytest.mark.parametrize("where", ["horse", "meal"])
def test_a_horse_or_meal_outside_the_operation_barn_is_refused(registries, where):
    async def body(w):
        await w.stage()
    setup = {"horse_barn": OTHER} if where == "horse" else {"meal_barn": OTHER}
    assert refused(body, **setup) == "subject_outside_barn"


@pytest.mark.parametrize("context", ["membership_id", "requested_barn"])
def test_a_principal_naming_a_selected_membership_is_refused_even_in_this_barn(registries, context):
    async def body(w):
        principal = (care.PrincipalContext("lead", None, BARN, "barn_manager", BARN, "barn_manager", "m1")
                     if context == "membership_id" else
                     care.PrincipalContext("lead", BARN, BARN, "barn_manager", BARN, "barn_manager", None))
        await w.prepare_only("lead", principal)
    assert refused(body) == "principal_context_unsupported"


# --------------------------------------------- what the decision may cover

def test_a1_refuses_any_operation_other_than_the_w1_assignment(registries):
    async def body(w):
        await w.stage(operation=_operation("lead", "r1", adapter="care_other_editor"))
    assert refused(body) == "operation_unsupported"


@pytest.mark.parametrize("store", [None, "completed", "rejected"], ids=["missing", "completed", "rejected"])
def test_the_plan_must_belong_to_a_stored_pending_operation(registries, store):
    async def body(w):
        await w.stage(store=store)
    assert refused(body) == "original_operation_unavailable"


def test_a_stored_operation_with_another_fingerprint_is_refused(registries):
    async def body(w):
        operation = _operation("lead", "r1")
        await w.store({**operation, "fingerprint": "e" * 64})
        await w.stage(operation=operation, store=None)
    assert refused(body) == "original_operation_unavailable"


def _swap(records, collection, change):
    return [(*r[:-1], change(dict(r[-1]))) if r[1] == collection else r for r in records]


def _with_notice(operation, actor, proof_id, **notice):
    """The records with the version they save and the owner notice that version owes, as a save stages them."""
    records = _records(operation, actor, proof_id)
    version = {**records[0][-1], "_id": "ver-" + proof_id, "id": "ver-" + proof_id}
    version.pop("state")
    receipt = operation["receipt_key"]["_id"]
    owed = {"_id": receipt, "id": receipt, "barn_id": BARN, "horse_id": HORSE, "actor_id": actor,
            "version_id": "ver-" + proof_id, "before_version_id": None, "actor_name": "Lee Lead", "state": "owed",
            "tries": 0, "created_at": "2026-10-25T08:00:00Z", "review": "owed", "urgent": False, "reason": None,
            **notice}
    return [*records[:-1], ("insert", "care_instruction_versions", version),
            ("insert", "care_hay_owner_notices", owed), records[-1]]


def test_the_owner_notice_a_save_owes_is_staged_with_it(registries):
    async def body(w):
        operation = _operation("lead", "r1")
        await w.stage(operation=operation, records=_with_notice(operation, "lead", "proof-r1"))
        owed = await w.db.care_hay_owner_notices.find_one({"_id": operation["receipt_key"]["_id"]})
        assert (owed["state"], owed["version_id"]) == ("owed", "ver-proof-r1")
    scenario(body)


@pytest.mark.parametrize("notice", [{"horse_id": "horse-2"}, {"barn_id": OTHER}, {"actor_id": "someone"},
                                    {"state": "written"}, {"told": ["owner-1"]}, {"_id": "another", "id": "another"},
                                    {"version_id": "ver-other"}, {"review": "written"}, {"urgent": True},
                                    {"urgent": None}, {"reason": "Losing weight"}],
                         ids=["other_horse", "other_barn", "other_actor", "already_written", "already_told",
                              "another_saves_receipt", "a_version_this_save_does_not_stage", "already_reviewed",
                              "a_new_one_marked_urgent", "no_mark_at_all", "a_new_one_with_a_reason"])
def test_an_owner_notice_that_is_not_this_saves_is_refused(registries, notice):
    async def body(w):
        operation = _operation("lead", "r1")
        await w.stage(operation=operation, records=_with_notice(operation, "lead", "proof-r1", **notice))
    assert refused(body) == "staged_record_out_of_scope"


@pytest.mark.parametrize("case", ["users_row", "other_barn", "other_horse", "other_meal", "task_other_horse",
                                  "audit_other_actor", "second_binding", "two_proofs"])
def test_staged_records_outside_this_assignment_are_refused(registries, case):
    async def body(w):
        operation = _operation("lead", "r1")
        records = _records(operation, "lead", "proof-r1")
        if case == "users_row":
            records.insert(0, ("insert", "users", {"_id": "u-x", "barn_id": BARN, "horse_id": HORSE, "feed_template_id": MEAL}))
        elif case == "other_barn":
            records = _swap(records, "task_templates", lambda row: {**row, "barn_id": OTHER})
        elif case == "other_horse":
            records = _swap(records, "care_instruction_bindings", lambda row: {**row, "horse_id": "horse-2"})
        elif case == "other_meal":
            records = _swap(records, "task_templates", lambda row: {**row, "feed_template_id": "meal-pm"})
        elif case == "task_other_horse":
            records = _swap(records, "tasks", lambda row: {**row, "linked_horse_ids": [HORSE, "horse-2"]})
        elif case == "audit_other_actor":
            records = _swap(records, "audit_log", lambda row: {**row, "actor_user_id": "someone"})
        elif case == "second_binding":
            records = _swap(records, "task_templates", lambda row: {**row, policies.MARKER: "binding-other"})
        else:
            records.append(("insert", policies.PROOFS, {**records[-1][-1], "_id": "proof-dup"}))
        await w.stage(operation=operation, records=records)
    assert refused(body) in {"staged_record_out_of_scope", "unbound_assignment_proof"}


@pytest.mark.parametrize("case", ["other_operation", "result_differs"])
def test_the_proof_must_name_this_operation_and_its_projection(registries, case):
    async def body(w):
        operation = _operation("lead", "r1")
        records = _records(operation, "lead", "proof-r1")
        if case == "other_operation":
            other = _operation("lead", "r2")
            records = _swap(records, policies.PROOFS, lambda row: {**row, "operation": other})
            expected = _expected(operation, "lead", "proof-r1", records=records)
        else:
            expected = _expected(operation, "lead", "proof-r1", records=records)
            expected["expected_postimage"]["projection"] = {"receipt_id": "x", "proof_id": "proof-r1", "created": 9}
        await w.stage(operation=operation, expected=expected)
    assert refused(body) == "unbound_assignment_proof"


def test_a_staged_record_that_differs_from_the_plan_is_refused(registries):
    async def body(w):
        await w.stage(tamper=lambda row: {**row, "category": "grain"} if row["_id"].startswith("tpl-") else row)
    assert refused(body) == "staged_record_mismatch"


def test_a_staged_value_of_another_type_is_refused(registries):
    async def body(w):
        await w.stage(tamper=lambda row: {**row, "active": 1} if row["_id"].startswith("tpl-") else row)
    assert refused(body) == "staged_record_mismatch"


def test_a_proof_already_carrying_an_authorization_is_refused(registries):
    async def body(w):
        await w.stage(tamper=lambda row: {**row, "authorization": "forged"} if row["_id"].startswith("proof-") else row)
    assert refused(body) == "staged_record_mismatch"


def test_recording_the_decision_refuses_when_the_proof_slot_is_not_there(registries):
    async def body(w):
        operation = _operation("lead", "r1")
        plan = _expected(operation, "lead", "proof-r1")
        plan["expected_postimage"].update(operation_scope=operation, meal_id=MEAL)
        async with await w.client.start_session() as session:
            async with session.start_transaction():
                # Nothing was staged, so there is no empty slot to fill.
                await policies._a1_persist_decision(w.db, plan=plan, decision={"policy": policies.VERSION},
                                                    session=session)
    assert refused(body) == "decision_not_recorded"


# ------------------------------------------------------------ races and T_auth

@pytest.mark.parametrize("revalidate", [True, False], ids=["w1-order", "policy-alone"])
def test_authority_lost_before_commit_refuses_and_rolls_back(registries, revalidate):
    async def body(w):
        async def demote(session):
            await w.db.users.update_one({"id": "lead"}, {"$set": {"role": "groom"}}, session=session)
        try:
            await w.stage(during=demote, revalidate=revalidate)
        finally:
            # The aborted transaction left nothing behind.
            assert await w.db[policies.PROOFS].count_documents({}) == 0
            assert (await w.db.users.find_one({"id": "lead"}))["role"] == "barn_manager"
    # W1 revalidates first; without that, the policy's own check at T_auth refuses.
    assert refused(body) == ("principal_selection_changed" if revalidate else "authority_lost_before_commit")


@pytest.mark.parametrize("target", ["users", "horses", "feed_templates"])
def test_a_concurrent_writer_to_a_fenced_row_conflicts_instead_of_racing(registries, target):
    async def body(w):
        conflicts = []

        async def concurrent(_session):
            logical = {"users": "lead", "horses": HORSE, "feed_templates": MEAL}[target]
            change = {"role": "groom"} if target == "users" else {"barn_id": OTHER}
            async with await w.client.start_session() as other:
                try:
                    async with other.start_transaction():
                        await w.db[target].update_one({"id": logical}, {"$set": change}, session=other)
                except OperationFailure as error:
                    conflicts.append(error.code)
        projection, _ = await w.stage(during=concurrent)
        assert conflicts == [112]  # WriteConflict: the fence wins
        assert projection["proof_id"] == "proof-r1"
        assert (await w.db.users.find_one({"id": "lead"}))["role"] == "barn_manager"
        assert (await w.db.horses.find_one({"id": HORSE}))["barn_id"] == BARN
    scenario(body)


# ------------------------------------------------------------- receipt reads

def test_a_current_lead_reads_the_receipt_after_commit(registries):
    async def body(w):
        projection, operation = await w.stage()
        assert await w.receipt("reader", operation) == projection
    scenario(body)


@pytest.mark.parametrize("reader", ["groom", "far-lead"])
def test_a_reader_who_is_not_a_current_lead_here_cannot_read_the_receipt(registries, reader):
    async def body(w):
        _, operation = await w.stage()
        await w.receipt(reader, operation, role="groom" if reader == "groom" else "barn_manager")
    # The policy itself refuses both: one is not a lead, the other leads another barn.
    assert refused(body) == "not_a_current_barn_lead"


@pytest.mark.parametrize("decision", ["missing", "other_operation", "other_policy", "shape"])
def test_a_receipt_without_this_operations_decision_is_not_readable(registries, decision):
    async def body(w):
        _, operation = await w.stage()
        proof = await w.db[policies.PROOFS].find_one({"_id": "proof-r1"})
        value = proof["authorization"]
        if decision == "missing":
            value = None
        elif decision == "other_operation":
            value = {**value, "operation": ["lead", BARN, policies.ADAPTER, policies.ACTION, "r2"]}
        elif decision == "other_policy":
            value = {**value, "policy": "care-other-v1"}
        else:
            value = {**value, "extra": True}
        await w.db[policies.PROOFS].update_one({"_id": "proof-r1"}, {"$set": {"authorization": value}})
        await w.receipt("reader", operation)
    assert refused(body) == "canonical_assignment_proof_unconfirmed"


# ------------------------------------------------------------------ switches

def test_both_switches_are_off_by_default_and_registries_stay_empty(registries):
    care._CARE_POLICIES = care._CareMappingProxy({})
    assert policies.bind_care_w1_policies({}) is False and dict(care._CARE_POLICIES) == {}
    assert policies.bind_care_w1_policies({policies.ENV: "true"}) is False
    assert policies.bind_care_w1_policies({policies.ENV: "1"}) is True
    assert set(care._CARE_POLICIES) == {"A1", "R1"}
    assert asyncio.run(memberships.bind_principal_readiness(object(), environ={})) == "switch_off"


def test_principal_readiness_requires_the_installed_unique_index(registries):
    async def run():
        client = _client()
        if not await _replica(client):
            client.close()
            pytest.skip("needs a replica set")
        db = client["es_w1idx_" + uuid.uuid4().hex[:10]]
        memberships._PRINCIPAL_BINDINGS = memberships._PrincipalMap({})
        env = {memberships.PRINCIPAL_READINESS_ENV: "1"}
        try:
            await db.users.insert_one({"id": "u1"})
            assert await memberships.bind_principal_readiness(db, environ=env) == "users_id_unique_index_missing"
            assert dict(memberships._PRINCIPAL_BINDINGS) == {}
            await db.users.create_index([("id", 1)], name="users_id_unique", sparse=True, unique=True)
            assert await memberships.bind_principal_readiness(db, environ=env) == "users_id_unique_index_missing"
            await db.users.drop_index("users_id_unique")
            await memberships.ensure_principal_identity_index(db)
            assert await memberships.bind_principal_readiness(db, environ=env) is None
            binding = memberships._PRINCIPAL_BINDINGS[memberships.PRINCIPAL_STORAGE_VERSION]
            assert binding.database is db and not binding.membership_index_evidence
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def test_principal_readiness_refuses_a_server_without_transactions(registries):
    class Users:
        async def index_information(self):
            return {"users_id_unique": {"key": [("id", 1)], "unique": True}}

    class Standalone:
        users = Users()

        async def command(self, name):
            return {"isWritablePrimary": True}
    memberships._PRINCIPAL_BINDINGS = memberships._PrincipalMap({})
    result = asyncio.run(memberships.bind_principal_readiness(
        Standalone(), environ={memberships.PRINCIPAL_READINESS_ENV: "1"}))
    assert result == "transactions_unavailable" and dict(memberships._PRINCIPAL_BINDINGS) == {}


def test_startup_reads_the_same_switch_names_without_importing_care_when_unset():
    from pathlib import Path
    source = (Path(__file__).parents[1] / "core" / "lifespan.py").read_text()
    block = source[source.index("# FW-01: Identity readiness"):source.index("# Build-Next-5A")]
    assert f'"{memberships.PRINCIPAL_READINESS_ENV}"' in block and f'"{policies.ENV}"' in block
    # The Care module is imported only inside the branch for its own switch.
    assert block.index("from core.care_authority_policies") > block.index('if fw01_switches["CARE_W1_AUTHORITY"] is not None')
