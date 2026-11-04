"""Horse documents: source dates on upload and a barn review queue (FF-10-R007, slice 3).

With ``CARE_DOCUMENT_REVIEW_ENABLED`` on (lead rulings of 3 Nov 2026), on ``horse_documents`` only, additively:

* An upload, the REST upload intent or the editor attach, gives the source date ``issued_at`` and either an
  ``expires_at`` or ``expiry: "unknown"``. Nothing is defaulted. A new upload awaits review: ``review.state`` is
  ``awaiting``.
* ``GET /documents/review-queue`` lists the uploaded documents awaiting review on the barn's current horses, oldest
  first, for those ``may_review`` lets review that horse. A horse whose owner removed the reader, or that the reader
  owns (an owner never reviews their own horse's document), is left out. Documents uploaded before the switch went on carry no review and are not queued.
  They read "not reviewed", and staff may accept one from its row.
* Accepting (the ``document_editor_review`` editor command, with a receipt) records who reviewed it, when, and the
  version accepted (its upload time and content hash), over the version read. It never changes ``status``, so every
  reader, download, share, export and retention rule is unchanged. Acceptance is not a lock: the existing decline
  and revoke still apply, and the acceptance stays on the row as its history.
* Accepting means the document was received and its dates are recorded. It is not a clinical conclusion about the
  horse, so the clinical-qualification policy (C61) does not apply. A vet or farrier is a provider here, never a
  reviewer.

Off, nothing here runs: uploads accept exactly what they accept today, and no reader shows a review.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_DOCUMENT_REVIEW_ENABLED"
FIELD = "review"
AWAITING, ACCEPTED = "awaiting", "accepted"
UNKNOWN = "unknown"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


# ---------------- the upload rule ----------------

def upload_fields(issued_at: Optional[str], expires_at: Optional[str], expiry: Any) -> Dict[str, Any]:
    """The fields an upload adds, after its dates are checked. Off: nothing is checked and nothing is added."""
    if not enabled():
        return {}
    if not (issued_at or "").strip():
        raise HTTPException(422, {"code": "document_issued_at", "message": "Give the date the document was issued."})
    stated = expiry.strip().lower() if isinstance(expiry, str) else ("?" if expiry else "")
    if stated and stated != UNKNOWN:
        raise HTTPException(422, {"code": "document_expiry", "message": 'Expiry is a date, or "unknown".'})
    if bool((expires_at or "").strip()) == (stated == UNKNOWN):
        raise HTTPException(422, {"code": "document_expiry",
                                  "message": "Give the expiry date, or say the expiry is unknown."})
    return {FIELD: {"state": AWAITING}, **({"expiry": UNKNOWN} if stated == UNKNOWN else {})}


def refuse_unknown_field_when_off(given: bool) -> None:
    """Off, the editor attach refuses ``expiry`` exactly as it refused any unknown field before this lane."""
    if given and not enabled():
        raise HTTPException(422, "Unknown field: expiry")


# ---------------- what a reader sees ----------------

def projected(row: Mapping[str, Any]) -> Dict[str, Any]:
    """The fields added to a document's projection when the lane is on: the review (never the reviewer's id) and a
    stated unknown expiry. A document with no review was uploaded before the lane and reads "not reviewed"."""
    review = row.get(FIELD) if isinstance(row.get(FIELD), Mapping) else None
    public = None
    if review:
        public = {"state": review.get("state"), "reviewed_by_name": review.get("reviewed_by_name"),
                  "reviewed_at": review.get("reviewed_at"), "version": review.get("version")}
    return {FIELD: public, "expiry": row.get("expiry")}


# ---------------- the queue ----------------

QUEUE_LIMIT = 200
# Who reviews, in this one place (founder C90). "Barn owner" is the barn_owner role, and admin follows managers (lead, 4 Nov
# 2026). Two founder answers are out, and each is a move between these sets: whether the grant binds managers (they move to
# BY_ROLE if not), and whether grooms and working students keep review (C100; they join BY_ROLE if so).
BY_GRANT = frozenset({"barn_owner", "admin", "barn_manager"})
BY_ROLE: frozenset = frozenset()
BY_ENROLMENT = frozenset({"trainer"})


def require_reviewer(user: Mapping[str, Any]) -> None:
    """The role can review some horse. Which horse is ``may_review``."""
    if (user.get("role") or "") not in BY_GRANT | BY_ROLE | BY_ENROLMENT:
        raise HTTPException(403, "Barn health staff only.")


async def may_review(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> bool:
    """Per horse and read on every use, so a withdrawal counts from the next request. Pass the whole horse row: the grant's
    lapse rules read its stamps, and a projection without them would keep an ended grant in force. An owner, named on the
    horse or on an owner record it names, never reviews their own horse's document. A trainer's review needs the horse
    enrolled with them (training_enrollments only: the assigned trainer does not count)."""
    from core import care_health_review_grant as grants
    from core import trainer_authority
    role = user.get("role") or ""
    if await grants._own_right(db, user, horse):
        return False
    if role in BY_ROLE:
        return True
    if role in BY_GRANT:
        return await grants.in_force(db, horse)
    if role in BY_ENROLMENT:
        return await trainer_authority.is_enrolled(db, horse.get("barn_id"), user.get("id"), horse.get("id"))
    return False


async def queue(db, user: Mapping[str, Any], barn_id: str) -> Dict[str, Any]:
    from core import horse_documents as docs
    from core.horse_scope import fenced_horse_ids
    require_reviewer(user)
    # By the barn's current horses: a document keeps the barn it was uploaded in when its horse moves.
    fenced = set(await fenced_horse_ids(db, dict(user), barn_id))
    horses = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1}).to_list(5000)
    ids = [h["id"] for h in horses if h.get("id") and h["id"] not in fenced]
    q: Dict[str, Any] = {"horse_id": {"$in": ids}, "status": docs.STATUS_UPLOADED, f"{FIELD}.state": AWAITING,
                         "archived_at": {"$exists": False}}
    # Only horses with something waiting are decided, each on its whole row.
    waiting = await db[docs.COLLECTION].distinct("horse_id", q)
    candidates = await db.horses.find({"barn_id": barn_id, "id": {"$in": waiting}}, {"_id": 0}).to_list(None)
    q["horse_id"] = {"$in": [h["id"] for h in candidates if await may_review(db, user, h)]}
    rows = await db[docs.COLLECTION].find(q, {"_id": 0}).sort("uploaded_at", 1).to_list(QUEUE_LIMIT)
    count = await db[docs.COLLECTION].count_documents(q)
    return {"items": [docs.safe_document(r) for r in rows], "count": count, "truncated": count > len(rows)}


# ---------------- accepting a document ----------------

async def accept_source(db, user, horse, viewer, body) -> Dict[str, Any]:
    """The document to accept, as read: uploaded, on this horse, no action pending on it or on a correction of it,
    and still the version the reviewer read."""
    from core import horse_documents as docs
    from core import document_editor_effects as effects
    if viewer != docs.VIEWER_FACILITY or not await may_review(db, user, horse):
        raise HTTPException(403, "Barn health staff only.")
    row = await db[docs.COLLECTION].find_one({"id": body.document_id, "horse_id": horse["id"],
                                              "archived_at": {"$exists": False}})
    if not row:
        raise HTTPException(404, "Document unavailable.")
    effects.ensure_idle(row)
    if row.get("status") != docs.STATUS_UPLOADED:
        raise HTTPException(409, {"code": "document_changed", "message": "This document changed; review its current status."})
    if ((row.get(FIELD) or {}).get("state")) == ACCEPTED:
        raise HTTPException(409, {"code": "document_reviewed", "message": "This document was already accepted."})
    if row.get("uploaded_at") != body.uploaded_at or row.get("sha256") != body.sha256:
        raise HTTPException(409, {"code": "document_changed", "message": "This document changed since you read it. Review it again."})
    # An editor correction of this document still finishing compares this row whole: never write under it. (A REST
    # correction never does, and its intent may sit unfinished for good, so it holds nothing.)
    if await db[docs.COLLECTION].find_one({"supersedes_document_id": row["id"], "status": docs.STATUS_PENDING,
                                           "storage_provider": "protected_recovery",
                                           "archived_at": {"$exists": False}}, {"_id": 1}):
        raise HTTPException(409, {"code": "document_correction_pending",
                                  "message": "A correction of this document is still being saved. Try again shortly."})
    return row


async def accept(db, user, horse, viewer, body, request_id) -> Dict[str, Any]:
    from core import horse_documents as docs
    from core import document_editor_effects as effects
    row = await accept_source(db, user, horse, viewer, body)
    key = effects.effect_id(user, "accept", request_id)
    review = {"state": ACCEPTED, "reviewed_by_user_id": user.get("id"), "reviewed_by_name": user.get("full_name"),
              "reviewed_at": docs._now_iso(), "version": {"uploaded_at": row.get("uploaded_at"), "sha256": row.get("sha256")}}
    plan = {"actor_id": user.get("id"), "state": "pending", "result": {"id": row["id"], "review": ACCEPTED},
            "steps": [], "notifications": []}
    changed = await db[docs.COLLECTION].update_one(effects.source_filter(row), {"$set": {FIELD: review, effects.field(key): plan}})
    if not changed.matched_count:
        raise HTTPException(409, {"code": "document_changed", "message": "The document changed while saving."})
    row[FIELD] = review
    row.setdefault("document_editor_effects", {})[key] = plan
    return await effects.repair(db, docs.COLLECTION, row, key)
