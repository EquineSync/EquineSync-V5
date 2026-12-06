"""routes/owner_updates.py — Phase 7A: Owner Update model + lifecycle.

The first concrete primitive of the Owner Trust Layer (see
``docs/OWNER_TRUST_FRAMEWORK.md`` §Approval Workflow / Update Types). An
*Owner Update* is a publishable note authored by barn staff about a specific
horse, with an explicit lifecycle and an internal/owner-facing visibility flag.

Boundary (7A — backend only):
  * Status vocabulary is the FULL enum ``draft | pending_review | published |
    archived`` for forward-compat, but 7A only wires the **non-sensitive**
    lifecycle: ``draft -> published`` and ``published -> archived``.
  * Sensitive-content review gating (``-> pending_review``) is **deferred to 7B**
    and intentionally NOT implemented here.
  * Barn-scoped (Phase-4 isolation) + owner-isolated reads (owners see only their
    own horses' published, owner-facing updates).
  * High-signal lifecycle events emit fail-open Phase-5 audit
    (``owner_update.published`` / ``owner_update.archived``) with minimal,
    non-PII metadata (``{kind, visibility}`` only).

No frontend, no task-engine/billing/onboarding changes.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import leasee_grants as fd08
from core import communication_commands as commands
from pymongo.errors import DuplicateKeyError
from fastapi.responses import JSONResponse
from core.permissions import has_capability, require, require_capability
from core.tenancy import barn_filter, stamp_barn

OwnerUpdateKind = Literal["routine", "training", "wellness", "incident", "billing", "recap"]
Visibility = Literal["internal", "owner_facing"]

# Full lifecycle vocabulary (forward-compatible). 7A wires only the
# non-sensitive transitions; `pending_review` exists for 7B.
STATUS_VALUES = ("draft", "pending_review", "published", "archived")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class OwnerUpdateIn(BaseModel):
    request_id: Optional[str] = None
    horse_id: str
    body: str = Field(min_length=1)
    kind: OwnerUpdateKind = "routine"
    visibility: Visibility = "owner_facing"
    # Stored for forward-compat; 7A does NOT act on it (review gating is 7B).
    sensitive: bool = False


class OwnerUpdatePatch(BaseModel):
    request_id: Optional[str] = None
    source_version: Optional[str] = None
    body: Optional[str] = Field(default=None, min_length=1)
    kind: Optional[OwnerUpdateKind] = None
    visibility: Optional[Visibility] = None
    sensitive: Optional[bool] = None


class ReviewChangesIn(BaseModel):
    request_id: Optional[str] = None
    source_version: Optional[str] = None
    # Phase 7B: optional reviewer note stored on the update (capped). It is
    # surfaced internally but is NEVER written to the audit trail.
    review_note: Optional[str] = Field(default=None, max_length=500)


class PublicationIn(BaseModel):
    """FF-11-R005: what the publisher reviewed in the publication preview, sent back with the publish or approval
    that it binds: the request (a retry of the same one replays its receipt), the update's version, the exact
    owner-facing copy, and the people shown as its readers."""
    request_id: str = Field(min_length=1, max_length=200)
    reviewed_version: str = Field(min_length=1)
    body: str = Field(min_length=1)
    audience_user_ids: List[str]


STALE = "This update changed since you reviewed it. Review it again before publishing."
AUDIENCE_CHANGED = "Who reads this update changed since you reviewed it. Review it again before publishing."
RETRY_CHANGED = "This update was already published as reviewed. A changed copy or audience needs a fresh review."


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_router(*, db, get_current_user, list_collection, clean, new_id) -> APIRouter:
    router = APIRouter(tags=["owner-updates"])

    async def _write_current(scope, doc, changes):
        result = await db.owner_updates.update_one({**scope, "status": doc["status"], "updated_at": doc.get("updated_at")}, {"$set": changes})
        if not result.matched_count:
            raise HTTPException(409, "The update changed. Review its current version before continuing.")

    async def _email_readers(doc, user) -> None:
        """FF-29-R009 (COMMS_FEATURES=owner_update_email): queue the update for
        the readers who chose an email for each update. Never blocks a publish."""
        from core import owner_update_email as oue
        if not doc or not oue.enabled():
            return
        try:
            await oue.emit_care_update(db, doc, user.get("id"))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("owner update email event failed for update=%s", doc.get("id"))

    async def _require_horse(user, horse_id: str) -> None:
        # Reuses the Phase 6A contract: a foreign/absent horse id returns the
        # same generic 404 (no existence leak).
        if not await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0, "id": 1}):
            raise HTTPException(404, "Horse not found")

    async def _require_publisher(user, horse_id: str) -> None:
        """FF-11-R005, FF11-2 (founder, 15 Nov 2026: "The horse's own trainers and barn management"): only they
        publish an update about the horse. Checked before the update's state, so anyone else learns nothing of it."""
        from core import barn_scope
        if barn_scope.role_of(user) in barn_scope.BARN_MANAGEMENT_ROLES:
            return
        horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}),
                                         {"_id": 0, "id": 1, **{field: 1 for field in fd08.TRAINER_FIELDS}})
        if not horse or not fd08.is_assigned_trainer(user, horse):
            raise HTTPException(403, "Only the horse's own trainers and barn management publish its updates")

    async def _audience_now(user, doc: dict) -> list:
        """FF-11-R005, FF11-1: the owners and lessees of the horse now, the readers it would be published to. An
        internal note reaches no owner, so its audience is no one."""
        from core import owner_update_publication as publication
        if doc.get("visibility") != "owner_facing":
            return []
        horse = await db.horses.find_one(barn_filter(user, {"id": doc["horse_id"]}), {"_id": 0}) or {}
        return await publication.audience_at_publish(db, horse)

    async def _publish_as_reviewed(update_id: str, body: PublicationIn, request: Request, user, action: str):
        """FF-11-R005: publish (``publish``, from a draft) or approve (``approve``, from review) exactly what was
        reviewed. The receipt binds the copy (sha256), the reviewed version and the audience shown; a retry of the
        same request with those same values returns the publication and delivers nothing again, and one that changes
        them is refused for a fresh review. Before the first publication the update's version, its copy and who reads
        it must still be what the preview showed, or nothing is written or sent."""
        from core import owner_update_publication as publication
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        await _require_publisher(user, doc["horse_id"])
        key = commands.request_key(user, body.request_id, action)
        shown = sorted(set(body.audience_user_ids))
        receipt = doc.get("publication") or {}
        if receipt.get("request_key") == key:
            if (receipt.get("body_sha256") == _sha256(body.body) and receipt.get("reviewed_version") == body.reviewed_version
                    and receipt.get("audience_shown") == shown):
                # The same reviewed publication: already done. Its email event is queued again in case the first
                # attempt's never was; the event is keyed by the update, so nothing is delivered twice.
                await _email_readers(doc, user)
                return doc
            raise HTTPException(409, RETRY_CHANGED)
        if action == "publish":
            if doc["status"] != "draft":
                # 7A only publishes from draft. (Sensitive -> pending_review is 7B.)
                raise HTTPException(409, "Only draft updates can be published")
            if doc.get("sensitive"):
                # 7A guardrail: sensitive updates cannot be published until the 7B
                # review gate exists. Status is unchanged; no publish audit emitted.
                raise HTTPException(409, "Sensitive updates require review")
        else:
            if doc["status"] != "pending_review":
                raise HTTPException(409, "Only updates pending review can be approved")
            if doc.get("sensitive") and doc.get("author_user_id") == user["id"]:
                raise HTTPException(403, "Author cannot approve their own sensitive update")
        if body.reviewed_version != doc.get("updated_at") or body.body != doc.get("body"):
            raise HTTPException(409, STALE)
        audience = await _audience_now(user, doc)
        if shown != audience:
            raise HTTPException(409, AUDIENCE_CHANGED)
        now = _iso(_now_utc())
        from core import owner_update_readers as readers  # C47 row 13: may the author reach a minor reader
        try:
            await _write_current(scope, doc, {
            "status": "published", "published_at": now, "published_by": user["id"], "updated_at": now,
            **({"reviewed_by": user["id"]} if action == "approve" else {}),
            **(await readers.stamp(db, doc.get("barn_id"), doc.get("author_user_id"))),
            publication.AUDIENCE: audience,
            "publication": {"request_key": key, "action": action, "body_sha256": _sha256(doc["body"]),
                            "reviewed_version": body.reviewed_version, "audience_shown": shown,
                            "audience_user_ids": audience, "published_by": user["id"], "published_at": now},
            })
        except HTTPException:
            # A retry of this same request that raced it and lost: the publication it asked for is the one written,
            # so it is answered with that, and nothing is delivered again (the email event is keyed by the update).
            current = await db.owner_updates.find_one(scope, {"_id": 0}) or {}
            written = current.get("publication") or {}
            if (written.get("request_key") == key and written.get("body_sha256") == _sha256(body.body)
                    and written.get("reviewed_version") == body.reviewed_version and written.get("audience_shown") == shown):
                await _email_readers(current, user)
                return current
            raise
        await audit.record(
            action="owner_update.published" if action == "publish" else "owner_update.approved",
            user=user, request=request, resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        published = await db.owner_updates.find_one(scope, {"_id": 0})
        await _email_readers(published, user)
        return published

    async def _owner_horse_ids(user) -> list[str]:
        uid = user["id"]
        horses = await db.horses.find(
            barn_filter(
                user,
                {
                    "$or": [
                        {"owner_id": uid},
                        {"primary_owner_id": uid},
                        {"secondary_owner_ids": uid},
                        {"owner_user_id": uid},
                        {"owner_user_ids": uid},
                        fd08.lessee_ids_clause(await fd08.leased_horse_ids(db, user)),  # FD-08, through the lease (FF-07-R004)
                    ],
                },
            ),
            {"_id": 0, "id": 1},
        ).to_list(500)
        return [h["id"] for h in horses]

    # ---------------- Create (staff) ----------------

    # RF static source marker: @router.post("/owner-updates")
    @router.post(
        "/owner-updates",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def create_update(body: OwnerUpdateIn, user=Depends(get_current_user)):
        require(user, "owner_update:create")
        await _require_horse(user, body.horse_id)
        now = _iso(_now_utc())
        doc = body.model_dump(exclude={"request_id"})
        doc.update({
            "id": new_id(),
            "author_user_id": user["id"],
            "status": "draft",
            "created_at": now,
            "updated_at": now,
            "published_at": None,
            "published_by": None,
            "reviewed_by": None,
            "review_note": None,
            "archived_at": None,
            "archived_by": None,
        })
        stamp_barn(user, doc)
        if body.request_id:
            command = commands.receipt(user, body.request_id, "create", body.model_dump(exclude={"request_id"}), doc["id"])
            doc["_id"] = command["key"]
            doc["recovery_receipts"] = [command]
        try:
            await db.owner_updates.insert_one(doc)
        except DuplicateKeyError:
            existing = await db.owner_updates.find_one({"_id": doc["_id"]})
            if not existing or not commands.existing_receipt(existing, user, body.request_id, "create", body.model_dump(exclude={"request_id"})):
                raise HTTPException(409, "This create needs reconciliation")
            return clean(existing)
        return clean(doc)

    # ---------------- List ----------------

    @router.get("/owner-updates")
    async def list_updates(
        horse_id: Optional[str] = None,
        status: Optional[str] = None,
        user=Depends(get_current_user),
    ):
        from core import owner_update_readers as readers  # C47 row 13 (call time: harnesses stub core modules)
        owner = user.get("role") == "horse_owner"
        # C47 row 13: a guardian whose link to a minor owner stands reads that horse's updates (empty with C47 off).
        guarded = await readers.guardian_horses(db, user) if owner or not has_capability(user, "owner_update:create") else {}
        if owner or guarded:
            # Owner view: only their own horses' published, owner-facing updates.
            horse_ids = await _owner_horse_ids(user) if owner else []
            guarded = {hid: who for hid, who in guarded.items() if hid not in horse_ids}
            horse_ids = horse_ids + sorted(guarded)
            if horse_id is not None:
                # narrow to a single owned horse (foreign/unowned -> empty)
                horse_ids = [hid for hid in horse_ids if hid == horse_id]
            if not horse_ids:
                return []
            extra = {
                "horse_id": {"$in": horse_ids},
                "status": "published",
                "visibility": "owner_facing",
            }
            rows = await list_collection(
                "owner_updates", barn_filter(user, extra), sort_field="published_at",
            )
            if owner and readers.in_effect() and await readers.is_minor_reader(db, user):
                own = [r for r in rows if r.get("horse_id") not in guarded]
                kept = {id(r) for r in await readers.visible_to_minor(db, own, author_field="author_user_id", kind="care",
                                                                     barn_id=user.get("barn_id"))}
                rows = [r for r in rows if r.get("horse_id") in guarded or id(r) in kept]
            # FF-31-R009 (F5a-1, founder 3e-3): the previous owner's billing, incident and media notes stay theirs.
            from core import ownership_period
            rows = await ownership_period.owner_updates_readable(db, rows, reader_ids=[user["id"]], guarded=guarded)
            # FF-11-R005, FF11-1: only an update published to this reader, or to a minor a guardian reads for.
            from core import owner_update_publication as publication
            out = []
            for r in rows:
                if r.get("horse_id") in guarded:
                    wards = [w for w in guarded[r["horse_id"]] if publication.reaches(r, [w[0]])]
                    if wards:   # FF-11-R005: the owner's copy only, never the reviewer's note or another staff field.
                        out.append(readers.for_child(readers.owner_view(r), wards, "body"))
                elif publication.reaches(r, [user["id"]]):
                    out.append(readers.owner_view(r))
            return out

        # Staff view: barn-scoped full read (reuses the create capability set in
        # 7A; a dedicated read capability can be split out later if needed).
        if not has_capability(user, "owner_update:create"):
            raise HTTPException(403, "Insufficient role to view owner updates")
        extra: dict = {}
        if horse_id is not None:
            extra["horse_id"] = horse_id
        if status is not None:
            extra["status"] = status
        return await list_collection(
            "owner_updates", barn_filter(user, extra), sort_field="created_at",
        )

    @router.get("/owner-updates/command-receipts/{action}/{request_id}")
    async def command_receipt(action: str, request_id: str, user=Depends(get_current_user)):
        if action not in {"create", "edit", "review"}:
            raise HTTPException(404, "Receipt not found")
        require(user, "owner_update:review" if action == "review" else "owner_update:create")
        key = commands.request_key(user, request_id, action)
        doc = await db.owner_updates.find_one(barn_filter(user, {"recovery_receipts.key": key}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Receipt not found")
        await _require_horse(user, doc["horse_id"])
        return JSONResponse({"state": "completed", "result": {"id": doc["id"]}}, headers={"Cache-Control": "no-store, private"})

    # ---------------- Publication preview (FF-11-R005) ----------------

    @router.get(
        "/owner-updates/{update_id}/publication-preview",
        dependencies=[Depends(require_capability("owner_update:publish", get_current_user))],
    )
    async def publication_preview(update_id: str, user=Depends(get_current_user)):
        """What publishing or approving this update would send: the exact owner-facing copy, the version it is, and
        the people who would read it (FF11-1). Shown before publishing, and sent back with it. Approvers hold the
        review capability by role, and every role that does also publishes."""
        require(user, "owner_update:publish")
        doc = await db.owner_updates.find_one(barn_filter(user, {"id": update_id}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        await _require_publisher(user, doc["horse_id"])
        if doc["status"] not in ("draft", "pending_review"):
            raise HTTPException(409, "Only an update that is not yet published has a publication preview")
        audience = await _audience_now(user, doc)
        names = {u["id"]: u.get("full_name") for u in await db.users.find(
            {"id": {"$in": audience}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(audience) or 1)}
        return JSONResponse({"update_id": doc["id"], "horse_id": doc["horse_id"], "body": doc["body"],
                             "reviewed_version": doc.get("updated_at"), "visibility": doc.get("visibility"),
                             "audience_user_ids": audience,
                             "audience": [{"id": uid, "name": names.get(uid) or "Owner"} for uid in audience]},
                            headers={"Cache-Control": "no-store, private"})

    # ---------------- Read one ----------------

    @router.get("/owner-updates/{update_id}")
    async def get_update(update_id: str, user=Depends(get_current_user)):
        doc = await db.owner_updates.find_one(barn_filter(user, {"id": update_id}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        from core import owner_update_readers as readers  # C47 row 13 (call time: harnesses stub core modules)
        owner = user.get("role") == "horse_owner"
        if not owner and has_capability(user, "owner_update:create"):
            return doc
        hid = doc.get("horse_id")
        owned = await _owner_horse_ids(user) if owner else []
        guarded = {} if hid in owned else await readers.guardian_horses(db, user)   # empty with C47 off
        if not owner and hid not in guarded:
            raise HTTPException(403, "Insufficient role to view owner updates")
        if ((hid not in owned and hid not in guarded)
                or doc.get("status") != "published"
                or doc.get("visibility") != "owner_facing"):
            # Generic 404 — never leak the existence of an internal/draft note.
            raise HTTPException(404, "Owner update not found")
        from core import ownership_period   # FF-31-R009 (F5a-1, founder 3e-3)
        if not await ownership_period.owner_update_readable(db, doc, reader_ids=[user["id"]], guarded=guarded):
            raise HTTPException(404, "Owner update not found")
        from core import owner_update_publication as publication   # FF-11-R005, FF11-1: published to this reader
        if hid in guarded:   # FF-11-R005: the owner's copy, as below
            wards = [w for w in guarded[hid] if publication.reaches(doc, [w[0]])]
            if not wards:
                raise HTTPException(404, "Owner update not found")
            return readers.for_child(readers.owner_view(doc), wards, "body")
        if not publication.reaches(doc, [user["id"]]):
            raise HTTPException(404, "Owner update not found")
        if readers.in_effect() and await readers.is_minor_reader(db, user) and not await readers.visible_to_minor(
                db, [doc], author_field="author_user_id", kind="care", barn_id=doc.get("barn_id")):
            raise HTTPException(404, "Owner update not found")
        return readers.owner_view(doc)

    # ---------------- Edit (draft only) ----------------

    @router.patch(
        "/owner-updates/{update_id}",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def edit_update(update_id: str, body: OwnerUpdatePatch, user=Depends(get_current_user)):
        require(user, "owner_update:create")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        payload = body.model_dump(exclude={"request_id"})
        if body.request_id and commands.existing_receipt(doc, user, body.request_id, "edit", payload):
            return doc
        if doc["status"] != "draft":
            raise HTTPException(409, "Only draft updates can be edited")
        if body.request_id and body.source_version != doc.get("updated_at"):
            raise HTTPException(409, "The update changed. Review its current version before saving.")
        changes = {k: v for k, v in body.model_dump(exclude={"request_id", "source_version"}).items() if v is not None}
        if changes:
            changes["updated_at"] = _iso(_now_utc())
            update = {"$set": changes}
            if body.request_id:
                update["$push"] = {"recovery_receipts": commands.receipt(user, body.request_id, "edit", payload, update_id, body.source_version)}
            result = await db.owner_updates.update_one({**scope, "status": "draft", "updated_at": doc.get("updated_at")}, update)
            if not result.matched_count:
                current = await db.owner_updates.find_one(scope, {"_id": 0})
                if body.request_id and current and commands.existing_receipt(current, user, body.request_id, "edit", payload):
                    return current
                raise HTTPException(409, "The update changed. Review its current version before saving.")
        return await db.owner_updates.find_one(scope, {"_id": 0})

    # ---------------- Publish (draft -> published) ----------------

    @router.post(
        "/owner-updates/{update_id}/publish",
        dependencies=[Depends(require_capability("owner_update:publish", get_current_user))],
    )
    async def publish_update(update_id: str, body: PublicationIn, request: Request, user=Depends(get_current_user)):
        require(user, "owner_update:publish")
        return await _publish_as_reviewed(update_id, body, request, user, "publish")

    # ---------------- Phase 7B: review workflow ----------------

    @router.post(
        "/owner-updates/{update_id}/submit",
        dependencies=[Depends(require_capability("owner_update:create", get_current_user))],
    )
    async def submit_update(update_id: str, request: Request, user=Depends(get_current_user)):
        """draft -> pending_review. Any draft may be submitted; sensitive drafts
        MUST use this path (they cannot be published directly)."""
        require(user, "owner_update:create")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        if doc["status"] != "draft":
            raise HTTPException(409, "Only draft updates can be submitted for review")
        now = _iso(_now_utc())
        await _write_current(scope, doc, {
            "status": "pending_review", "updated_at": now,
        })
        await audit.record(
            action="owner_update.submitted", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    @router.post(
        "/owner-updates/{update_id}/approve",
        dependencies=[Depends(require_capability("owner_update:review", get_current_user))],
    )
    async def approve_update(update_id: str, body: PublicationIn, request: Request, user=Depends(get_current_user)):
        """pending_review -> published, exactly as reviewed (FF-11-R005). Four-eyes: the author of a *sensitive*
        update cannot approve their own submission."""
        require(user, "owner_update:review")
        return await _publish_as_reviewed(update_id, body, request, user, "approve")

    @router.post(
        "/owner-updates/{update_id}/request-changes",
        dependencies=[Depends(require_capability("owner_update:review", get_current_user))],
    )
    async def request_changes(update_id: str, body: ReviewChangesIn, request: Request,
                              user=Depends(get_current_user)):
        """pending_review -> draft, with an optional reviewer note (stored,
        never audited)."""
        require(user, "owner_update:review")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        payload = body.model_dump(exclude={"request_id"})
        if body.request_id and commands.existing_receipt(doc, user, body.request_id, "review", payload):
            return doc
        if doc["status"] != "pending_review":
            raise HTTPException(409, "Only updates pending review can be sent back")
        if body.request_id and body.source_version != doc.get("updated_at"):
            raise HTTPException(409, "The update changed. Review its current version before sending back.")
        now = _iso(_now_utc())
        note = (body.review_note or "").strip() or None
        update = {"$set": {"status": "draft", "reviewed_by": user["id"], "review_note": note, "updated_at": now}}
        if body.request_id:
            update["$push"] = {"recovery_receipts": commands.receipt(user, body.request_id, "review", payload, update_id, body.source_version)}
        result = await db.owner_updates.update_one({**scope, "status": "pending_review", "updated_at": doc.get("updated_at")}, update)
        if not result.matched_count:
            current = await db.owner_updates.find_one(scope, {"_id": 0})
            if body.request_id and current and commands.existing_receipt(current, user, body.request_id, "review", payload):
                return current
            raise HTTPException(409, "The update changed. Review its current version before sending back.")
        await audit.record(
            action="owner_update.changes_requested", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    # ---------------- Archive (published -> archived; soft, never deleted) ----------------

    @router.post(
        "/owner-updates/{update_id}/archive",
        dependencies=[Depends(require_capability("owner_update:archive", get_current_user))],
    )
    async def archive_update(update_id: str, request: Request, user=Depends(get_current_user)):
        require(user, "owner_update:archive")
        scope = barn_filter(user, {"id": update_id})
        doc = await db.owner_updates.find_one(scope, {"_id": 0})
        if not doc:
            raise HTTPException(404, "Owner update not found")
        await _require_horse(user, doc["horse_id"])
        if doc["status"] != "published":
            raise HTTPException(409, "Only published updates can be archived")
        now = _iso(_now_utc())
        await _write_current(scope, doc, {
            "status": "archived", "archived_at": now, "archived_by": user["id"], "updated_at": now,
        })
        await audit.record(
            action="owner_update.archived", user=user, request=request,
            resource_type="owner_update", resource_id=update_id,
            metadata={"kind": doc["kind"], "visibility": doc["visibility"]},
        )
        return await db.owner_updates.find_one(scope, {"_id": 0})

    return router
