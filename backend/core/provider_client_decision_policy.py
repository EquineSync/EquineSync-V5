"""Current-authority owner and provider decisions on client requests (FF-26-R008).

Behind ``PROVIDER_FEATURES=client_decision_guard``; unset, the legacy route
code runs unchanged. On, the three terminal writers share one rule:

* **Approve** goes through the reviewed publication core in
  ``provider_client_decisions`` (PCL01-A). This module is its concrete,
  server-built authority adapter: the approving owner and the provider must be
  current principals (``account_memberships.principal_is_current``), the
  provider must still hold a provider role, the request must still be pending
  and addressed to this owner, and the owner must own every selected horse at
  the moment of commit. The core fences every row it read, writes the grants,
  the viewer list and the request in one snapshot transaction, and refuses if
  anything changed since review. Nothing is granted on a partial selection.
* **Decline** (owner) and **cancel** (provider) are conditional writes in one
  transaction over the same request and actor rows, so exactly one terminal
  writer wins a race; a loser gets 409 and changes nothing.
* A repeat of the **same operation** (lost response) returns the stored
  outcome without a second effect. A different operation on a decided request
  is a conflict.
* The provider's inbox notice and the audit entries run only after a confirmed
  commit, once per decision, and their outcome is recorded on the request as
  ``decision_effects`` (``recorded``/``failed``/``skipped_recipient_not_current``).
  A notice is never sent to a provider who is no longer current: a past
  approval grants no new delivery authority.

The level-B command consumers in ``provider_client_decision_commands`` stay
dormant; they need the shared claim, selected-horse and notice contracts that
other owners have not bound yet.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import audit
from core import horse_ledger_grants as hlg
from core import leasee_grants as fd08
from core import provider_client_decisions as approval
from core import provider_client_requests as pcr
from core.account_memberships import principal_is_current
from core.provider_access import is_provider_user

CONTRACT_ID = "provider-client-owner-decision:v1"
SOURCES = ("FD-2026-09-28-38 item 3", "FF-26-R008 current authority")
DECISION = "pcl_terminal_decision"
EFFECTS = "decision_effects"

PRINCIPAL_FIELDS = ("id", "role", "disabled", "status", "account_status", "role_status")
PROVIDER_FIELDS = PRINCIPAL_FIELDS + ("email",)
REQUEST_FIELDS = ("owner_user_id", "provider_user_id", "status", "expires_at", approval.PROOF)
TERMINAL_FIELDS = REQUEST_FIELDS + (DECISION,)
HORSE_FIELDS = ("barn_id", "lifecycle_state", hlg.LISTING_FIELD) + fd08.OWNER_FIELDS + fd08.OWNER_LIST_FIELDS
GRANT_FIELDS = ("horse_id", "grantee_user_id", "grant_type", "category", "status",
                "starts_at", "ends_at", "redactions", "scope", "history")
PROOF_READ_FIELDS = frozenset({"version", "action", "request_id", "horse_ids",
                               "decision_checked_at", "grants"})
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


class Refused(approval.ContractError):
    """A policy refusal with a client-safe message; nothing was written."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def clock() -> datetime:
    return datetime.now(timezone.utc)


def operation_id(value: Optional[str]) -> str:
    if value is None:
        return f"pco_{uuid.uuid4().hex}"
    if not isinstance(value, str) or not _OPERATION.fullmatch(value):
        raise HTTPException(422, "operation_id must be 8 to 80 letters, digits, '-' or '_'.")
    return value


def _current(values: Dict[str, Any], row_id: str) -> bool:
    return principal_is_current({**values, "id": row_id})


async def _observe(view, collection, row_id, fields, missing: Refused):
    try:
        return await view.observe(collection, row_id, fields)
    except approval.ContractError:
        raise missing from None


async def _reusable_grant(view, horse_id: str, provider_id: str, now: datetime):
    """An effective active provider grant this provider already holds."""
    rows = await view._db[approval.GRANTS].find(
        {"horse_id": horse_id, "grantee_user_id": provider_id, "grant_type": hlg.GRANT_TYPE,
         "category": "provider", "status": hlg.STATUS_ACTIVE},
        {"_id": 0, "id": 1}, session=view._session,
    ).sort("id", 1).to_list(length=20)
    for row in rows:
        if not isinstance(row.get("id"), str):
            continue
        observed = await view.observe(approval.GRANTS, row["id"], GRANT_FIELDS)
        try:
            approval._bounds(observed.values.get("starts_at"), observed.values.get("ends_at"), now)
        except approval.ContractError:
            continue
        return observed
    return None


def _new_grant_terms(*, horse_id, horse, actor_id, provider_id, provider, request_id):
    # Static terms only; the publication core adds identity, times and history.
    return approval._json({
        "barn_id": horse.get("barn_id"),
        "horse_id": horse_id,
        "grant_type": hlg.GRANT_TYPE,
        "category": "provider",
        "grantee_user_id": provider_id,
        "grantee_email": (provider.get("email") or "").strip().lower() or None,
        "granted_by_user_id": actor_id,
        "granted_by_role": "owner",
        "status": hlg.STATUS_ACTIVE,
        "scope": list(hlg.SCOPE),
        "redactions": [],
        "listing_state_at_grant": hlg.listing_state(horse),
        "ends_at": None,
        "note": f"Approved client request {request_id}",
        "retained_after_revocation": dict(hlg.RETAINED_AFTER_REVOCATION),
        "revoked_at": None,
        "revoked_by_user_id": None,
        "revoke_reason": None,
    })


class OwnerApprovalPolicy:
    """The concrete AuthorityAdapter for owner approval; read-only evaluators."""

    contract_id = CONTRACT_ID

    async def approval(self, view, intent, now):
        not_found = Refused(404, "Request not found")
        actor = await _observe(view, "users", intent.actor_id, PRINCIPAL_FIELDS, not_found)
        request = await _observe(view, approval.REQUESTS, intent.request_id, REQUEST_FIELDS, not_found)
        provider = await _observe(view, "users", intent.provider_id, PROVIDER_FIELDS,
                                  Refused(409, "The provider's account no longer exists."))
        values = request.values
        if values.get("owner_user_id") != intent.actor_id or values.get("provider_user_id") != intent.provider_id:
            raise not_found
        if not _current(actor.values, intent.actor_id):
            raise Refused(403, "Your account cannot approve requests right now.")
        if values.get("status") != pcr.STATUS_PENDING or values.get(approval.PROOF) is not None:
            raise Refused(409, f"This request is {values.get('status')}.")
        if values.get("expires_at") and approval._utc(now) > approval._time(values["expires_at"]):
            raise Refused(409, "This request has expired; ask the provider to send it again.")
        if not _current(provider.values, intent.provider_id) or not is_provider_user(provider.values):
            raise Refused(409, "This provider's account can no longer receive access.")
        bindings = [approval.Binding("actor", actor), approval.Binding("provider", provider),
                    approval.Binding("request", request)]
        grants = []
        for horse_id in intent.horse_ids:
            not_owned = Refused(403, f"You do not own horse {horse_id}.")
            horse = await _observe(view, "horses", horse_id, HORSE_FIELDS, not_owned)
            if not fd08.is_owner_of({"id": intent.actor_id}, horse.values):
                raise not_owned
            if horse.values.get("lifecycle_state") == "merged":   # FF-06-R005: a card opened before the merge
                raise Refused(409, "That horse was merged into another profile. Choose that one.")
            bindings.append(approval.Binding("horse:" + horse_id, horse))
            reuse = await _reusable_grant(view, horse_id, intent.provider_id, now)
            if reuse is not None:
                bindings.append(approval.Binding("grant:" + reuse.row_id, reuse))
                grants.append(approval.GrantPlan(horse_id, reuse_id=reuse.row_id))
            else:
                grants.append(approval.GrantPlan(horse_id, terms_json=_new_grant_terms(
                    horse_id=horse_id, horse=horse.values, actor_id=intent.actor_id,
                    provider_id=intent.provider_id, provider=provider.values,
                    request_id=intent.request_id)))
        return approval.Authority(
            action=approval.ACTION, actor_id=intent.actor_id, request_id=intent.request_id,
            addressed_owner_id=intent.addressed_owner_id, provider_id=intent.provider_id,
            horse_ids=intent.horse_ids, accepted_sources=SOURCES, bindings=tuple(bindings),
            grants=tuple(grants))

    async def proof_access(self, view, reader_id, request_id, now):
        not_found = Refused(404, "Request not found")
        reader = await _observe(view, "users", reader_id, PRINCIPAL_FIELDS, not_found)
        request = await _observe(view, approval.REQUESTS, request_id,
                                 ("owner_user_id", "provider_user_id"), not_found)
        parties = {request.values.get("owner_user_id"), request.values.get("provider_user_id")}
        if reader_id not in parties:
            raise not_found
        if not _current(reader.values, reader_id):
            raise Refused(403, "Your account cannot read this decision right now.")
        return approval.ProofAccess(
            action=approval.READ_ACTION, reader_id=reader_id, request_id=request_id,
            accepted_sources=SOURCES, bindings=(approval.Binding("reader", reader),
                                                approval.Binding("request", request)),
            fields=PROOF_READ_FIELDS)


POLICY = OwnerApprovalPolicy()


def _refusal(error: BaseException) -> Optional[HTTPException]:
    """A definite no-effect refusal raised inside an aborted transaction."""
    if isinstance(error, Refused):
        return HTTPException(error.status, error.message)
    if isinstance(error, approval.ContractError):
        return HTTPException(409, "This request changed. Reload it and try again.")
    return None


def _unknown(op: str) -> HTTPException:
    return HTTPException(503, (
        "We could not confirm this decision. Reload the request before trying again; "
        f"retrying with operation {op} cannot apply it twice."))


async def approve(db, *, user, request_id: str, horse_ids: List[str], op: str):
    """Returns (request row, created) or raises HTTPException."""
    row = await db[pcr.COLLECTION].find_one({"id": request_id, "owner_user_id": user["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    try:
        intent = approval.Intent(op, user["id"], request_id, user["id"],
                                 row.get("provider_user_id") or "", tuple(horse_ids))
    except approval.ContractError:
        raise HTTPException(422, "Choose at least one of your horses by its id.") from None
    if row.get(approval.PROOF) is not None:
        return await _replayed_approval(db, row, intent, op)
    try:
        reviewed = await approval.read_approval_source(db, adapter=POLICY, intent=intent, clock=clock)
    except Exception as error:
        refusal = _refusal(error)
        if refusal is None:
            raise HTTPException(503, "Requests are temporarily unavailable. Nothing was changed.") from None
        raise refusal from None
    try:
        result = await approval.publish_owner_approval(db, adapter=POLICY, reviewed=reviewed, clock=clock)
    except approval.OutcomeUnknown as error:
        refusal = _refusal(error.__context__)
        if refusal is not None:
            raise refusal from None
        current = await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0})
        if current and current.get(approval.PROOF) is not None:
            return await _replayed_approval(db, current, intent, op)
        raise _unknown(op) from None
    updated = await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if result.get("outcome") != "committed":
        # Another approval operation committed first (a double submit with two
        # operation ids): its outcome stands and this one changed nothing.
        raise HTTPException(409, f"This request is {(updated or row).get('status')}.")
    return updated, True


async def _replayed_approval(db, row, intent, op):
    try:
        result = await approval.read_approval_proof(db, adapter=POLICY, reader_id=intent.actor_id,
                                                    intent=intent, clock=clock)
    except approval.OutcomeUnknown as error:
        refusal = _refusal(error.__context__)
        if refusal is not None:
            raise refusal from None
        raise _unknown(op) from None
    if result["outcome"] != "committed":
        raise HTTPException(409, f"This request is {row.get('status')}.")
    return row, False


async def terminal(db, *, action: str, user, request_id: str, op: str):
    """Decline (addressed owner) or cancel (requesting provider).

    Returns (request row, created) or raises HTTPException.
    """
    if action not in ("decline", "cancel"):
        raise ValueError(action)
    party = "owner_user_id" if action == "decline" else "provider_user_id"
    status = pcr.STATUS_DECLINED if action == "decline" else pcr.STATUS_CANCELLED
    actor_id = user["id"]

    async def run(session):
        view = approval.ReadView(db, session)
        now = clock()
        not_found = Refused(404, "Request not found")
        actor = await _observe(view, "users", actor_id, PRINCIPAL_FIELDS, not_found)
        request = await _observe(view, approval.REQUESTS, request_id, TERMINAL_FIELDS, not_found)
        values = request.values
        if values.get(party) != actor_id:
            raise not_found
        if not _current(actor.values, actor_id):
            raise Refused(403, f"Your account cannot {action} requests right now.")
        prior = values.get(DECISION)
        if (isinstance(prior, dict) and prior.get("operation_id") == op
                and prior.get("actor_id") == actor_id and prior.get("action") == action):
            return False
        if values.get("status") != pcr.STATUS_PENDING or values.get(approval.PROOF) is not None:
            raise Refused(409, f"This request is {values.get('status')}.")
        if action == "decline" and values.get("expires_at") and now > approval._time(values["expires_at"]):
            raise Refused(409, "This request has expired; ask the provider to send it again.")
        await approval._fence(view, (approval.Binding("actor", actor), approval.Binding("request", request)))
        ts = now.isoformat()
        record = {"version": 1, "action": action, "operation_id": op, "actor_id": actor_id,
                  "decided_at": ts, "contract": CONTRACT_ID}
        stamp = {"decided_at": ts} if action == "decline" else {"cancelled_at": ts}
        row = view.require_observed(request)
        result = await db[approval.REQUESTS].update_one(
            {"_id": row["_id"], "status": pcr.STATUS_PENDING, approval.PROOF: {"$exists": False},
             DECISION: {"$exists": False}},
            {"$set": {"status": status, "updated_at": ts, DECISION: record, **stamp}},
            session=session)
        if result.matched_count != 1:
            raise approval.ContractError("Another terminal writer won.")
        return True

    try:
        created = await approval._transaction(db, run)
    except Exception as error:
        refusal = _refusal(error)
        if refusal is not None:
            raise refusal from None
        current = await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0})
        prior = (current or {}).get(DECISION) or {}
        if prior.get("operation_id") == op and prior.get("actor_id") == actor_id:
            return current, False
        raise _unknown(op) from None
    return await db[pcr.COLLECTION].find_one({"id": request_id}, {"_id": 0}), created


def committed_decision(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The guarded decision that committed on this request, if any."""
    proof = (row or {}).get(approval.PROOF)
    if isinstance(proof, dict) and proof.get("operation_id"):
        return {"action": "approve", "operation_id": proof["operation_id"], "actor_id": proof.get("actor_id"),
                "field": approval.PROOF}
    record = (row or {}).get(DECISION)
    if isinstance(record, dict) and record.get("operation_id"):
        return {"action": record.get("action"), "operation_id": record["operation_id"],
                "actor_id": record.get("actor_id"), "field": DECISION}
    return None


async def claim_effects(db, *, row: Dict[str, Any], now: datetime) -> Optional[Dict[str, str]]:
    """Exactly one caller runs the committed decision's notice and audit effects.

    Only the operation that actually committed can be claimed, whichever
    request carries it; returns that decision, or None if already claimed.
    """
    decision = committed_decision(row)
    if decision is None:
        return None
    op = decision["operation_id"]
    result = await db[pcr.COLLECTION].update_one(
        {"id": row["id"], EFFECTS: {"$exists": False}, decision["field"] + ".operation_id": op},
        {"$set": {EFFECTS: {"operation_id": op, "state": "claimed", "claimed_at": now.isoformat()}}})
    return decision if result.matched_count == 1 else None


async def record_effects(db, *, request_id: str, op: str, effects: Dict[str, str]) -> None:
    await db[pcr.COLLECTION].update_one(
        {"id": request_id, EFFECTS + ".operation_id": op},
        {"$set": {**{f"{EFFECTS}.{k}": v for k, v in effects.items()}, f"{EFFECTS}.state": "done"}})


async def provider_is_current(db, provider_id: Optional[str]) -> bool:
    if not provider_id:
        return False
    row = await db.users.find_one({"id": provider_id}, {"_id": 0, **{f: 1 for f in PRINCIPAL_FIELDS}})
    return principal_is_current(row)


async def required_audit(**kwargs) -> str:
    try:
        await audit.record_required(**kwargs)
        return "recorded"
    except Exception:
        return "failed"
