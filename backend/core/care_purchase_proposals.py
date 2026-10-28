"""Owner purchase proposals into care (FF-11-R003; Facilities B7 phase 4).

When an owner marks a recommended supplement, medication or specialized feed
as bought, Facilities records it on the owner's recurring orders and asks Care
to propose it for the horse's care instructions. A proposal is never applied
from an owner's tap: it waits as ``pending_review`` until barn management or
a trainer (the barn's care leads) decides it.

- Only the horse's owner (directly or through a linked owner record) or its
  guardian proposes; riders, lessees and minors do not.
- ``propose()`` is the one call Facilities makes. It is idempotent on the
  Facilities request id: the same id with the same content returns the same
  proposal; with different content it is refused. Facilities never writes
  Care's collections; this module does.
- A care lead ``accept``s or ``decline``s with a reason; a medication is
  barn management's to decide. Accepting records the decision and,
  optionally, which existing care instruction staff set up for it (checked
  to exist in this barn for this horse);
  it never writes a dose, ration or schedule itself. A medication proposal
  can be acknowledged but never becomes an instruction here: dose, timing and
  vet authority stay with the medication order (FF-08-R006, FF-10-R001).
- Owners see supplements by name only; nothing here shows a dose.

Off unless ``CARE_PURCHASE_PROPOSALS_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

ENV = "CARE_PURCHASE_PROPOSALS_ENABLED"
COLLECTION = "care_purchase_proposals"
KINDS = ("supplement", "medication", "specialized_feed")
PENDING, ACCEPTED, DECLINED = "pending_review", "accepted", "declined"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _text(value: Optional[str], limit: int, *, required: bool = True) -> Optional[str]:
    value = (value or "").strip()
    if not value:
        if required:
            raise ValueError("must not be blank")
        return None
    if len(value) > limit:
        raise ValueError(f"must be at most {limit} characters")
    return value


class ProposalIn(BaseModel):
    """What Facilities sends when an owner marks a recommended item bought."""
    model_config = ConfigDict(extra="forbid")
    facilities_request_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    horse_id: str = Field(min_length=1, max_length=128)
    kind: Literal["supplement", "medication", "specialized_feed"]
    item_name: str
    recommendation_id: Optional[str] = Field(default=None, max_length=128)
    note: Optional[str] = None

    @field_validator("item_name")
    @classmethod
    def _item(cls, value: str) -> str:
        return _text(value, 120)

    @field_validator("note")
    @classmethod
    def _note(cls, value: Optional[str]) -> Optional[str]:
        return _text(value, 500, required=False)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["accept", "decline"]
    reason: str
    # Optional: the care instruction staff set up for an accepted supplement
    # or feed, through the owning workflow (the barn's feed setup, or a care
    # task template for this horse).
    linked_instruction_kind: Optional[Literal["feed_template", "task_template"]] = None
    linked_instruction_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        return _text(value, 1000)


def _key(barn_id: str, facilities_request_id: str) -> str:
    raw = json.dumps(["care_purchase_proposal", barn_id, facilities_request_id])
    return "cpp_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _fingerprint(body: ProposalIn) -> str:
    payload = body.model_dump(exclude={"facilities_request_id"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k not in ("_id", "fingerprint")}


def owner_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """What the owner may see: the item by name and the decision state."""
    return {"id": row["id"], "horse_id": row["horse_id"], "kind": row["kind"], "item_name": row["item_name"],
            "state": row["state"], "decided_at": row.get("decided_at")}


async def propose(db, *, barn_id: str, owner: Dict[str, Any], body: ProposalIn,
                  now: Optional[datetime] = None) -> Dict[str, Any]:
    """The one call Facilities makes. Returns {"proposal": owner_view, "replayed": bool}.

    With the lane off it records nothing and says so, so the owner's recurring
    order is still saved on Facilities' side."""
    if not enabled():
        return {"proposal": None, "replayed": False, "care": "off"}
    key = _key(barn_id, body.facilities_request_id)
    fingerprint = _fingerprint(body)
    existing = await db[COLLECTION].find_one({"_id": key})
    if existing is not None:
        if existing.get("fingerprint") != fingerprint or existing.get("owner_user_id") != owner.get("id"):
            raise HTTPException(409, {"code": "care_proposal_request_reused",
                                      "message": "That request id was already used for a different item."})
        return {"proposal": owner_view(existing), "replayed": True}
    horse = await db.horses.find_one({"id": body.horse_id, "barn_id": barn_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    if not await speaks_for_horse(db, owner, horse, barn_id):
        raise HTTPException(403, "Only the horse's owner or guardian can propose care from a purchase")
    from core.minor_communication import resolve_minor_recipients
    if await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[owner["id"]]):
        raise HTTPException(403, "A minor's purchase is proposed by their guardian")
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    row = {"_id": key, "id": key, "barn_id": barn_id, "horse_id": body.horse_id, "owner_user_id": owner["id"],
           "kind": body.kind, "item_name": body.item_name, "note": body.note,
           "source": {"system": "facilities", "request_id": body.facilities_request_id,
                      "recommendation_id": body.recommendation_id},
           "state": PENDING, "fingerprint": fingerprint, "created_at": stamp,
           "decided_at": None, "decided_by": None, "decision_reason": None, "linked_instruction": None}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same request raced in; answer as its replay
        return await propose(db, barn_id=barn_id, owner=owner, body=body, now=now)
    return {"proposal": owner_view(row), "replayed": False}


async def speaks_for_horse(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """The horse's owner (by user id or by an owner record linked to them) or
    its guardian. Riders and lessees do not change a horse's care."""
    from core import leasee_grants as owners
    uid = user.get("id")
    if not uid:
        return False
    if owners.is_owner_of(user, horse):
        return True
    if uid == horse.get("guardian_user_id") or uid in (horse.get("guardian_user_ids") or []):
        return True
    from routes.backlog import _owner_link_ids_for_user  # the owner portal's own resolution
    linked = set(await _owner_link_ids_for_user(db, user, barn_id))
    if not linked:
        return False
    named = {horse.get("owner_id"), horse.get("primary_owner_id"), *(horse.get("secondary_owner_ids") or [])}
    return bool(linked & {n for n in named if n})


async def status_for(db, *, barn_id: str, owner_user_id: str, facilities_request_id: str) -> Optional[Dict[str, Any]]:
    """Facilities reads a proposal's state by its own request id, for the owner who made it."""
    row = await db[COLLECTION].find_one({"_id": _key(barn_id, facilities_request_id),
                                          "owner_user_id": owner_user_id}, {"_id": 0})
    return owner_view(row) if row else None


async def pending(db, *, barn_id: str, management: bool) -> List[Dict[str, Any]]:
    """Pending proposals for review. Medication is barn management's alone."""
    query: Dict[str, Any] = {"barn_id": barn_id, "state": PENDING}
    if not management:
        query["kind"] = {"$ne": "medication"}
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", 1).to_list(200)
    return [public(r) for r in rows]


async def _verified_link(db, *, barn_id: str, horse_id: str, kind: str, link_id: str) -> Dict[str, Any]:
    """The instruction is live for this horse in this barn: an active care task
    template naming the horse, or a barn meal this horse is on (its active
    feed task template, core/feed_schedule.py)."""
    if kind == "task_template":
        query: Dict[str, Any] = {"id": link_id, "barn_id": barn_id, "linked_horse_ids": horse_id, "active": True}
    else:
        query = {"barn_id": barn_id, "feed_template_id": link_id, "feed_horse_id": horse_id, "active": True}
    if not await db.task_templates.find_one(query, {"_id": 0, "id": 1}):
        raise HTTPException(422, {"code": "care_proposal_link_not_found",
                                  "message": "That care instruction was not found for this horse in this barn."})
    return {"kind": kind, "id": link_id}


async def decide(db, *, barn_id: str, proposal_id: str, user: Dict[str, Any], body: DecisionIn,
                 management: bool, now: Optional[datetime] = None) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"_id": proposal_id, "barn_id": barn_id})
    if row is None:
        raise HTTPException(404, "Proposal not found")
    if row["kind"] == "medication" and not management:
        raise HTTPException(403, "Barn management decides a medication an owner bought")
    target = ACCEPTED if body.decision == "accept" else DECLINED
    # Validate the request itself first, so a replay can never bypass it.
    if body.linked_instruction_id or body.linked_instruction_kind:
        if body.decision != "accept":
            raise HTTPException(422, "Only an accepted proposal links a care instruction.")
        if row["kind"] == "medication":
            raise HTTPException(422, {"code": "care_proposal_medication_not_linked",
                                      "message": "A medication becomes an instruction only through its "
                                                 "medication order, with its source and dose."})
        if not (body.linked_instruction_id and body.linked_instruction_kind):
            raise HTTPException(422, "Name both the instruction kind and its id.")
    wanted_link = ({"kind": body.linked_instruction_kind, "id": body.linked_instruction_id}
                   if body.linked_instruction_id else None)
    if row["state"] != PENDING:
        same = (row["state"] == target and (row.get("decided_by") or {}).get("user_id") == user["id"]
                and row.get("linked_instruction") == wanted_link and row.get("decision_reason") == body.reason)
        if same:
            return {"proposal": public(row), "replayed": True}
        raise HTTPException(409, {"code": "care_proposal_already_decided",
                                  "message": f"This proposal was already {row['state']}."})
    linked = (await _verified_link(db, barn_id=barn_id, horse_id=row["horse_id"], kind=wanted_link["kind"],
                                   link_id=wanted_link["id"]) if wanted_link else None)
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    update = {"state": target, "decided_at": stamp, "decision_reason": body.reason, "linked_instruction": linked,
              "decided_by": {"user_id": user["id"], "name": user.get("full_name") or user.get("email"),
                             "role": user.get("role")}}
    moved = await db[COLLECTION].update_one({"_id": proposal_id, "barn_id": barn_id, "state": PENDING},
                                            {"$set": update})
    if not moved.matched_count:
        current = await db[COLLECTION].find_one({"_id": proposal_id})
        raise HTTPException(409, {"code": "care_proposal_already_decided",
                                  "message": f"This proposal was already {(current or {}).get('state')}."})
    return {"proposal": public({**row, **update}), "replayed": False}
