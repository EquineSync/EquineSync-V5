"""Dormant W1: witnessed hay instructions, stable due work and protected proof.

These are server-only, caller-owned transaction interfaces. There is no route,
policy registration, index installation, commit, replay or activation on import.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import BSON
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

ADAPTER = "care_hay_assignment"
ACTION, CHANGE = "assign", "change"   # a new instruction; a change to one, or its end (core/care_hay_change.py)
ACTIONS = (ACTION, CHANGE)
OWED_NOTICES = "care_hay_owner_notices"
TENANT = "default"
MARKER = "care_instruction_binding_id"
CONTENT_FIELDS = ("meal", "hay_type", "hay_lbs", "grain_type", "grain_lbs",
                  "supplements", "med_timing", "instructions")
READINESS_CONTRACTS = frozenset({
    "native_transaction", "a1_r1", "producer_receipt_guard", "canonical_proof_guard",
    "g2_uniqueness", "legacy_participants", "source_retirement", "shared_claim_guard",
})


class CareAssignmentHeld(RuntimeError):
    """Unknown/unbound evidence. Never proof of no effect or permission to retry."""


def _hold(reason):
    raise CareAssignmentHeld(reason)


@dataclass(frozen=True)
class _W1Binding:
    database: object
    client: object
    contracts: tuple


_W1_BINDINGS = ()


def require_w1_readiness(db):
    bindings = [b for b in _W1_BINDINGS if type(b) is _W1Binding and b.database is db]
    if len(bindings) != 1:
        _hold("w1_not_activated")
    binding = bindings[0]
    refs = dict(binding.contracts)
    if (binding.client is None or db.client is not binding.client
            or set(refs) != READINESS_CONTRACTS or len(binding.contracts) != len(refs)
            or any(type(v) is not str or len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
                   for v in refs.values())):
        _hold("w1_readiness_incomplete")
    return binding


class _ProducerMeal(BaseModel):
    # Exact eight-field FeedTemplateIn semantics; never import the onboarding
    # router/auth graph. The protected producer separately forbids extra fields.
    # One difference: since FF-05-R002-A setup stores an amount it was not sent
    # as not set (None), not 0; _as_saved reads a left-out grain amount, None
    # or 0, as that save. A left-out hay amount is held, as before.
    meal: str
    hay_type: str | None = None
    hay_lbs: FiniteFloat | None = 0
    grain_type: str | None = None
    grain_lbs: FiniteFloat | None = 0
    supplements: str | None = None
    med_timing: str | None = None
    instructions: str | None = None


class ProducerReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    actor_id: str = Field(min_length=1, max_length=256)
    request_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    base_version: str


class HayAssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    on: bool
    horse_id: str = Field(min_length=1, max_length=256)
    meal_id: str = Field(min_length=1, max_length=256)
    horse_source_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    producer: ProducerReference
    producer_input: dict
    effective_from: str
    effective_until: str
    zone: str
    local_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    window_minutes_before: int = Field(ge=0, le=1440)
    window_minutes_after: int = Field(ge=0, le=1440)
    as_of: str
    horizon: str


def _json(value):
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode()) > 65536:
            _hold("value_too_large")
        return encoded
    except (TypeError, ValueError, RecursionError) as error:
        raise CareAssignmentHeld("noncanonical_value") from error


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _id(kind, value):
    return "w1_" + kind + "_" + _digest(value)


def utc(value):
    if type(value) is not str:
        _hold("explicit_instant_required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            _hold("explicit_offset_required")
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as error:
        raise CareAssignmentHeld("invalid_instant") from error


def stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def due_instants(data):
    """Half-open interval and explicit local daily clock; no default or truncation."""
    start, end, as_of, horizon = map(utc, (data.effective_from, data.effective_until, data.as_of, data.horizon))
    if not start < end or not as_of < horizon or horizon - as_of > timedelta(days=14):
        _hold("invalid_or_unbounded_interval")
    try:
        zone = ZoneInfo(data.zone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise CareAssignmentHeld("explicit_iana_zone_required") from error
    lower, upper = max(start, as_of), min(end, horizon)
    if lower >= upper:
        return []
    hour, minute = map(int, data.local_time.split(":"))
    # The interval ends before ``upper``: a day it only reaches at midnight has no feeding, so its clocks do not matter.
    day, last = lower.astimezone(zone).date(), (upper - timedelta(microseconds=1)).astimezone(zone).date()
    result = []
    while day <= last:
        naive = datetime(day.year, day.month, day.day, hour, minute)
        choices = set()
        for fold in (0, 1):
            candidate = naive.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
            if candidate.astimezone(zone).replace(tzinfo=None) == naive:
                choices.add(candidate)
        if len(choices) != 1:
            _hold("ambiguous_or_nonexistent_local_occurrence")
        instant = choices.pop()
        if lower <= instant < upper:
            result.append(stamp(instant))
        day += timedelta(days=1)
    if len(result) > 15:
        _hold("occurrence_bound_exceeded")
    return result


def _physical_digest(row):
    if "_id" not in row or row["_id"] is None:
        _hold("physical_source_identity_missing")
    # A typed BSON digest is provenance only; it is never a replacement query id.
    try:
        return hashlib.sha256(BSON.encode({"_id": row["_id"]})).hexdigest()
    except Exception as error:
        raise CareAssignmentHeld("physical_source_identity_unbound") from error


async def _unique(db, collection, query, session):
    if type(query) is not dict or not query or any(type(v) is not str for v in query.values()):
        _hold("unbound_identity_query")
    rows = await db[collection].find(query, session=session).limit(2).to_list(length=2)
    if len(rows) != 1:
        _hold("source_missing_or_ambiguous")
    if any(type(rows[0].get(k)) is not str or rows[0][k] != v for k, v in query.items()):
        _hold("source_identity_changed")
    return rows[0]


def _as_saved(meal, original_input):
    """The meal's eight fields, with a grain amount the save was not sent read as the 0 it stood for (FF-05-R002-A:
    setup stores it as not set since 27 Dec 2026, and stored it as 0 before). Hay needs no such reading: a hay source
    is always sent its amount, or it is held before this comparison."""
    saved = {k: meal[k] for k in CONTENT_FIELDS}
    if "grain_lbs" not in original_input and saved["grain_lbs"] is None:
        saved["grain_lbs"] = 0
    return saved


async def resolve_confirmed_hay_source(db, *, barn_id, meal_id, reference, original_input, session):
    """Exact U3 save/content witness only; no authority, human-review or fence claim."""
    ref = ProducerReference.model_validate(reference)
    if ref.base_version != "new" or type(original_input) is not dict or set(original_input) - set(CONTENT_FIELDS):
        _hold("unsupported_producer_input")
    _json(original_input)
    content = _ProducerMeal.model_validate(original_input).model_dump()
    quantity = content["hay_lbs"]
    if (not content["meal"].strip() or not (content["hay_type"] or "").strip()
            or type(quantity) not in {int, float} or not math.isfinite(quantity) or quantity <= 0
            or content["grain_type"] not in (None, "") or content["grain_lbs"] not in (None, 0)
            or any(content[k] not in (None, "") for k in ("supplements", "med_timing", "instructions"))):
        _hold("outside_explicit_hay_subset")
    scope = {"actor_id": ref.actor_id, "barn_id": barn_id, "action": "feed_templates", "request_id": ref.request_id}
    key = hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    fingerprint = hashlib.sha256(json.dumps({"data": original_input, "base_version": ref.base_version},
                                           sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    receipt = await _unique(db, "onboarding_command_receipts", {"_id": key, **scope}, session)
    meal = await _unique(db, "feed_templates", {"id": meal_id, "barn_id": barn_id}, session)
    expected_receipt = {"_id": key, **scope}
    if (any(type(receipt.get(k)) is not str or receipt[k] != v for k, v in expected_receipt.items())
            or any(type(meal.get(k)) is not str or meal[k] != v
                   for k, v in {"id": meal_id, "barn_id": barn_id}.items())
            or receipt.get("state") != "completed" or receipt.get("source_version") != "new"
            or receipt.get("fingerprint") != fingerprint
            or type(receipt.get("result")) is not dict or receipt["result"].get("id") != meal_id
            or any(k not in meal for k in CONTENT_FIELDS)
            or _json(_as_saved(meal, original_input)) != _json(content)):
        _hold("producer_save_or_content_unconfirmed")
    return {"barn_id": barn_id, "meal_id": meal_id, "producer_operation": {"_id": key, **scope},
            "producer_fingerprint": fingerprint, "content": content,
            "content_digest": _digest(content), "meal_physical_digest": _physical_digest(meal),
            "receipt_physical_digest": _physical_digest(receipt),
            "provenance": "acknowledged_producer_save_only"}


def build_hay_plan(*, operation, raw_data, source):
    """Pure proposed frozen plan. Publishing it requires separate pre-freeze admission."""
    from core import editor_commands as commands
    try:
        operation = commands._domain_operation_scope(operation, operation["receipt_key"])
    except Exception as error:
        raise CareAssignmentHeld("original_operation_mismatch") from error
    data = HayAssignmentIn.model_validate(raw_data)
    key = operation["receipt_key"]
    if (key.get("adapter") != ADAPTER or key.get("action") != ACTION or data.on is not True
            or operation["context"].get("subject_id") != data.horse_id
            or source["barn_id"] != key["barn_id"] or source["meal_id"] != data.meal_id
            or commands.version({"context": operation["context"], "data": raw_data,
                                 "base_version": operation["base_version"]}) != operation["fingerprint"]):
        _hold("original_operation_mismatch")
    binding = _id("binding", [TENANT, key["barn_id"], data.horse_id, data.meal_id])
    template = _id("template", binding)
    instants = due_instants(data)
    version_id = _id("version", [key["_id"], operation["fingerprint"]])
    return {"schema_version": 1, "receipt_id": key["_id"], "proof_id": _id("proof", key["_id"]),
            "binding_id": binding, "version_id": version_id, "template_id": template,
            "audit_id": _id("audit", key["_id"]), "horse_id": data.horse_id, "meal_id": data.meal_id,
            "barn_id": key["barn_id"], "tenant_id": TENANT, "source": deepcopy(source),
            "horse_source_version": data.horse_source_version,
            "effective_from": stamp(utc(data.effective_from)), "effective_until": stamp(utc(data.effective_until)),
            "zone": data.zone, "local_time": data.local_time, "as_of": stamp(utc(data.as_of)),
            "window_minutes_before": data.window_minutes_before, "window_minutes_after": data.window_minutes_after,
            "horizon": stamp(utc(data.horizon)), "occurrences": instants,
            "occurrence_keys": [_id("occurrence", [TENANT, key["barn_id"], template, instant]) for instant in instants]}


def identity_plan(operation, frozen, expected_postimage):
    """The actual L1 shape; original actor stays distinct from a future R1 reader."""
    key = operation["receipt_key"]
    return {"operation": tuple(key[k] for k in ("actor_id", "barn_id", "adapter", "action", "request_id")),
            "fingerprint": operation["fingerprint"],
            "expected_postimage": {"context": deepcopy(operation["context"]),
                "base_version": operation["base_version"], "receipt_id": key["_id"],
                "plan_digest": frozen["digest"], **deepcopy(expected_postimage)}}


def proof_projection(plan, digest):
    result = {"receipt_id": plan["receipt_id"], "proof_id": plan["proof_id"], "plan_digest": digest,
              "binding_id": plan["binding_id"], "version_id": plan["version_id"],
              "template_id": plan["template_id"], "created": len(plan["occurrences"])}
    if plan.get("action") == CHANGE:
        how = [u["how"] for u in plan["updates"]]
        result.update(before_version_id=plan["before_version_id"], ended=plan["ends"],
                      effective_from=plan["effective_from"], updated=how.count("update"),
                      cancelled=how.count("cancel"), reopened=how.count("reopen"))
    return result


def owed_notice(plan, *, actor_id, actor_name, staged_at):
    """What a save owes, written with it (core/care_hay_notices does it afterwards): the owner side's notice, and the
    horse's staff's review of it (``review``), with the change's reason and urgent mark, which a new instruction has
    none of. Its key is the save's receipt: an end owes them too, and saves no version."""
    receipt = plan["receipt_id"]
    return ("insert", OWED_NOTICES, {
        "_id": receipt, "id": receipt, "barn_id": plan["barn_id"], "horse_id": plan["horse_id"],
        "version_id": plan["version_id"], "before_version_id": plan.get("before_version_id"),
        "effective_from": plan["effective_from"], "actor_id": actor_id, "actor_name": actor_name, "state": "owed",
        "tries": 0, "created_at": staged_at, "review": "owed", "urgent": plan.get("urgent", False),
        "reason": plan.get("reason")})


async def _insert_exact(db, collection, row, session):
    result = await db[collection].insert_one(deepcopy(row), session=session)
    if result.acknowledged is not True or type(result.inserted_id) is not str or result.inserted_id != row["_id"]:
        _hold("staged_write_unconfirmed")


async def _update_exact(db, collection, pre, post, session):
    changed = {k: v for k, v in post.items() if k not in pre or type(pre[k]) is not type(v) or pre[k] != v}
    gone = {k: "" for k in pre if k not in post}
    result = await db[collection].update_one(
        {"_id": pre["_id"]}, {**({"$set": deepcopy(changed)} if changed else {}), **({"$unset": gone} if gone else {})},
        session=session)
    if result.acknowledged is not True or result.matched_count != 1 or result.modified_count != 1:
        _hold("staged_write_unconfirmed")


async def open_stage(db, *, original, operation, session):
    """(principal, frozen plan) of a claim still pending for this same person, read in the owner's transaction."""
    from core import recovery_care_editors as identity
    from core import editor_commands as commands

    principal = await identity.resolve_canonical_principal(db, original=original, session=session)
    if original.actor_id != operation["receipt_key"]["actor_id"] or original.barn_id != operation["receipt_key"]["barn_id"]:
        _hold("original_principal_mismatch")
    found = await commands.read_domain_operation(db, locator=operation["receipt_key"], session=session,
                                                expected_fingerprint=operation["fingerprint"])
    if found["state"] != "pending" or found["scope"] != operation:
        _hold("original_scope_changed")
    return principal, await commands.read_operation_plan(db, **operation, session=session)


async def finish_stage(db, *, original, operation, principal, frozen, source, records, session, view,
                       before_write=None):
    """Fence the claim, have Identity's A1 policy admit the records, write them and finalize. ``records(staged_at)``:
    ("insert", collection, row) or ("update", collection, row as it was, row as it will be)."""
    from core import recovery_care_editors as identity
    from core import editor_commands as commands

    witness = await commands.guard_domain_operation(db, locator=operation["receipt_key"], expected_scope=operation,
        expected_plan_digest=frozen["digest"], session=session, view=view)
    rows = records(stamp(datetime.now(timezone.utc)))
    expected = identity_plan(operation, frozen, {"records": rows, "projection": proof_projection(frozen["plan"], frozen["digest"])})
    prepared = await identity.prepare_care_action(db, actor={"id": original.actor_id}, action="A1",
        binding={"operation": deepcopy(operation), "source": source, "principal": original}, expected=expected, session=session)
    try:
        if before_write:
            await before_write()
        for op, collection, *row in rows:
            if op == "insert":
                await _insert_exact(db, collection, row[0], session)
            else:
                await _update_exact(db, collection, row[0], row[1], session)
        await identity.revalidate_canonical_principal(db, principal=principal, session=session)
        commands.require_domain_operation_guard(witness, db=db, locator=operation["receipt_key"], expected_scope=operation,
            expected_plan_digest=frozen["digest"], session=session, view=view)
        return await identity.finalize_care_action(db, prepared=prepared,
            staged_invariant=expected["expected_postimage"], session=session)
    except BaseException:
        identity.discard_care_context(prepared)
        raise


async def stage_hay_assignment(db, *, original, operation, raw_data, session, view):
    """Stage/finalize in the owner's active attempt; return a buffered L1 handle.

    The caller MUST abort on failure, and may release only through the actual
    Identity commit resolver. This does not create/commit a transaction or claim.
    """
    require_w1_readiness(db)
    from core.care_editor_commands import hay_horse_source_version
    from core.feed_schedule import build_w1_hay_records
    from core.audit import build_entry

    data = HayAssignmentIn.model_validate(raw_data)
    principal, frozen = await open_stage(db, original=original, operation=operation, session=session)
    source = await resolve_confirmed_hay_source(db, barn_id=original.barn_id, meal_id=data.meal_id,
        reference=data.producer.model_dump(), original_input=data.producer_input, session=session)
    if _json(build_hay_plan(operation=operation, raw_data=raw_data, source=source)) != _json(frozen["plan"]):
        _hold("frozen_plan_changed")
    horse = await _unique(db, "horses", {"id": data.horse_id, "barn_id": original.barn_id}, session)
    if hay_horse_source_version(horse) != data.horse_source_version:
        _hold("horse_source_changed")
    actor = await db.users.find_one({"id": original.actor_id}, {"_id": 0, "full_name": 1}, session=session) or {}

    def records(staged_at):
        plan = frozen["plan"]
        entry = build_entry(action="care.hay_assignment.created", user={"id": original.actor_id},
            barn_id=original.barn_id, resource_type="horse", resource_id=data.horse_id,
            metadata={"receipt_id": plan["receipt_id"], "planned_count": len(plan["occurrences"])})
        entry.update(_id=plan["audit_id"], id=plan["audit_id"])
        return [*[("insert", collection, row) for collection, row in
                  build_w1_hay_records(plan, frozen["digest"], operation, staged_at=staged_at)],
                owed_notice(plan, actor_id=original.actor_id, actor_name=actor.get("full_name"), staged_at=staged_at),
                ("insert", "audit_log", entry)]

    async def no_template_yet():
        # Query-only emptiness is NOT G2 safety. Positive readiness additionally
        # requires canonical uniqueness and every zero-anchor legacy participant.
        prior = await db.task_templates.find({"barn_id": original.barn_id, "feed_horse_id": data.horse_id,
            "feed_template_id": data.meal_id}, session=session).limit(1).to_list(length=1)
        if prior:
            _hold("new_assignment_has_existing_template")
    return await finish_stage(db, original=original, operation=operation, principal=principal, frozen=frozen,
                              source=source, records=records, session=session, view=view, before_write=no_template_yet)


async def prepare_hay_receipt(db, *, original_reader, locator, session, view):
    """Current R1 preparation; no current meal/version requirement or domain replay."""
    require_w1_readiness(db)
    from core import recovery_care_editors as identity
    from core import editor_commands as commands

    principal = await identity.resolve_canonical_principal(db, original=original_reader, session=session)
    prepared = await identity.prepare_care_receipt_read(db, actor={"id": original_reader.actor_id},
        receipt_context={"locator": deepcopy(locator), "principal": original_reader}, session=session)
    try:
        operation = (await commands.read_domain_operation(db, locator=locator, session=session))["scope"]
        frozen = await commands.read_operation_plan(db, **operation, session=session)
        witness = await commands.guard_domain_operation(db, locator=locator, expected_scope=operation,
            expected_plan_digest=frozen["digest"], session=session, view=view)
        proof = await _unique(db, "care_assignment_proofs", {"_id": frozen["plan"]["proof_id"]}, session)
        expected = proof_projection(frozen["plan"], frozen["digest"])
        if (_json(proof.get("operation")) != _json(operation) or _json(proof.get("result")) != _json(expected)
                or proof.get("authorization") is None):
            _hold("canonical_assignment_proof_unconfirmed")
        await identity.revalidate_canonical_principal(db, principal=principal, session=session)
        commands.require_domain_operation_guard(witness, db=db, locator=locator, expected_scope=operation,
            expected_plan_digest=frozen["digest"], session=session, view=view)
        return await identity.finalize_care_receipt_read(db, prepared=prepared, exact_proof=proof, session=session)
    except BaseException:
        identity.discard_care_context(prepared)
        raise


def resolve_hay_decision(db, *, pending, session, outcome):
    """Internal actual-driver outcome only; never accepts request JSON as proof."""
    from core.recovery_care_editors import resolve_care_decision
    return resolve_care_decision(db, pending=pending, session=session, outcome=outcome)


# ---------------------------------------------------------------- reading
# What an instruction says at one moment, worked out from its stored intervals and never stored itself, so it cannot
# go stale when an interval ends with nobody touching the record. Pure: grants nothing, writes nothing.

SCHEDULED, CURRENT, ENDED, UNREADABLE = "scheduled", "current", "ended", "unreadable"


def interval_state(interval, now):
    """One half-open interval, the same bounds ``due_instants`` plans with."""
    start, end = utc(interval["from"]), utc(interval["until"])
    if not start < end:
        _hold("invalid_or_unbounded_interval")
    return SCHEDULED if now < start else CURRENT if now < end else ENDED


def version_says(version, binding):
    """The hay, zone and time one stored version of this meal's instruction gives, or held when any of it is missing,
    badly shaped or another meal's: no reader fills a gap."""
    try:
        content, zone, local_time = version["source"]["content"], version["zone"], version["local_time"]
        hay_type, amount = content["hay_type"], content["hay_lbs"]
        readable = (version[MARKER] == binding and type(amount) in {int, float}
                    and all(type(value) is str and value for value in (hay_type, zone, local_time)))
    except (KeyError, TypeError):
        readable = False
    if not readable:
        _hold("unreadable_version")
    return {"hay_type": hay_type, "hay_lbs": amount, "zone": zone, "local_time": local_time}


def instruction_in_force(intervals, now):
    """(state, interval): the one in force, else the next to start, else the last to end.

    Two in force at once, none at all, or an unreadable one is ``unreadable``: no instruction is guessed. An empty
    list is ``ended`` with no interval: only an end made before the instruction ever started leaves one.
    """
    if type(intervals) is list and not intervals:
        return ENDED, None
    try:
        by_state = {}
        for interval in intervals:
            by_state.setdefault(interval_state(interval, now), []).append(interval)
        if len(by_state.get(CURRENT, [])) > 1 or not by_state:
            return UNREADABLE, None
        if CURRENT in by_state:
            return CURRENT, by_state[CURRENT][0]
        if SCHEDULED in by_state:
            return SCHEDULED, min(by_state[SCHEDULED], key=lambda i: utc(i["from"]))
        return ENDED, max(by_state[ENDED], key=lambda i: utc(i["until"]))
    except (CareAssignmentHeld, KeyError, TypeError):
        return UNREADABLE, None
