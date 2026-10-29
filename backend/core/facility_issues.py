"""Dormant Item02 report plans and receipts; no live issue store or registration.

The source/reader contracts below are server-owned interfaces, not request data,
permission witnesses, native transaction qualification or ready-made bindings.
No implementation is installed by default. Even with a supplied planning
contract, execute stops after the shared frozen plan: this slice cannot write a
canonical issue, task, notice, condition or restriction. A later owner-reviewed
native effect/reader binding and explicit composition are required for use.
"""
import copy
from datetime import datetime, timezone

from fastapi import HTTPException
from core import editor_commands as commands

ADAPTER = "facility_issue_report"
ACTION = "report"
INPUT_FIELDS = frozenset({"target_kind", "target_id", "target_version",
                          "description", "observed_at", "photo_refs"})
TARGET_KINDS = frozenset({"equipment_item", "physical_location"})
PLAN_FIELDS = frozenset({"schema_version", "receipt_id", "proof_id", "barn_id",
                         "reporter_id", "target", "responsibility", "description",
                         "observed_at", "entered_at", "photo_refs"})


def held():
    return HTTPException(409, {"code": "editor_receipt_pending",
                              "message": "The report outcome is unconfirmed. Keep its original operation."})


def unbound():
    return HTTPException(503, {"code": "facility_issue_binding_unavailable",
                              "message": "Current facility report sources or access are not yet bound."})


def _text(value, maximum=256):
    return type(value) is str and bool(value.strip()) and len(value) <= maximum


def _instant(value):
    if not _text(value, 64):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def validate_report(data, *, draft=False):
    """Return a detached closed input; incomplete private drafts remain drafts."""
    if type(data) is not dict or set(data) - INPUT_FIELDS:
        raise ValueError("Unexpected report fields.")
    if not draft and set(data) != INPUT_FIELDS:
        raise ValueError("Incomplete report input.")
    for key in ("target_kind", "target_id", "target_version", "description"):
        if key not in data:
            continue
        value = data[key]
        limit = 4000 if key == "description" else 256
        if type(value) is not str or len(value) > limit or (not draft and not value.strip()):
            raise ValueError("Invalid report field: " + key)
    if "target_kind" in data and data["target_kind"] not in TARGET_KINDS | ({""} if draft else set()):
        raise ValueError("Unknown target kind.")
    if "observed_at" in data and data["observed_at"] is not None:
        if not (draft and data["observed_at"] == "") and not _instant(data["observed_at"]):
            raise ValueError("Observation time needs an explicit offset or unknown value.")
    if "photo_refs" in data:
        refs = data["photo_refs"]
        if type(refs) is not list or len(refs) > 8:
            raise ValueError("Invalid optional photo references.")
        seen = set()
        for ref in refs:
            if (type(ref) is not dict or set(ref) != {"id", "source_version"}
                    or any(not _text(v) for v in ref.values()) or ref["id"] in seen):
                raise ValueError("Invalid or repeated private photo reference.")
            seen.add(ref["id"])
    return copy.deepcopy(data)


def _context(data, scope):
    try:
        locator = scope["receipt_key"]
        expected = commands.domain_receipt_locator(
            original_scope={k: locator[k] for k in ("actor_id", "barn_id")},
            adapter=ADAPTER, action=ACTION, request_id=locator["request_id"])
        if locator != expected or scope["context"] != {
                "adapter": ADAPTER, "subject_id": data["target_id"], "record_id": "new",
                "source_version": data["target_version"]}:
            raise held()
        if not _text(scope["base_version"]) or not _text(scope["fingerprint"], 64):
            raise held()
        return locator
    except (KeyError, TypeError, ValueError) as error:
        raise held() from error


def build_report_plan(data, scope, *, target, responsibility, attachments, entered_at):
    """Validate server source observations; a returned plan grants no authority.

    Callers obtain observations from current owning-domain readers. Plain
    dictionaries, including this result, are never commit/read certificates.
    """
    data = validate_report(data)
    locator = _context(data, scope)
    if (type(target) is not dict or set(target) != {"kind", "id", "barn_id", "source_version", "archived"}
            or target["kind"] != data["target_kind"] or target["id"] != data["target_id"]
            or target["barn_id"] != locator["barn_id"]
            or target["source_version"] != data["target_version"] or target["archived"] is not False):
        raise unbound()
    if (type(responsibility) is not dict or set(responsibility) != {
            "team_id", "barn_id", "target_kind", "target_id", "source_version"}
            or any(not _text(v) for v in responsibility.values())
            or responsibility["barn_id"] != locator["barn_id"]
            or responsibility["target_kind"] != target["kind"]
            or responsibility["target_id"] != target["id"]):
        raise unbound()
    if type(attachments) is not list or len(attachments) != len(data["photo_refs"]):
        raise unbound()
    for ref, observed in zip(data["photo_refs"], attachments):
        if observed != {**ref, "barn_id": locator["barn_id"], "target_kind": target["kind"],
                        "target_id": target["id"], "state": "available"}:
            raise unbound()
    if not _instant(entered_at):
        raise ValueError("Entry time must be an attributable server time.")
    return {"schema_version": 1, "receipt_id": locator["_id"],
            "proof_id": "facility-report:" + locator["_id"],
            "barn_id": locator["barn_id"], "reporter_id": locator["actor_id"],
            "target": copy.deepcopy(target), "responsibility": copy.deepcopy(responsibility),
            "description": data["description"].strip(), "observed_at": data["observed_at"],
            "entered_at": entered_at, "photo_refs": copy.deepcopy(data["photo_refs"])}


def _validate_frozen_plan(scope, frozen):
    try:
        plan = frozen["plan"]
        if type(plan) is not dict or set(plan) != PLAN_FIELDS or type(plan["schema_version"]) is not int:
            raise held()
        data = {"target_kind": plan["target"]["kind"], "target_id": plan["target"]["id"],
                "target_version": plan["target"]["source_version"], "description": plan["description"],
                "observed_at": plan["observed_at"], "photo_refs": plan["photo_refs"]}
        refs = [{**x, "barn_id": plan["barn_id"], "target_kind": plan["target"]["kind"],
                 "target_id": plan["target"]["id"], "state": "available"} for x in plan["photo_refs"]]
        expected = build_report_plan(data, scope, target=plan["target"], responsibility=plan["responsibility"],
                                     attachments=refs, entered_at=plan["entered_at"])
        if expected != plan:
            raise held()
        return plan
    except (KeyError, ValueError, TypeError, HTTPException) as error:
        raise held() from error


def project_issue_receipt(scope, frozen, proof):
    """Closed domain projection after a current owner-authorized proof read.

    This checks association only; callers must not use it as permission or
    durable-effect evidence. The read attempt must finish successfully first.
    """
    plan = _validate_frozen_plan(scope, frozen)
    required = {"operation", "proof_id", "plan_digest", "issue_id", "issue_version", "issue_status"}
    if (type(proof) is not dict or set(proof) != required or proof["operation"] != scope
            or proof["proof_id"] != plan["proof_id"] or proof["plan_digest"] != frozen["digest"]
            or not _text(proof["issue_id"]) or not _text(proof["issue_version"])
            or proof["issue_status"] != "reported"):
        raise held()
    return {"issue_id": proof["issue_id"], "status": "reported", "version": proof["issue_version"]}


class FacilityIssueAdapter:
    """Explicit server composition only; no default source or native binding.

    sources: authorize_report(db,user,context), observe(db,user,data,scope).
    observe returns target/responsibility/attachments from current sources.
    read_attempt(db,user,locator) is an async context manager whose owner
    supplies session, authorize_read(locator), read_issue_proof(scope,frozen),
    and finalize_read(scope,frozen,proof). It must implement the entire current
    authorized view/fence/transaction contract; this module cannot certify it.
    Fixture implementations do not qualify production participants. No execute
    effect callback exists: native report creation stays unavailable here.
    """
    def __init__(self, *, sources=None, read_attempt=None):
        self.sources = sources
        self.read_attempt = read_attempt

    async def authorize(self, db, user, context):
        # No fallback to a primary barn, role name, old actor or client scope.
        if (self.sources is None or type(user) is not dict
                or not _text(user.get("id")) or not _text(user.get("barn_id"))):
            raise unbound()
        await self.sources.authorize_report(db, user, copy.deepcopy(context))

    async def preflight(self, parsed, user, context, base_version):
        data = validate_report(parsed)
        if context != {"adapter": ADAPTER, "subject_id": data["target_id"], "record_id": "new",
                       "source_version": data["target_version"]} or not _text(base_version):
            raise ValueError("Report context does not match the target.")

    async def prepare_report(self, db, parsed, request, user, context, base_version, request_id):
        if self.sources is None:
            raise unbound()
        scope = commands.command_operation(request)
        if (scope["context"] != context or scope["base_version"] != base_version
                or scope["receipt_key"]["request_id"] != request_id):
            raise held()
        data = validate_report(parsed)
        # A fresh check is still preflight, never native commit permission.
        await self.authorize(db, user, context)
        observed = await self.sources.observe(db, user, data, copy.deepcopy(scope))
        if type(observed) is not dict or set(observed) != {"target", "responsibility", "attachments"}:
            raise unbound()
        plan = build_report_plan(data, scope, **observed, entered_at=datetime.now(timezone.utc).isoformat())
        await commands.freeze_operation_plan(db, **scope, candidate_plan=plan)
        # Deliberate hard stop. A frozen plan cannot create/resume real work.
        raise unbound()

    async def receipt_handler(self, db, user, locator, expected_fingerprint=None):
        if self.read_attempt is None:
            raise unbound()
        async with self.read_attempt(db, user, copy.deepcopy(locator)) as attempt:
            await attempt.authorize_read(copy.deepcopy(locator))
            operation = await commands.read_domain_operation(
                db, locator=locator, session=attempt.session, expected_fingerprint=expected_fingerprint)
            scope = operation["scope"]
            frozen = await commands.read_operation_plan(db, **scope, session=attempt.session)
            proof = await attempt.read_issue_proof(copy.deepcopy(scope), copy.deepcopy(frozen))
            result = project_issue_receipt(scope, frozen, proof)
            await attempt.finalize_read(copy.deepcopy(scope), copy.deepcopy(frozen), copy.deepcopy(proof))
            envelope = {"operation": scope, "response": {"state": "completed", "result": result}}
        # Context exit must also succeed before anything can be disclosed.
        return envelope


def register_facility_issue_command(router, *, db, get_current_user, adapter=None):
    """Uncalled opt-in; actual source/reader qualification remains separate."""
    owner = adapter if adapter is not None else FacilityIssueAdapter()

    async def execute(parsed, request, user, context, base_version, request_id):
        await owner.prepare_report(db, parsed, request, user, context, base_version, request_id)

    commands.register_editor_command(
        router, db=db, get_current_user=get_current_user, adapter=ADAPTER, action=ACTION,
        model=dict, data_fields=INPUT_FIELDS, authorize=owner.authorize,
        preflight=owner.preflight, execute=execute, receipt_handler=owner.receipt_handler)
    return owner
