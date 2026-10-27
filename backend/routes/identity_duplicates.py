"""routes/identity_duplicates.py — controlled duplicate-identity review
(FF-02-R008). See core/identity_duplicates.py.

All routes 404 unless ``IDENTITY_FEATURES`` names ``duplicate_review``.

Intake (super_admin, platform_admin, support_admin on a privileged session):
  GET  /admin/identity/duplicate-cases?status=open
  POST /admin/identity/duplicate-cases                    open a case
  GET  /admin/identity/duplicate-cases/{id}               case plus a live impact preview
  POST /admin/identity/duplicate-cases/{id}/evidence
  POST /admin/identity/duplicate-cases/{id}/challenge     challenge a decision
  POST /admin/identity/duplicate-cases/{id}/withdraw      an open case raised in error

Decision (super_admin, platform_admin; every decision also needs a fresh step-up):
  POST /admin/identity/duplicate-cases/{id}/decision      keep_separate | plan_alias
                                                          | uphold | reverse
No route merges, deletes or rewrites an account.
"""
from __future__ import annotations

import uuid
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import identity_duplicates as idd
from core import privileged_session
from core.permissions import require_platform_role

BASE = "/admin/identity/duplicate-cases"


class OpenIn(BaseModel):
    candidate_user_ids: List[str] = Field(..., min_length=idd.MIN_CANDIDATES, max_length=idd.MAX_CANDIDATES)
    reason: str = Field(..., min_length=1, max_length=1000)


class EvidenceIn(BaseModel):
    kind: str = Field(..., min_length=1, max_length=60)
    note: str = Field(..., min_length=1, max_length=2000)
    reference: Optional[str] = Field(None, max_length=500)
    expected_revision: int = Field(..., ge=0)


class ReasonIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)
    expected_revision: int = Field(..., ge=0)


class DecisionIn(BaseModel):
    action: Literal["keep_separate", "plan_alias", "uphold", "reverse"]
    reason: str = Field(..., min_length=1, max_length=1000)
    expected_revision: int = Field(..., ge=0)
    survivor_user_id: Optional[str] = Field(None, max_length=100)
    alias_user_ids: Optional[List[str]] = Field(None, max_length=idd.MAX_CANDIDATES)
    impact_reviewed: bool = False


def _clean(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value or None


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["identity-duplicates"])

    def _require_intake(user) -> None:
        if not idd.enabled():
            raise HTTPException(404, "Not found")
        require_platform_role(user, *idd.INTAKE_ROLES)

    def _require_reviewer(user) -> None:
        if not idd.enabled():
            raise HTTPException(404, "Not found")
        require_platform_role(user, *idd.REVIEWER_ROLES)

    async def _load(case_id: str):
        row = await db[idd.COLLECTION].find_one({"id": case_id}, {"_id": 0})
        if not row:
            raise HTTPException(404, "Case not found")
        return row

    async def _write(row, changes, entry, *, push=None):
        update = {"$set": changes, "$inc": {"revision": 1}, "$push": {"history": entry, **(push or {})}}
        result = await db[idd.COLLECTION].update_one(
            {"id": row["id"], "status": row["status"], "revision": row.get("revision", 0)}, update)
        if result.matched_count != 1:
            raise HTTPException(409, "This case changed. Reload it and try again.")
        return idd.view(await db[idd.COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))

    def _check_revision(row, expected: int) -> None:
        if row.get("revision", 0) != expected:
            raise HTTPException(409, "This case changed. Reload it and try again.")

    @router.get(BASE)
    async def queue(status: str = idd.OPEN, user=Depends(get_current_user)):
        _require_intake(user)
        if status not in idd.STATUSES:
            raise HTTPException(422, f"status must be one of: {', '.join(idd.STATUSES)}")
        rows = await db[idd.COLLECTION].find({"status": status}, {"_id": 0}).sort("created_at", 1).to_list(500)
        return {"items": [idd.view(r) for r in rows], "count": len(rows)}

    @router.post(BASE)
    async def open_case(body: OpenIn, request: Request, user=Depends(get_current_user)):
        _require_intake(user)
        ids = [i.strip() for i in body.candidate_user_ids if i and i.strip()]
        if len(set(ids)) != len(ids) or not idd.MIN_CANDIDATES <= len(ids) <= idd.MAX_CANDIDATES:
            raise HTTPException(422, f"Name {idd.MIN_CANDIDATES} to {idd.MAX_CANDIDATES} different accounts.")
        if user.get("id") in ids:
            raise HTTPException(403, "A reviewer cannot open a case about their own account.")
        reason = _clean(body.reason)
        if not reason:
            raise HTTPException(422, "A reason is required.")
        users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "password_hash": 0}).to_list(len(ids))
        found = {u["id"]: u for u in users}
        missing = [i for i in ids if i not in found]
        if missing:
            raise HTTPException(404, f"Account not found: {', '.join(missing)}")
        key = sorted(ids)
        active = await db[idd.COLLECTION].find_one(
            {"candidate_key": key, "status": {"$in": [idd.OPEN, idd.CHALLENGED, idd.ALIAS_PLANNED]}},
            {"_id": 0, "id": 1})
        if active:
            raise HTTPException(409, f"A case for these accounts is already active: {active['id']}")
        now = idd.now_utc()
        snapshots = [idd.snapshot(found[i]) for i in ids]
        row = {
            "id": f"idc_{uuid.uuid4().hex[:16]}",
            "status": idd.OPEN,
            "revision": 0,
            "candidate_user_ids": ids,
            "candidate_key": key,
            "candidate_snapshots": snapshots,
            "signals": idd.signals(snapshots),
            "conflicts": idd.conflicts(snapshots),
            "evidence": [],
            "reason": reason,
            "opened_by": user["id"],
            "created_at": idd.iso(now),
            "updated_at": idd.iso(now),
            "history": [idd.history_entry("opened", user["id"], now, before=None, after=idd.OPEN, reason=reason)],
        }
        await db[idd.COLLECTION].insert_one(dict(row))
        await audit.record(action="identity_duplicate.opened", user=user, request=request,
                           resource_type="identity_duplicate_case", resource_id=row["id"],
                           metadata={"candidates": len(ids)})
        return idd.view(row)

    @router.get(BASE + "/{case_id}")
    async def detail(case_id: str, user=Depends(get_current_user)):
        _require_intake(user)
        row = await _load(case_id)
        return {**idd.view(row), "impact": await idd.impact(db, row["candidate_user_ids"])}

    @router.post(BASE + "/{case_id}/evidence")
    async def add_evidence(case_id: str, body: EvidenceIn, request: Request, user=Depends(get_current_user)):
        _require_intake(user)
        kind = (body.kind or "").strip().lower()
        if kind in idd.SIGNAL_KINDS:
            raise HTTPException(422, "A shared email, name or phone is a signal, not evidence.")
        if kind not in idd.EVIDENCE_KINDS:
            raise HTTPException(422, f"kind must be one of: {', '.join(idd.EVIDENCE_KINDS)}")
        note = _clean(body.note)
        if not note:
            raise HTTPException(422, "Describe the evidence.")
        row = await _load(case_id)
        if row["status"] not in idd.EVIDENCE_OPEN:
            raise HTTPException(409, f"This case is {row['status']}; evidence cannot be added.")
        _check_revision(row, body.expected_revision)
        now = idd.now_utc()
        item = {"id": f"ide_{uuid.uuid4().hex[:12]}", "kind": kind, "note": note,
                "reference": _clean(body.reference), "added_by": user["id"], "added_at": idd.iso(now)}
        result = await _write(row, {"updated_at": idd.iso(now)},
                              idd.history_entry("evidence_added", user["id"], now, before=row["status"],
                                                after=row["status"], evidence_id=item["id"], kind=kind),
                              push={"evidence": item})
        await audit.record(action="identity_duplicate.evidence_added", user=user, request=request,
                           resource_type="identity_duplicate_case", resource_id=case_id, metadata={"kind": kind})
        return result

    @router.post(BASE + "/{case_id}/decision")
    async def decide(case_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        _require_reviewer(user)
        privileged_session.enforce_step_up(user)
        row = await _load(case_id)
        if user.get("id") in row["candidate_user_ids"]:
            raise HTTPException(403, "A reviewer cannot decide a case about their own account.")
        _check_revision(row, body.expected_revision)
        reason = _clean(body.reason)
        if not reason:
            raise HTTPException(422, "A reason is required.")
        now = idd.now_utc()
        status, action = row["status"], body.action
        changes = {"updated_at": idd.iso(now)}
        extra = {}
        push = None
        if action in ("keep_separate", "plan_alias"):
            if status != idd.OPEN:
                raise HTTPException(409, f"This case is {status}; reverse its decision before deciding again.")
            decision = {"action": action, "reviewer_user_id": user["id"], "decided_at": idd.iso(now), "reason": reason}
            if action == "keep_separate":
                target = idd.KEPT_SEPARATE
            else:
                candidates = row["candidate_user_ids"]
                survivor = _clean(body.survivor_user_id)
                aliases = [a.strip() for a in (body.alias_user_ids or []) if a and a.strip()]
                if survivor not in candidates:
                    raise HTTPException(422, "Name the surviving account from the case's candidates.")
                if (not aliases or len(set(aliases)) != len(aliases) or survivor in aliases
                        or not set(aliases) <= set(candidates)):
                    raise HTTPException(422, "Name one or more other candidates as aliases of the survivor.")
                if not row.get("evidence"):
                    raise HTTPException(422, "An alias plan needs recorded evidence; shared details are not proof.")
                if body.impact_reviewed is not True:
                    raise HTTPException(422, "Review the impact preview and confirm it before planning an alias.")
                target = idd.ALIAS_PLANNED
                decision.update({"survivor_user_id": survivor, "alias_user_ids": aliases,
                                 "impact_at_decision": await idd.impact(db, candidates),
                                 "evidence_ids": [e["id"] for e in row["evidence"]],
                                 "execution": idd.EXECUTION_UNAVAILABLE})
                extra = {"survivor_user_id": survivor, "alias_user_ids": aliases}
            changes.update({"status": target, "decision": decision})
        elif action == "uphold":
            if status != idd.CHALLENGED:
                raise HTTPException(409, f"This case is {status}; only a challenged decision can be upheld.")
            target = row.get("challenged_from")
            if target not in idd.DECIDED:
                raise HTTPException(409, "The challenged decision could not be found.")
            changes.update({"status": target, "challenged_from": None})
        else:  # reverse
            if status not in idd.DECIDED + (idd.CHALLENGED,):
                raise HTTPException(409, f"This case is {status}; there is no decision to reverse.")
            target = idd.OPEN
            changes.update({"status": idd.OPEN, "decision": None, "challenged_from": None})
            push = {"reversed_decisions": {**(row.get("decision") or {}), "reversed_by": user["id"],
                                           "reversed_at": idd.iso(now), "reversal_reason": reason}}
        entry = idd.history_entry(action, user["id"], now, before=status, after=target, reason=reason, **extra)
        result = await _write(row, changes, entry, push=push)
        await audit.record(action=f"identity_duplicate.{action}", user=user, request=request,
                           resource_type="identity_duplicate_case", resource_id=case_id,
                           metadata={"from_status": status, "to_status": target})
        return result

    @router.post(BASE + "/{case_id}/challenge")
    async def challenge(case_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        _require_intake(user)
        row = await _load(case_id)
        if row["status"] not in idd.DECIDED:
            raise HTTPException(409, f"This case is {row['status']}; only a decision can be challenged.")
        _check_revision(row, body.expected_revision)
        reason = _clean(body.reason)
        if not reason:
            raise HTTPException(422, "A reason is required.")
        now = idd.now_utc()
        result = await _write(row, {"status": idd.CHALLENGED, "challenged_from": row["status"],
                                    "updated_at": idd.iso(now)},
                              idd.history_entry("challenged", user["id"], now, before=row["status"],
                                                after=idd.CHALLENGED, reason=reason))
        await audit.record(action="identity_duplicate.challenged", user=user, request=request,
                           resource_type="identity_duplicate_case", resource_id=case_id)
        return result

    @router.post(BASE + "/{case_id}/withdraw")
    async def withdraw(case_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        _require_intake(user)
        row = await _load(case_id)
        if row["status"] != idd.OPEN:
            raise HTTPException(409, f"This case is {row['status']}; only an open case can be withdrawn.")
        _check_revision(row, body.expected_revision)
        reason = _clean(body.reason)
        if not reason:
            raise HTTPException(422, "A reason is required.")
        now = idd.now_utc()
        result = await _write(row, {"status": idd.WITHDRAWN, "updated_at": idd.iso(now)},
                              idd.history_entry("withdrawn", user["id"], now, before=idd.OPEN,
                                                after=idd.WITHDRAWN, reason=reason))
        await audit.record(action="identity_duplicate.withdrawn", user=user, request=request,
                           resource_type="identity_duplicate_case", resource_id=case_id)
        return result

    return router
