"""FW-01 Identity decisions for the Care W1 hay assignment (A1 and R1).

Off unless CARE_W1_AUTHORITY=1 at startup. Even then nothing runs until Care
binds W1's own readiness registry; this supplies only the positive authority
the dormant Care contract requires. The rule is the legacy feed route's:
a current barn lead (admin, barn owner, barn manager or trainer) of the
operation's own barn, never a provider and never a pending account. Only
home-barn principals qualify, because the contract cannot yet fence a
selected membership row.

Decisions come from database facts read and fenced in the caller's
transaction, never from request or caller assertions. A1 also binds the
plan to the stored pending operation and admits only W1's own records for
that barn, horse and meal. Any doubt holds.
"""
import os
from copy import deepcopy
from types import MappingProxyType

import bson

from core import recovery_care_editors as care
from core.account_memberships import principal_is_current
from core.barn_scope import BARN_LEAD_ROLES
from core.tenancy import resolve_barn_id

ENV = "CARE_W1_AUTHORITY"
VERSION = "care-w1-authority-v1"
ADAPTER, ACTION = "care_hay_assignment", "assign"
PROOFS = "care_assignment_proofs"
MARKER = "care_instruction_binding_id"
AUDIT_ACTION = "care.hay_assignment.created"
_KEY_FIELDS = ("actor_id", "barn_id", "adapter", "action", "request_id")
_AUTHORITY_FIELDS = ("role", "barn_id", "disabled", "status", "account_status", "role_status", "signup_source")
_PROVIDER_ROLES = frozenset({"service_provider", "veterinarian", "farrier"})
# The only collections W1 stages into, by the shape each record must carry.
_RECORD_KINDS = {
    "care_instruction_bindings": "assignment", "care_instruction_versions": "assignment",
    "care_instruction_selections": "assignment", "task_templates": "assignment", PROOFS: "assignment",
    "tasks": "task", "task_events": "event", "audit_log": "audit",
    # The owner-side notice the saved version owes (core/care_hay_notices), staged with it so it is never lost.
    "care_hay_owner_notices": "notice",
}
_DECISION_FIELDS = frozenset({"contract", "policy", "action", "operation", "fingerprint", "t_auth"})


def _deny(reason):
    care._care_fail(reason)


def _strict(value):
    # Type-strict structural form, so True, 1 and 1.0 stay distinct.
    if type(value) is dict:
        return ("dict", tuple(sorted((key, _strict(item)) for key, item in value.items())))
    if type(value) in {list, tuple}:
        return ("list", tuple(_strict(item) for item in value))
    return (type(value).__name__, value)


def _same_stored(found, expected):
    # Compare with what the database returns: tuples become lists and aware
    # datetimes come back naive UTC.
    return found is not None and _strict(found) == _strict(bson.decode(bson.encode(expected)))


def _operation_tuple(key):
    if type(key) is not dict or any(type(key.get(k)) is not str or not key[k] for k in _KEY_FIELDS):
        _deny("operation_identity_unbound")
    return tuple(key[k] for k in _KEY_FIELDS)


async def _one(db, collection, logical_id, fields, session):
    rows = await db[collection].find(
        {"id": {"$eq": logical_id}}, {"_id": 1, "id": 1, **{f: 1 for f in fields}}, session=session,
    ).limit(2).to_list(length=2)
    if len(rows) != 1 or rows[0].get("_id") is None or rows[0].get("id") != logical_id:
        _deny("canonical_identity_unavailable")
    return rows[0]


def _is_current_lead(row, barn_id):
    from core.auth import pending_account_blocked
    role = str(row.get("role") or "").strip().lower()
    # The legacy route also passes the session gate: a pending (or damaged
    # marketplace) account is refused there, so it is refused here.
    return (principal_is_current(row) and not pending_account_blocked(row, None)
            and role in BARN_LEAD_ROLES and role not in _PROVIDER_ROLES
            and type(barn_id) is str and resolve_barn_id(row) == barn_id)


def _home_principal(principal, actor_id, barn_id):
    if (type(principal) is not care.PrincipalContext or principal.actor_id != actor_id
            or principal.requested_barn_id is not None or principal.membership_id is not None
            or principal.barn_id != barn_id or principal.home_barn_id != barn_id):
        _deny("principal_context_unsupported")


async def _guard_lead(db, attempt, actor_id, barn_id, session):
    row = await _one(db, "users", actor_id, _AUTHORITY_FIELDS, session)
    if not _is_current_lead(row, barn_id):
        _deny("not_a_current_barn_lead")
    facts = {field: (field in row, deepcopy(row.get(field))) for field in _AUTHORITY_FIELDS}
    await care._care_guard_row(attempt, "users", actor_id, row["_id"], facts)


async def _authorize(db, *, actor_id, plan, t_auth, session):
    # Authority at T_auth, read again in the same attempt.
    row = await _one(db, "users", actor_id, _AUTHORITY_FIELDS, session)
    if not _is_current_lead(row, plan["operation"][1]):
        _deny("authority_lost_before_commit")


async def _stored_operation(db, locator, session, fingerprint=None):
    from core import editor_commands as commands
    try:
        found = await commands.read_domain_operation(db, locator=locator, session=session,
                                                     expected_fingerprint=fingerprint)
    except Exception:
        _deny("original_operation_unavailable")
    return found


def _record_in_scope(collection, row, *, actor_id, barn_id, horse_id, meal_id):
    kind = _RECORD_KINDS.get(collection)
    if kind is None or type(row) is not dict or type(row.get("_id")) is not str or row.get("barn_id") != barn_id:
        return False
    if kind == "assignment":
        return row.get("horse_id") == horse_id and row.get("feed_template_id") == meal_id
    if kind == "task":
        return row.get("linked_horse_ids") == [horse_id]
    if kind == "event":
        return row.get("subject_horse_ids") == [horse_id]
    if kind == "notice":
        return (row.get("horse_id") == horse_id and row.get("actor_id") == actor_id and row.get("state") == "owed"
                and not row.get("told") and row.get("id") == row["_id"])
    return (row.get("action") == AUDIT_ACTION and row.get("resource_type") == "horse"
            and row.get("resource_id") == horse_id and row.get("actor_user_id") == actor_id)


def _scoped_records(post, *, operation, actor_id, barn_id, horse_id, meal_id):
    records = post.get("records") if type(post) is dict else None
    if type(records) is not list or not records:
        _deny("unbound_staged_invariant")
    markers, proofs, versions, notices = set(), [], set(), []
    for entry in records:
        if type(entry) not in {tuple, list} or len(entry) != 2:
            _deny("unbound_staged_invariant")
        collection, row = entry
        if not _record_in_scope(collection, row, actor_id=actor_id, barn_id=barn_id,
                                horse_id=horse_id, meal_id=meal_id):
            _deny("staged_record_out_of_scope")
        if MARKER in row:
            markers.add(row[MARKER])
        if collection == PROOFS:
            proofs.append(row)
        if collection == "care_instruction_versions":
            versions.add(row["_id"])
        if _RECORD_KINDS[collection] == "notice":
            notices.append(row["_id"])
    # At most one owed notice, and only for a version this same save stages.
    if len(notices) > 1 or any(notice not in versions for notice in notices):
        _deny("staged_record_out_of_scope")
    proof = proofs[0] if len(proofs) == 1 else None
    if (len(markers) != 1 or type(next(iter(markers))) is not str or proof is None
            or proof.get(MARKER) not in markers or "authorization" not in proof or proof["authorization"] is not None
            or _strict(proof.get("operation")) != _strict(operation)
            or type(post.get("projection")) is not dict or _strict(proof.get("result")) != _strict(post["projection"])):
        _deny("unbound_assignment_proof")
    return proof


def _plan_scope(plan):
    operation = plan["expected_postimage"].get("operation_scope")
    key = operation.get("receipt_key") if type(operation) is dict else None
    return operation, key


async def _a1_prepare(db, *, attempt, actor_id, binding, expected, session):
    if type(binding) is not dict or set(binding) != {"operation", "source", "principal"}:
        _deny("unbound_binding")
    operation, source = binding["operation"], binding["source"]
    key = operation.get("receipt_key") if type(operation) is dict else None
    if type(key) is not dict or key.get("adapter") != ADAPTER or key.get("action") != ACTION:
        # A1 is global; anything other than the W1 assignment holds.
        _deny("operation_unsupported")
    identity = _operation_tuple(key)
    barn_id, horse_id = key["barn_id"], (operation.get("context") or {}).get("subject_id")
    if (identity[0] != actor_id or type(horse_id) is not str or not horse_id
            or type(source) is not dict or source.get("barn_id") != barn_id
            or type(source.get("meal_id")) is not str or not source["meal_id"]):
        _deny("operation_unsupported")
    _home_principal(binding["principal"], actor_id, barn_id)
    # The plan must belong to the stored, still pending original operation.
    found = await _stored_operation(db, key, session, operation.get("fingerprint"))
    if found.get("state") != "pending" or _strict(found.get("scope")) != _strict(operation):
        _deny("original_operation_unavailable")
    post = expected.get("expected_postimage") if type(expected) is dict else None
    if (type(expected) is not dict or set(expected) != {"operation", "fingerprint", "expected_postimage"}
            or expected["operation"] != identity or expected["fingerprint"] != operation["fingerprint"]
            or type(post) is not dict or post.get("receipt_id") != key.get("_id") or "operation_scope" in post):
        _deny("unbound_staged_invariant")
    _scoped_records(post, operation=operation, actor_id=actor_id, barn_id=barn_id,
                    horse_id=horse_id, meal_id=source["meal_id"])
    await _guard_lead(db, attempt, actor_id, barn_id, session)
    for collection, logical_id in (("horses", horse_id), ("feed_templates", source["meal_id"])):
        row = await _one(db, collection, logical_id, ("barn_id",), session)
        if row.get("barn_id") != barn_id:
            _deny("subject_outside_barn")
        await care._care_guard_row(attempt, collection, logical_id, row["_id"], {"barn_id": (True, barn_id)})
    plan = deepcopy(expected)
    # Retained privately so verification reuses the exact scope admitted here.
    plan["expected_postimage"]["operation_scope"] = deepcopy(operation)
    plan["expected_postimage"]["meal_id"] = source["meal_id"]
    return plan


def _staged_view(post):
    return {key: value for key, value in post.items() if key not in {"operation_scope", "meal_id"}}


async def _a1_verify_staged(db, *, plan, staged, session):
    post = plan["expected_postimage"]
    operation, key = _plan_scope(plan)
    if staged != _staged_view(post):
        _deny("staged_invariant_mismatch")
    _scoped_records(post, operation=operation, actor_id=key["actor_id"], barn_id=key["barn_id"],
                    horse_id=operation["context"]["subject_id"], meal_id=post["meal_id"])
    for collection, row in post["records"]:
        found = await db[collection].find_one({"_id": row["_id"]}, session=session)
        if not _same_stored(found, row):
            _deny("staged_record_mismatch")
    return deepcopy(post["projection"])


async def _a1_persist_decision(db, *, plan, decision, session):
    # Fills only the exact staged proof's empty authorization slot.
    operation, key = _plan_scope(plan)
    proof = _scoped_records(plan["expected_postimage"], operation=operation, actor_id=key["actor_id"],
        barn_id=key["barn_id"], horse_id=operation["context"]["subject_id"],
        meal_id=plan["expected_postimage"]["meal_id"])
    result = await db[PROOFS].update_one(
        {"_id": {"$eq": proof["_id"]}, "authorization": {"$eq": None}},
        {"$set": {"authorization": decision}}, session=session,
    )
    if result.matched_count != 1 or result.modified_count != 1:
        _deny("decision_not_recorded")


async def _r1_prepare(db, *, attempt, actor_id, binding, expected, session):
    if type(binding) is not dict or set(binding) != {"locator", "principal"} or expected is not None:
        _deny("unbound_binding")
    locator = binding["locator"]
    if type(locator) is not dict or locator.get("adapter") != ADAPTER or locator.get("action") != ACTION:
        _deny("operation_unsupported")
    barn_id = locator.get("barn_id")
    _home_principal(binding["principal"], actor_id, barn_id)
    scope = (await _stored_operation(db, locator, session))["scope"]
    key = scope.get("receipt_key") if type(scope) is dict else None
    identity = _operation_tuple(key)
    if identity[1] != barn_id or key.get("_id") != locator.get("_id") or identity[2:4] != (ADAPTER, ACTION):
        _deny("operation_unsupported")
    await _guard_lead(db, attempt, actor_id, barn_id, session)
    # The original actor stays in the operation; the reader is guarded above.
    return {"operation": identity, "fingerprint": scope.get("fingerprint"),
            "expected_postimage": {"receipt_id": key["_id"]}}


def _decision_for(decision, plan):
    return (type(decision) is dict and set(decision) == _DECISION_FIELDS
            and decision["contract"] == care.CARE_AUTHORITY_CONTRACT and decision["policy"] == VERSION
            and decision["action"] == "A1" and _strict(decision["operation"]) == _strict(list(plan["operation"]))
            and decision["fingerprint"] == plan["fingerprint"] and decision["t_auth"] is not None)


async def _r1_verify_staged(db, *, plan, staged, session):
    operation = staged.get("operation") if type(staged) is dict else None
    key = operation.get("receipt_key") if type(operation) is dict else None
    if (type(staged) is not dict or not _decision_for(staged.get("authorization"), plan)
            or type(staged.get("_id")) is not str
            or _operation_tuple(key) != plan["operation"] or operation.get("fingerprint") != plan["fingerprint"]
            or key.get("_id") != plan["expected_postimage"]["receipt_id"] or type(staged.get("result")) is not dict):
        _deny("canonical_assignment_proof_unconfirmed")
    found = await db[PROOFS].find_one({"_id": staged["_id"]}, session=session)
    if not _same_stored(found, staged):
        _deny("canonical_assignment_proof_unconfirmed")
    return deepcopy(staged["result"])


def care_w1_policies():
    return {
        "A1": care._CarePolicy(VERSION, "mutation", _a1_prepare, _a1_verify_staged, _authorize,
                               _a1_persist_decision),
        "R1": care._CarePolicy(VERSION, "read", _r1_prepare, _r1_verify_staged, _authorize),
    }


def bind_care_w1_policies(environ=None):
    """Startup only. Returns whether the W1 policies were registered."""
    if (os.environ if environ is None else environ).get(ENV) != "1":
        return False
    care._CARE_POLICIES = MappingProxyType(care_w1_policies())
    return True
