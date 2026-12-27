"""Horse Passport ownership transfer workflow.

This first slice intentionally transfers only owner-safe Passport categories.
It does not copy messages, invoices, documents, staff notes, raw daily checks,
alerts, provider contacts, or audit diffs. See
docs/HORSE_PASSPORT_TRANSFER_POLICY.md for the governing policy.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pymongo.errors import DuplicateKeyError
from pydantic import BaseModel, Field

from core import audit, hlc_features
from core import leasee_grants as owners
from core import horse_transfer_continuity as continuity
from core.horse_ledger_grants import is_removed_custodian
from core import transfer_grant_review  # FF-07-R004 gap 3
from core import emergency_vet_record
from core import hlc_notices  # FF-07-R008: stage notices, minor rules applied
from core.tenancy import barn_filter, resolve_barn_id
from routes.admin_portal._helpers import _redact_stripe_in_string
from routes.horse_ledger import build_owner_safe_transfer_care_summary


TRANSFER_POLICY_VERSION = "horse-passport-transfer-v1"
logger = logging.getLogger(__name__)
TRANSFER_REQUEST_COLLECTION = "horse_transfer_requests"
TRANSFER_ARCHIVE_COLLECTION = "horse_transfer_archives"

TRANSFER_STATUSES = {
    "owner_approved",
    "barn_approved",
    "pending_acceptance",
    "accepted",
    "canceled",
}
ACTIVE_TRANSFER_STATUSES = {"owner_approved", "barn_approved", "pending_acceptance"}
# What a minor new owner's guardian reads (founder C104): they're the one who acts.
GUARDIAN_ACCEPTS = ("A transfer to a young rider you look after", "Review it and accept it for them in Transfers.")
GUARDIAN_APPROVED = ("The barn approved a transfer for a young rider you look after", "The new owner can accept it now.")
SAFE_TRANSFER_CATEGORIES = frozenset({
    "identity_public",
    "ownership_record",
    "care_summary",
    # Founder 18c, 10 Nov 2026: "Yes health docs follow the horse" (FD11). Metadata and provenance only: the files
    # stay behind the access-checked download.
    "health_documents",
})
BLOCKED_TRANSFER_CATEGORIES = frozenset({
    "raw_daily_checks",
    "alerts",
    "staff_notes",
    "audit_diffs",
    "vet_photos",
    "messages",
    "invoices",
    "billing_records",
    "provider_contacts",
    "provider_grants",
})
TRANSFER_ADMIN_ROLES = {"admin", "barn_manager"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return (user.get("role") or "").strip().lower()


def _is_adminish(user: Dict[str, Any]) -> bool:
    return _role(user) in TRANSFER_ADMIN_ROLES


def _requires_barn_approval(source_barn_id: Optional[str], destination_barn_id: Optional[str]) -> bool:
    return bool(destination_barn_id and destination_barn_id != source_barn_id)


def _require_safe_categories(categories: List[str]) -> List[str]:
    seen: Set[str] = set()
    cleaned: List[str] = []
    for raw in categories:
        if raw in seen:
            continue
        seen.add(raw)
        if raw in BLOCKED_TRANSFER_CATEGORIES:
            raise HTTPException(
                422,
                f"{raw} is blocked pending Product/Legal transfer policy.",
            )
        if raw not in SAFE_TRANSFER_CATEGORIES:
            raise HTTPException(422, f"{raw} is not a supported transfer category.")
        cleaned.append(raw)
    if not cleaned:
        raise HTTPException(422, "At least one transfer category is required.")
    return cleaned


def _identity_public(horse: Dict[str, Any]) -> Dict[str, Any]:
    data = horse.get("data") if isinstance(horse.get("data"), dict) else {}
    return _scrub_strings({
        "id": horse.get("id"),
        "name": horse.get("name") or data.get("name"),
        "breed": horse.get("breed") or data.get("breed"),
        "color": horse.get("color") or data.get("color"),
        "discipline": horse.get("discipline") or data.get("discipline"),
        "photo_url": horse.get("photo_url") or data.get("photo_url"),
        "status": horse.get("status"),
    })


def _scrub_strings(value: Any) -> Any:
    if isinstance(value, str):
        return _redact_stripe_in_string(value)
    if isinstance(value, list):
        return [_scrub_strings(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_strings(v) for k, v in value.items()}
    return value


class TransferCreate(BaseModel):
    horse_id: str
    new_owner_user_id: str
    destination_barn_id: Optional[str] = None
    categories: List[str] = Field(default_factory=lambda: [
        "identity_public",
        "ownership_record",
        "care_summary",
        "health_documents",   # FD11: they follow the horse
    ])


class TransferStatusPatch(BaseModel):
    reason: Optional[str] = None


class TransferAccept(TransferStatusPatch):
    # Staged acceptance only: the attempt's stable id and the reviewed version
    # from /continuity-preview.
    request_id: Optional[str] = None
    review_version: Optional[str] = None


class TransferMoveStart(BaseModel):
    note: Optional[str] = Field(default=None, max_length=500)


class TransferReconcile(BaseModel):
    request_id: str
    continuity_version: int
    acknowledged_item_ids: List[str] = Field(default_factory=list)
    note: Optional[str] = Field(default=None, max_length=1000)


# FD11: what the snapshot says of each of the horse's documents. Never the file, a storage key or a link to it, and no
# person's id: the provenance #1349 shows every reader (who filed it, by role, with the name only where it may be sent).
DOCUMENT_SNAPSHOT_FIELDS = (
    "id", "kind", "kind_label", "title", "filename", "mime_type", "byte_size", "status", "expiry_state", "issued_at",
    "expires_at", "issuer", "uploaded_at", "uploaded_by_role", "uploaded_by_name", "uploaded_by_barn_name",
    "filed_by_previous_owner",
)   # list_for_horse lists only uploaded and declined documents, so nothing revoked or superseded is carried


def _as_the_new_owner_holds_it(transfer: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
    """The horse with the transfer's new owner in its owner fields: the snapshot is taken before the owner changes, and
    says what the buyer will read, so "a previous owner filed this" is judged as the buyer will see it."""
    new_owner = transfer.get("to_owner_user_id")
    if not new_owner:
        return horse
    return {**horse, "owner_id": new_owner, "primary_owner_id": new_owner, "owner_user_id": new_owner,
            "owner_user_ids": [new_owner], "secondary_owner_ids": []}


async def _documents_that_follow_the_horse(db, transfer: Dict[str, Any], horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    from core import horse_documents as hdocs
    listed = await hdocs.list_for_horse(db, _as_the_new_owner_holds_it(transfer, horse))
    return [{k: row.get(k) for k in DOCUMENT_SNAPSHOT_FIELDS} for row in listed]


async def build_export_snapshot(db, transfer: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, Any]:
    """The transfer's archive snapshot, by the categories it carries. Shared by every path that changes a horse's owner:
    an accepted transfer, and a management "completed" one (routes/horses.py), which carries no categories, so its
    snapshot is the ids alone."""
    categories = transfer.get("categories") or []
    snapshot: Dict[str, Any] = {
        "policy_version": TRANSFER_POLICY_VERSION,
        "transfer_id": transfer.get("id"),
        "horse_id": transfer.get("horse_id"),
        "categories": categories,
    }
    if "identity_public" in categories:
        snapshot["identity_public"] = _identity_public(horse)
    if "ownership_record" in categories:
        snapshot["ownership_record"] = {
            "from_owner_user_id": transfer.get("from_owner_user_id"),
            "to_owner_user_id": transfer.get("to_owner_user_id"),
            "source_barn_id": transfer.get("source_barn_id"),
            "destination_barn_id": transfer.get("destination_barn_id"),
        }
    if "care_summary" in categories:
        snapshot["care_summary"] = await build_owner_safe_transfer_care_summary(db, horse)
    if "health_documents" in categories:
        snapshot["health_documents"] = await _documents_that_follow_the_horse(db, transfer, horse)
    return _scrub_strings(snapshot)


def archive_document(*, archive_id: str, transfer_id: str, horse_id: str, created_at: str,
                     snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """The horse_transfer_archives row every ownership change writes (no reader yet: it is the record of what passed)."""
    return {"id": archive_id, "transfer_id": transfer_id, "horse_id": horse_id, "policy_version": TRANSFER_POLICY_VERSION,
            "created_at": created_at, "snapshot": snapshot}


def build_router(*, db, get_current_user, new_id) -> APIRouter:
    router = APIRouter(prefix="/horse-transfers", tags=["horse-transfers"])

    async def _ensure_transfer_indexes() -> None:
        await db[TRANSFER_REQUEST_COLLECTION].create_index(
            [("horse_id", 1)],
            unique=True,
            partialFilterExpression={"status": {"$in": sorted(ACTIVE_TRANSFER_STATUSES)}},
            name="uniq_active_horse_transfer",
        )

    async def _load_transfer(transfer_id: str) -> Dict[str, Any]:
        transfer = await db[TRANSFER_REQUEST_COLLECTION].find_one(
            {"id": transfer_id}, {"_id": 0}
        )
        if not transfer:
            raise HTTPException(404, "Transfer request not found.")
        return transfer

    async def _accepts(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        """Founder C104: this person can accept now, as the adult new owner or as a minor's verified guardian. Read live:
        a link made or ended since the transfer began counts, and the age on file today decides."""
        return await owners.stands_for_owner(db, user, transfer.get("to_owner_user_id"), transfer.get("source_barn_id"))

    async def _guards_the_horse(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        """A verified guardian of a minor who owns the horse being transferred, as it stands now."""
        from core import care_item_instructions as cii
        if transfer.get("status") not in ACTIVE_TRANSFER_STATUSES:
            return False   # an earlier sale of the horse isn't a later owner's to read
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        return bool(horse) and await cii.guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True)

    async def _people_who_own(horse: Dict[str, Any]) -> List[str]:
        """Each person who owns the horse now: who's told, who sees an open transfer, and who an acceptance records, as it
        rewrites the owner fields. A failed lookup never stops a stage."""
        try:
            return await owners.people_behind(db, continuity.owner_ids(horse))
        except Exception:  # noqa: BLE001 - as _notify
            logger.exception("horse transfer owner lookup failed for %s", horse.get("id"))
            return continuity.owner_ids(horse)

    async def _owners_to_tell(transfer: Dict[str, Any]) -> List[str]:
        """Founder C91: a co-owner hears what a single owner hears. Not a co-owner who is the one receiving the horse."""
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        named = continuity.owner_ids(horse) if horse else [transfer.get("from_owner_user_id")]   # the horse says, not the row
        return [p for p in await owners.people_behind(db, named) if p != transfer.get("to_owner_user_id")]

    async def _owners_when_accepted(transfer: Dict[str, Any]) -> List[str]:
        recorded = transfer.get("from_owner_people")
        people = await owners.people_behind(db, [transfer.get("from_owner_user_id")] if recorded is None else recorded)
        return [p for p in people if p != transfer.get("to_owner_user_id")]

    async def _owns_the_horse(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        """An owner in their own right, on a transfer still open. A guardian stands on their link (_guards_the_horse)."""
        if transfer.get("status") not in ACTIVE_TRANSFER_STATUSES:
            return False
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        return bool(horse) and user.get("id") in await _people_who_own(horse)

    async def _only_receiving(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        """The receiving barn's management, before acceptance: transfer policy v1 keeps the horse's details from them."""
        if transfer.get("status") == "accepted" or user.get("id") in {
                transfer.get("from_owner_user_id"), transfer.get("to_owner_user_id"), transfer.get("created_by_user_id")}:
            return False
        return resolve_barn_id(user) != transfer.get("source_barn_id") and not await _accepts(user, transfer) \
            and not await _guards_the_horse(user, transfer) and not await _owns_the_horse(user, transfer)

    async def _on_the_owners_side_of_it(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        """Who started it or is named as its owner stands on owning the horse, read live, not on the row: a link or a place
        on the horse that has ended leaves them nothing, on a row of any age. A finished transfer is theirs who owned it."""
        uid = user.get("id")
        if transfer.get("status") in ACTIVE_TRANSFER_STATUSES:
            return uid in {transfer.get("from_owner_user_id"), transfer.get("created_by_user_id")} and await _owns_the_horse(user, transfer)
        # Plain membership, never re-resolved (the lead's (a), 17 Nov 2026): the list holds the people behind the owner
        # records when it was written. An entry left as a raw owner-record id, after a failed lookup, matches nobody, so
        # it fails closed rather than reaching whoever is behind that record today.
        recorded = transfer.get("from_owner_people")
        return uid == transfer.get("from_owner_user_id") if recorded is None else uid in recorded

    async def _can_view_transfer(user: Dict[str, Any], transfer: Dict[str, Any]) -> bool:
        if user.get("id") == transfer.get("to_owner_user_id") or await _on_the_owners_side_of_it(user, transfer):
            return True
        if _is_adminish(user) and resolve_barn_id(user) in {
            transfer.get("source_barn_id"),
            transfer.get("destination_barn_id"),
        }:
            return True
        return await _accepts(user, transfer) or await _guards_the_horse(user, transfer) or await _owns_the_horse(user, transfer)

    async def _view(user: Dict[str, Any], transfer: Dict[str, Any]) -> Dict[str, Any]:
        out = _transfer_projection(transfer)
        accepts = await _accepts(user, transfer)
        out["accepts_as_guardian"] = accepts and user.get("id") != transfer.get("to_owner_user_id")
        staged = continuity.project(user, transfer, accepts)
        if staged is not None:
            out["continuity"] = staged
        return out

    async def _refuse_all_but_the_new_owner(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """Founder C104: the new owner accepts, and for a minor their guardian does."""
        if user.get("id") != transfer.get("to_owner_user_id") and not await _accepts(user, transfer):
            raise HTTPException(404, "Transfer request not found.")
        await _refuse_a_minor_new_owner(transfer, user)

    def _transfer_projection(transfer: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": transfer.get("id"),
            "horse_id": transfer.get("horse_id"),
            "status": transfer.get("status"),
            "categories": transfer.get("categories") or [],
            "policy_version": transfer.get("policy_version"),
            "from_owner_user_id": transfer.get("from_owner_user_id"),
            "to_owner_user_id": transfer.get("to_owner_user_id"),
            "source_barn_id": transfer.get("source_barn_id"),
            "destination_barn_id": transfer.get("destination_barn_id"),
            "created_at": transfer.get("created_at"),
            "updated_at": transfer.get("updated_at"),
            "accepted_at": transfer.get("accepted_at"),
            "canceled_at": transfer.get("canceled_at"),
            "owner_approved_at": transfer.get("owner_approved_at"),
            "barn_approved_at": transfer.get("barn_approved_at"),
            "requires_barn_approval": transfer.get("requires_barn_approval", False),
            "archive_id": transfer.get("archive_id"),
        }

    async def _build_export_snapshot(
        transfer: Dict[str, Any],
        horse: Dict[str, Any],
    ) -> Dict[str, Any]:
        return await build_export_snapshot(db, transfer, horse)

    async def _horse_name(transfer: Dict[str, Any]) -> str:
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0, "name": 1})
        return (horse or {}).get("name") or "a horse"

    async def _titled(transfer: Dict[str, Any], template: str) -> str:
        return template.format(name=await _horse_name(transfer))

    def _transfer_admins(barn_id):
        # Only the roles that may see and act on transfers here are told about them.
        return hlc_notices.barn_management_ids(db, barn_id, TRANSFER_ADMIN_ROLES)

    async def _notify(transfer: Dict[str, Any], stage: str, user_ids, title, summary: str,
                      actor: Dict[str, Any], occurred_at: Optional[str] = None, **who_acts) -> Optional[List[str]]:
        """FF-07-R008: the people a stage concerns are told once, in-app, with
        the minor rules applied; never the person acting. ``user_ids`` and
        ``title`` may be awaitables, so their lookups fail inside the guard and
        never turn a committed stage into an error."""
        return await hlc_notices.send_transfer_notice(db, transfer=transfer, stage=stage, user_ids=user_ids,
                                                      title=title, summary=summary, actor_id=actor.get("id"),
                                                      occurred_at=occurred_at, **who_acts)

    async def _who_can_accept(to: str, barn_id: Optional[str]) -> Tuple[bool, List[str]]:
        """(this owner can act for themselves, the guardians who can act for them)."""
        guardians = await owners.owner_guardians(db, [to], barn_id)
        return (await owners.stands_for_owner(db, {"id": to}, to, barn_id),
                [g for g in guardians if await owners.stands_for_owner(db, {"id": g}, to, barn_id)])

    async def _tell_who_accepts(transfer: Dict[str, Any], stage: str, actor: Dict[str, Any], *, own: Tuple[str, str],
                                minor: Tuple[str, str], guardian: Tuple[str, str]) -> Optional[List[str]]:
        """Whoever can accept is told, and read as it stands now, by the check the accept itself makes. A new owner who
        can act for themselves is told even where the minor rules would tell only a guardian (an age not on file), and
        a guardian reads that they accept only if they can. Founder C104: a minor has no button, so they read who does."""
        to = transfer.get("to_owner_user_id")
        try:
            acts_alone, acting = await _who_can_accept(to, transfer.get("source_barn_id"))
        except Exception:  # noqa: BLE001 - as _notify: a notice never undoes the stage it reports
            logger.exception("horse transfer notice failed for %s", transfer.get("id"))
            return None
        title, summary = own if acts_alone else minor
        return await _notify(transfer, stage, [to], _titled(transfer, title), summary, actor, acting_guardians=acting,
                             acting_text=guardian, tell_directly=[to] if acts_alone else [],
                             told_they_accept=transfer.get("status") in continuity.ACCEPTABLE)   # not "the barn approves first"

    async def _why_nobody_can_accept(to: str, barn_id: Optional[str]) -> str:
        """The fix that would work: a known minor needs a guardian, and a guardian can't stand for an age nobody has recorded."""
        if await owners._known_minor(db, to, barn_id or ""):
            return "Nobody can accept this yet. This new owner needs a verified guardian linked."
        return "Nobody can accept this yet. This new owner's age needs confirming first."

    async def _what_a_transfer_needs(body: "TransferCreate", user: Dict[str, Any]) -> Tuple[List[str], Dict[str, Any], Dict[str, Any], List[str]]:
        """(the categories, the horse, the new owner, the guardians who can accept), or what stops it. It only reads, so the
        editor runs it before claiming a receipt: a refusal there leaves the form free to change the answer."""
        categories = _require_safe_categories(body.categories)
        horse = await db.horses.find_one(barn_filter(user, {"id": body.horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found.")
        await owners.require_owner_write(db, user, horse, "Only the current owner can start a transfer.")
        new_owner = await db.users.find_one({"id": body.new_owner_user_id, "role": "horse_owner"}, {"_id": 0})
        if not new_owner:
            raise HTTPException(404, "New owner not found.")
        # Founder C104: a horse reaches a minor only through a guardian's act, so a transfer nobody can accept isn't begun.
        accepts_alone, to_guardians = await _who_can_accept(new_owner["id"], horse.get("barn_id"))
        if not accepts_alone and not to_guardians:
            raise HTTPException(409, await _why_nobody_can_accept(new_owner["id"], horse.get("barn_id")))
        if body.destination_barn_id and new_owner.get("barn_id") and body.destination_barn_id != new_owner.get("barn_id"):
            raise HTTPException(422, "Destination barn must match the new owner's barn.")
        if await db[TRANSFER_REQUEST_COLLECTION].find_one(
                {"horse_id": body.horse_id, "status": {"$in": sorted(ACTIVE_TRANSFER_STATUSES)}}, {"_id": 0, "id": 1}):
            raise HTTPException(409, "A pending transfer already exists for this horse.")
        return categories, horse, new_owner, to_guardians

    @router.post("")
    async def create_transfer(body: TransferCreate, user=Depends(get_current_user)):
        categories, horse, new_owner, to_guardians = await _what_a_transfer_needs(body, user)
        source_barn_id = horse.get("barn_id") or resolve_barn_id(user)
        destination_barn_id = body.destination_barn_id or new_owner.get("barn_id") or source_barn_id
        requires_barn_approval = _requires_barn_approval(source_barn_id, destination_barn_id)
        await _ensure_transfer_indexes()

        now = _now_iso()
        tid = f"htr_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": tid,
            "horse_id": body.horse_id,
            "status": "owner_approved" if requires_barn_approval else "pending_acceptance",
            "categories": categories,
            "policy_version": TRANSFER_POLICY_VERSION,
            "from_owner_user_id": horse.get("primary_owner_id") or horse.get("owner_id") or user.get("id"),
            "to_owner_user_id": body.new_owner_user_id,
            "from_owner_guardian_user_ids": await owners.owner_guardians(db, continuity.owner_ids(horse), source_barn_id),
            "to_owner_guardian_user_ids": to_guardians,
            "source_barn_id": source_barn_id,
            "destination_barn_id": destination_barn_id,
            "requires_barn_approval": requires_barn_approval,
            "created_by_user_id": user.get("id"),
            "created_by_role": user.get("role"),
            "created_as_guardian": not owners.is_owner_of(user, horse),
            "created_at": now,
            "updated_at": now,
            "owner_approved_at": now,
            "owner_approved_by_user_id": user.get("id"),
            "barn_approved_at": None,
            "barn_approved_by_user_id": None,
            "accepted_at": None,
            "canceled_at": None,
        }
        try:
            await db[TRANSFER_REQUEST_COLLECTION].insert_one(doc)
        except DuplicateKeyError:
            raise HTTPException(409, "A pending transfer already exists for this horse.") from None
        await audit.record(
            action="horse_transfer.created",
            user=user,
            barn_id=doc["source_barn_id"],
            resource_type="horse_transfer",
            resource_id=tid,
            metadata={
                "horse_id": body.horse_id,
                "categories": categories,
                "policy_version": TRANSFER_POLICY_VERSION,
                "requires_barn_approval": requires_barn_approval,
            },
            _db=db,
        )
        name = horse.get("name") or "a horse"
        if requires_barn_approval:
            await _tell_who_accepts(
                doc, "created", user,
                own=("Ownership of {name} is being transferred to you", "The current owner started the transfer. The barn approves it first, then you can accept."),
                minor=("Ownership of {name} is being transferred to you", "The current owner started the transfer. The barn approves it first, then your guardian can accept."),
                guardian=(GUARDIAN_ACCEPTS[0], "The barn approves it first, then you accept it for them in Transfers."))
            await _notify(doc, "barn_approval_needed", _transfer_admins(source_barn_id),
                          f"A transfer of {name} needs the barn's approval",
                          "The owner started a transfer to another barn. Review it in Transfers.", user)
        else:
            await _tell_who_accepts(
                doc, "created", user,
                own=("Ownership of {name} is being transferred to you", "The current owner started the transfer. Review it and accept it in Transfers."),
                minor=("Ownership of {name} is being transferred to you", "The current owner started the transfer. Your guardian reviews it and accepts it for you."),
                guardian=GUARDIAN_ACCEPTS)
        return _transfer_projection(doc)

    async def _horses_of(people: List[str]) -> List[str]:
        """Candidates only, in any barn, as a co-owner isn't on the transfer: the filter in /pending reads who can see it now."""
        records = await db.owners.find({"$or": [{f: {"$in": people}} for f in owners.RECORD_PEOPLE_FIELDS]},
                                       {"_id": 0, "id": 1}).to_list(100)
        named = [*people, *[r["id"] for r in records if r.get("id")]]
        rows = await db.horses.find({"$or": [{f: {"$in": named}} for f in (*owners.OWNER_FIELDS, *owners.OWNER_LIST_FIELDS)]},
                                    {"_id": 0, "id": 1}).to_list(500)
        return [h["id"] for h in rows]

    @router.get("/pending")
    async def pending_transfers(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-07-R009: ``horse_id`` narrows the list to one horse, as its page links here. It never widens what's shown."""
        uid = user.get("id")
        role = _role(user)
        clauses: List[Dict[str, Any]] = [
            {"to_owner_user_id": uid},
            {"from_owner_user_id": uid},
            {"created_by_user_id": uid},
            # Candidates only: the filter below reads who can act now.
            {"from_owner_guardian_user_ids": uid},
            {"to_owner_guardian_user_ids": uid},
        ]
        from core import care_item_instructions as cii
        wards = sorted(await cii.guardian_ward_ids(db, user))
        if wards:
            clauses.extend([{"to_owner_user_id": {"$in": wards}}, {"from_owner_user_id": {"$in": wards}}])   # in any barn
        clauses.append({"horse_id": {"$in": await _horses_of([uid, *wards])}})
        if role in TRANSFER_ADMIN_ROLES:
            bid = resolve_barn_id(user)
            clauses.extend([
                {"source_barn_id": bid},
                {"destination_barn_id": bid},
            ])
        # An accepted transfer whose continuity is still held is not finished.
        open_states = [{"status": {"$in": sorted(ACTIVE_TRANSFER_STATUSES)}},
                       {"status": "accepted", "continuity.state": continuity.HELD}]
        rows = await db[TRANSFER_REQUEST_COLLECTION].find(
            {"$and": [{"$or": open_states}, {"$or": clauses}, *([{"horse_id": horse_id}] if horse_id else [])]},
            {"_id": 0},
        ).sort("created_at", -1).to_list(100)
        rows = [r for r in rows if await _can_view_transfer(user, r)]
        horses = await db.horses.find({"id": {"$in": [r.get("horse_id") for r in rows]}}, {"_id": 0, "id": 1, "name": 1}).to_list(len(rows))
        names = {h["id"]: h.get("name") for h in horses}
        return {"items": [{**await _view(user, await continuity.sync_physical(db, r)),
                           "horse_name": None if await _only_receiving(user, r) else names.get(r.get("horse_id"))} for r in rows]}

    @router.get("/capabilities")
    async def transfer_capabilities(user=Depends(get_current_user)):
        """Which transfer actions this environment supports, and why not."""
        staged = hlc_features.enabled(hlc_features.STAGED_TRANSFERS)
        return {
            "staged_continuity": {
                "available": staged,
                "reason": None if staged else
                "Accepting a transfer changes the owner and moves the horse in one step here. "
                "Staged acceptance, physical moves and reconciliation are not switched on in this environment.",
            },
            # POST /horses/{id}/transfer: management notes a transfer; as
            # "completed" it rewrites owner_id alone, with no handover stages.
            "management_recorded_ownership": {
                "available": not staged,
                "reason": "Ownership changes only when the new owner accepts a transfer started by the current "
                          "owner. Management can record a transfer as pending or approved."
                if staged else
                "Management can record an ownership change as completed. It replaces the recorded owner only: "
                "nothing about the horse's location, care or access is handed over.",
            },
        }

    @router.get("/{transfer_id}")
    async def get_transfer(transfer_id: str, user=Depends(get_current_user)):
        transfer = await _load_transfer(transfer_id)
        if not await _can_view_transfer(user, transfer):
            raise HTTPException(404, "Transfer request not found.")
        return await _view(user, await continuity.sync_physical(db, transfer))

    @router.get("/{transfer_id}/continuity-preview")
    async def continuity_preview(transfer_id: str, user=Depends(get_current_user)):
        """What accepting will and will not do, and the version to accept against."""
        if not hlc_features.enabled(hlc_features.STAGED_TRANSFERS):
            raise HTTPException(404, "Transfer request not found.")
        transfer = await _load_transfer(transfer_id)
        # The row names them, and care labels are for who owns the horse now.
        labels = continuity.may_see_care_labels(user, transfer) and (
            user.get("id") != transfer.get("from_owner_user_id") or await _owns_the_horse(user, transfer))
        party = user.get("id") == transfer.get("to_owner_user_id") or await _accepts(user, transfer) or labels
        if transfer.get("status") not in ACTIVE_TRANSFER_STATUSES or not party:
            raise HTTPException(404, "Transfer request not found.")
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Transfer request not found.")
        return await continuity.preview(db, transfer, horse, labels=labels)

    @router.get("/{transfer_id}/export-preview")
    async def export_preview(
        transfer_id: str,
        request: Request,
        user=Depends(get_current_user),
        creds: Optional[HTTPAuthorizationCredentials] = Depends(HTTPBearer(auto_error=False)),
    ):
        def require_current_preview(transfer, horse, actor):
            # Policy v1 permits a live pre-acceptance preview to current owners
            # and source management. Request history is not a continuing grant.
            source = transfer.get("source_barn_id")
            categories = transfer.get("categories")
            if (
                transfer.get("status") not in ACTIVE_TRANSFER_STATUSES
                or transfer.get("policy_version") != TRANSFER_POLICY_VERSION
                or not source
                or not horse
                or horse.get("barn_id") != source
                or (horse.get("primary_owner_id") or horse.get("owner_id"))
                != transfer.get("from_owner_user_id")
                or not transfer.get("from_owner_user_id")
                or not actor.get("id")
                or resolve_barn_id(actor) != source
                or is_removed_custodian(actor, horse)
                or not (owners.is_owner_of(actor, horse) or _is_adminish(actor) or guardian or owns)
                or not isinstance(categories, list)
                or not categories
                or any(not isinstance(c, str) or c not in SAFE_TRANSFER_CATEGORIES for c in categories)
            ):
                raise HTTPException(404, "Transfer request not found.")

        def authority(actor):
            return {key: actor.get(key) for key in (
                "id", "barn_id", "role", "home_barn_id", "home_role",
                "active_membership_id", "session_version", "account_status",
                "role_status", "signup_source", "email_verified",
            )}

        transfer = await _load_transfer(transfer_id)
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        guardian = await _guards_the_horse(user, transfer)
        owns = await _owns_the_horse(user, transfer)
        require_current_preview(transfer, horse, user)
        initial_authority = authority(user)
        snapshot = await _build_export_snapshot(transfer, horse)

        # Reuse the supplied authentication dependency, including its current
        # session and active-barn rules; do not recreate those policies here.
        # These reads narrow the race window, not an atomic disclosure lock.
        current_user = await get_current_user(creds=creds, request=request)
        current_transfer = await _load_transfer(transfer_id)
        current_horse = await db.horses.find_one(
            {"id": current_transfer.get("horse_id")}, {"_id": 0}
        )
        guardian = await _guards_the_horse(current_user, current_transfer)
        owns = await _owns_the_horse(current_user, current_transfer)
        require_current_preview(current_transfer, current_horse, current_user)
        if (
            authority(current_user) != initial_authority
            or current_transfer != transfer
            or current_horse != horse
        ):
            raise HTTPException(404, "Transfer request not found.")
        return snapshot

    async def _what_a_cancel_needs(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """What stops a cancel. It only reads, so the editor runs it before claiming a receipt."""
        if transfer.get("status") not in ACTIVE_TRANSFER_STATUSES:
            raise HTTPException(409, "Only active transfers can be canceled.")
        allowed = (
            await _on_the_owners_side_of_it(user, transfer)
            or (_is_adminish(user) and resolve_barn_id(user) == transfer.get("source_barn_id"))
            or await _guards_the_horse(user, transfer)
        )
        if not allowed:
            raise HTTPException(404, "Transfer request not found.")
        if not _is_adminish(user):
            await owners.refuse_a_minor(db, user, transfer.get("source_barn_id"))

    @router.post("/{transfer_id}/cancel")
    async def cancel_transfer(
        transfer_id: str,
        body: TransferStatusPatch,
        user=Depends(get_current_user),
    ):
        transfer = await _load_transfer(transfer_id)
        await _what_a_cancel_needs(transfer, user)
        horse = await db.horses.find_one({"id": transfer.get("horse_id")}, {"_id": 0})
        updates = {"status": "canceled", "canceled_at": _now_iso(), "updated_at": _now_iso(),
                   "from_owner_people": await _people_who_own(horse) if horse else []}
        result = await db[TRANSFER_REQUEST_COLLECTION].update_one(
            {"id": transfer_id, "status": {"$in": sorted(ACTIVE_TRANSFER_STATUSES)}},
            {"$set": updates},
        )
        if result.matched_count == 0:
            raise HTTPException(409, "Only active transfers can be canceled.")
        await audit.record(
            action="horse_transfer.canceled",
            user=user,
            barn_id=transfer.get("source_barn_id"),
            resource_type="horse_transfer",
            resource_id=transfer_id,
            metadata={"reason_provided": bool(body.reason)},
            _db=db,
        )
        updated = await db[TRANSFER_REQUEST_COLLECTION].find_one({"id": transfer_id}, {"_id": 0})
        to = transfer.get("to_owner_user_id")
        try:
            they_could_accept = (await _who_can_accept(to, transfer.get("source_barn_id")))[0]
        except Exception:  # noqa: BLE001 - as _notify: a notice never undoes the stage it reports
            logger.exception("horse transfer notice failed for %s", transfer_id)
            they_could_accept = False
        await _notify(updated, "canceled", hlc_notices.gather(to, _owners_to_tell(transfer)),
                      _titled(transfer, "The transfer of {name} was canceled"), "Ownership has not changed.", user,
                      tell_directly=[to] if they_could_accept else [])
        return _transfer_projection(updated)

    @router.post("/{transfer_id}/barn-approve")
    async def barn_approve_transfer(
        transfer_id: str,
        body: TransferStatusPatch,
        user=Depends(get_current_user),
    ):
        transfer = await _load_transfer(transfer_id)
        if transfer.get("status") != "owner_approved":
            raise HTTPException(409, "Only owner-approved transfers can receive barn approval.")
        if not transfer.get("requires_barn_approval"):
            raise HTTPException(409, "Barn approval is not required for this transfer.")
        if not (_is_adminish(user) and resolve_barn_id(user) == transfer.get("source_barn_id")):
            raise HTTPException(404, "Transfer request not found.")
        now = _now_iso()
        updates = {
            "status": "barn_approved",
            "barn_approved_at": now,
            "barn_approved_by_user_id": user.get("id"),
            "barn_approval_reason_provided": bool(body.reason),
            "updated_at": now,
        }
        result = await db[TRANSFER_REQUEST_COLLECTION].update_one(
            {"id": transfer_id, "status": "owner_approved"},
            {"$set": updates},
        )
        if result.matched_count == 0:
            raise HTTPException(409, "Only owner-approved transfers can receive barn approval.")
        await audit.record(
            action="horse_transfer.barn_approved",
            user=user,
            barn_id=transfer.get("source_barn_id"),
            resource_type="horse_transfer",
            resource_id=transfer_id,
            metadata={
                "horse_id": transfer.get("horse_id"),
                "policy_version": TRANSFER_POLICY_VERSION,
                "reason_provided": bool(body.reason),
            },
            _db=db,
        )
        updated = await db[TRANSFER_REQUEST_COLLECTION].find_one({"id": transfer_id}, {"_id": 0})
        await _tell_who_accepts(
            updated, "barn_approved_to", user,
            own=("The transfer of {name} is ready for you to accept", "The barn approved it. Review it and accept it in Transfers."),
            minor=("The transfer of {name} is ready for your guardian to accept", "The barn approved it. Your guardian reviews it and accepts it for you."),
            guardian=GUARDIAN_ACCEPTS)
        current_owner = transfer.get("from_owner_user_id")
        owner_side: List[str] = [current_owner]
        acting: Optional[List[str]] = None   # unknown, so no one's link is taken away
        tell_directly: List[str] = []
        try:
            owner_side = await _owners_to_tell(transfer)
            answers = {person: await _who_can_accept(person, transfer.get("source_barn_id")) for person in owner_side}
            acting = sorted({g for _alone, guardians in answers.values() for g in guardians})
            if current_owner in answers and answers[current_owner][0]:
                tell_directly = [current_owner]   # past the minor rules only for the owner who can act on it
        except Exception:  # noqa: BLE001 - as _notify: a notice never undoes the stage it reports
            logger.exception("horse transfer notice failed for %s", transfer_id)
        await _notify(updated, "barn_approved_from", owner_side,
                      _titled(transfer, "The barn approved the transfer of {name}"), "The new owner can accept it now.", user,
                      acting_guardians=acting, acting_text=GUARDIAN_APPROVED, tell_directly=tell_directly,
                      leave_out=[transfer.get("to_owner_user_id")])
        return _transfer_projection(updated)

    async def _accept_as_read(transfer: Dict[str, Any], horse: Dict[str, Any], accepted_row: Dict[str, Any],
                              archive: Dict[str, Any], horse_updates: Dict[str, Any]) -> None:
        """The legacy acceptance's request row, archive and owner write in one transaction, the owner write holding only
        while the horse's barn and owner fields are as read (the staged path's continuity._horse_guard) and so is the
        last transfer that set them (the lead, 17 Nov 2026; the reverse of #1554). A management "completed" transfer
        landing since leaves this one refused and the request open: otherwise the row would name as the earlier owner
        (from_owner_people) someone this acceptance never replaced."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        transfer_id = transfer["id"]
        ready = HTTPException(409, "Transfer must be ready for new-owner acceptance.")
        changed = HTTPException(409, {"code": "horse_ownership_changed",
                                      "message": "The horse's owner changed while this transfer was being accepted. "
                                                 "Check the horse's owner with the barn before accepting again."})
        as_read = {**continuity._horse_guard(horse), "ownership_transfer_last_id": horse.get("ownership_transfer_last_id")}

        async def apply(session):
            care = await emergency_vet_record.transfer_updates_for(
                db, horse, horse_updates, transfer_id, horse_updates["ownership_transfer_last_at"], session=session)
            claimed = await db[TRANSFER_REQUEST_COLLECTION].update_one(
                {"id": transfer_id, "to_owner_user_id": transfer.get("to_owner_user_id"),
                 "status": {"$in": ["pending_acceptance", "barn_approved"]}}, accepted_row, session=session)
            if claimed.matched_count == 0:
                raise ready
            await db[TRANSFER_ARCHIVE_COLLECTION].insert_one(archive, session=session)
            moved = await db.horses.update_one(as_read, {"$set": {**horse_updates, **care}}, session=session)
            if moved.matched_count != 1:
                raise changed

        try:
            await continuity._in_transaction(db, apply)
        except PyMongoError as exc:
            retry = HTTPException(409, {"code": "horse_transfer_retry",
                                        "message": "The transfer was not accepted. Check the transfer, then try again."})
            if not exc.has_error_label("UnknownTransactionCommitResult"):
                raise retry from None
            # The outcome is unknown, but all three writes are one transaction: the request row says which (#1554).
            # Accepted, it landed and the rest of the acceptance runs. Not yet is no proof it failed (a commit not yet
            # majority-acknowledged can land after this read), so the answer stays unknown. Accepting again is safe:
            # if this one lands, the request is no longer open and the claim above refuses the second.
            try:
                landed = await db[TRANSFER_REQUEST_COLLECTION].with_options(read_concern=ReadConcern("majority")).find_one(
                    {"id": transfer_id, "status": "accepted", "archive_id": accepted_row["$set"]["archive_id"]}, {"_id": 1})
            except PyMongoError:   # the same failover can fail this read too: still unknown, never a 500
                landed = None
            if not landed:
                import logging
                logging.getLogger(__name__).error(
                    "transfer %s acceptance: commit outcome unknown and the row not yet accepted; if it lands, the rest "
                    "of the acceptance (list, notices, continuity) has not run", transfer_id)
                raise HTTPException(409, {"code": "horse_transfer_outcome_unknown", "transfer_id": transfer_id,
                                          "message": "We couldn't confirm whether this transfer was accepted. Check the "
                                                     "transfer before accepting it again."}) from None

    @router.post("/{transfer_id}/accept")
    async def accept_transfer(
        transfer_id: str,
        body: TransferAccept,
        user=Depends(get_current_user),
    ):
        transfer = await _load_transfer(transfer_id)
        if hlc_features.enabled(hlc_features.STAGED_TRANSFERS):
            return await _accept_staged(transfer, body, user)
        await _finish_acceptance_effects(transfer, user)  # a retry after an accepted transfer finishes its steps,
        await _finish_grant_hold(transfer, user)  # its hold
        await _finish_arrival(transfer, user)     # and its arrival, so a failing copy never holds back the hold
        if transfer.get("requires_barn_approval") and transfer.get("status") != "barn_approved":
            raise HTTPException(409, "Barn approval is required before new-owner acceptance.")
        if transfer.get("status") not in {"pending_acceptance", "barn_approved"}:
            raise HTTPException(409, "Transfer must be ready for new-owner acceptance.")
        await _refuse_all_but_the_new_owner(transfer, user)
        horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found.")

        snapshot = await _build_export_snapshot(transfer, horse)
        previous_owners = await _people_who_own(horse)
        now = _now_iso()
        archive_id = f"hta_{uuid.uuid4().hex[:24]}"
        horse_updates = {
            "owner_id": transfer.get("to_owner_user_id"),
            "primary_owner_id": transfer.get("to_owner_user_id"),
            "owner_user_id": transfer.get("to_owner_user_id"),
            "secondary_owner_ids": [],
            "owner_user_ids": [transfer.get("to_owner_user_id")],
            "ownership_transfer_last_id": transfer_id,
            "ownership_transfer_last_at": now,
        }
        # The barn the horse is at now, which a facility move since the transfer began may have changed.
        here = horse.get("barn_id")
        arrived_from = here if transfer.get("destination_barn_id") and transfer["destination_barn_id"] != here else None
        if transfer.get("destination_barn_id"):
            horse_updates["barn_id"] = transfer["destination_barn_id"]

        archive = archive_document(archive_id=archive_id, transfer_id=transfer_id, horse_id=transfer["horse_id"],
                                   created_at=now, snapshot=snapshot)
        accepted_row = {"$set": {
                "status": "accepted",
                "accepted_at": now,
                "updated_at": now,
                "acceptance_reason_provided": bool(body.reason),
                "archive_id": archive_id,
                "from_owner_people": previous_owners,  # the acceptance rewrites the horse, and a retry still tells them
                "arrived_from_barn_id": arrived_from,   # a retry finishes carrying the horse's history from here
                "arrival": "due" if arrived_from else "none",   # "none": no barn change, nothing to carry
                "acceptance_notices": "due",  # FF-07-R008: cleared once they are sent
                "acceptance_effects": "due",  # the list, Care Ledger and audit steps below; a retry finishes them
            }}
        await _accept_as_read(transfer, horse, accepted_row, archive, horse_updates)
        await _acceptance_effects({**transfer, **accepted_row["$set"]}, user)
        # FF-07-R004 gap 3: the previous owner's grants wait for the new owner (switch-gated).
        # Last, after the equipment and the audit row; a retry finishes it if it fails.
        await transfer_grant_review.hold_prior_owner_grants(
            db, horse=horse, transfer_id=transfer_id, new_owner_id=transfer["to_owner_user_id"], issued_before=now)
        if arrived_from:
            # After the audit row and the hold: the acceptance is committed, so a failing copy doesn't fail it.
            # The sale-arrival sweep (or the new owner's retry) finishes what this pass couldn't.
            try:
                await _arrive(transfer_id, transfer["horse_id"], arrived_from, transfer["destination_barn_id"], now)
            except Exception:
                logger.exception("Transfer %s: carrying the horse's history failed; the sweep retries", transfer_id)
        updated = await db[TRANSFER_REQUEST_COLLECTION].find_one({"id": transfer_id}, {"_id": 0})
        await _notify_accepted(updated, user)
        return _transfer_projection(updated)

    async def _notify_accepted(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """Sent at acceptance; a retry by the new owner sends only what is
        missing, and only while this transfer's acceptance notices are still
        due (never for a transfer accepted before these notices existed).
        Dated at the acceptance, not the retry."""
        if transfer.get("acceptance_notices") != "due":
            return
        when = transfer.get("accepted_at")
        sent = await _notify(transfer, "accepted", _owners_when_accepted(transfer),
                             _titled(transfer, "{name} has a new owner"), "The new owner accepted the transfer.", user,
                             occurred_at=when)

        async def managers() -> List[str]:
            barns = [transfer.get("source_barn_id")]
            if transfer.get("destination_barn_id") and transfer.get("destination_barn_id") not in barns:
                barns.append(transfer.get("destination_barn_id"))
            out: List[str] = []
            for barn in barns:
                out += await _transfer_admins(barn)
            return out
        waiting = continuity.waiting_on(transfer)
        sent_barn = await _notify(transfer, "accepted_barn", managers(), _titled(transfer, "{name} has a new owner"),
                                  f"The transfer was accepted. {waiting} still to do in Transfers." if waiting else
                                  "The transfer was accepted. Care records and grants follow the transfer's terms.",
                                  user, occurred_at=when, link="/horse-transfers" if waiting else None)
        if sent is not None and sent_barn is not None:
            await db[TRANSFER_REQUEST_COLLECTION].update_one(
                {"id": transfer["id"], "acceptance_notices": "due"}, {"$set": {"acceptance_notices": "sent"}})

    async def _arrive(transfer_id: str, horse_id: str, source: str, destination: str, now: str) -> None:
        from core.horse_moves import arrive_after_sale
        await arrive_after_sale(db, transfer_id, horse_id, source, destination, now)

    async def _acceptance_effects(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """What follows the legacy acceptance's commit: the new owner off the horse's removed list, the old barn's Care
        Ledger notes left behind, and the audit row. Claimed the way a sale's arrival is (core/horse_moves): one pass at
        a time; a failing pass hands its claim back; a claim left by a pass that died is taken over after ten minutes;
        "done" only once all three ran. Each is safe to repeat: the list is a $pull matched on this transfer as the
        horse's latest (so a later owner's fence stands), the Care Ledger move is guarded on each section as read, and
        the audit row is written only if this acceptance has none. A retry runs them when an unknown commit landed
        after the route answered (CodeRabbit on #1560).

        The transfer has committed by now, so nothing here fails the acceptance (as a failing arrival copy doesn't),
        not a step and not the claim's own bookkeeping: a failure is logged and the work stays due, or stays claimed for
        the ten-minute takeover. The audit row is required (record_required raises), so a lost row is seen and retried,
        never marked done; it is written even after a later transfer. The Care Ledger move runs only while this transfer
        is the horse's latest (a later move is its own), and stays fail-open by Care's design: a note made before the
        move is not shown anyway (NOTE_MADE)."""
        from datetime import timedelta
        from core.horse_moves import ARRIVAL_CLAIM_MINUTES
        claimed_at_dt = datetime.now(timezone.utc)
        claimed_at = claimed_at_dt.isoformat()
        stale = (claimed_at_dt - timedelta(minutes=ARRIVAL_CLAIM_MINUTES)).isoformat()
        mine = {"id": transfer["id"], "acceptance_effects": "running", "acceptance_effects_claimed_at": claimed_at}
        try:
            claimed = await db[TRANSFER_REQUEST_COLLECTION].update_one(
                {"id": transfer["id"], "status": "accepted",
                 "$or": [{"acceptance_effects": "due"},
                         {"acceptance_effects": "running", "acceptance_effects_claimed_at": {"$lt": stale}}]},
                {"$set": {"acceptance_effects": "running", "acceptance_effects_claimed_at": claimed_at}})
        except Exception:
            logger.exception("Transfer %s: the steps after acceptance could not be claimed; they stay due", transfer["id"])
            return
        if not claimed.modified_count:
            return
        try:
            from core.horse_scope import take_off_the_list
            await take_off_the_list(db, transfer["horse_id"], transfer.get("to_owner_user_id"), while_transfer=transfer["id"])
            if transfer.get("arrived_from_barn_id"):
                horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0, "ownership_transfer_last_id": 1})
                if horse and horse.get("ownership_transfer_last_id") == transfer["id"]:
                    from core import care_ledger_turnout  # Care: the old barn's "Care Ledger had" notes stay behind
                    await care_ledger_turnout.horse_moved(db, transfer["horse_id"])
            if not await db.audit_log.find_one({"action": "horse_transfer.accepted", "resource_id": transfer["id"]},
                                               {"_id": 1}):
                await audit.record_required(
                    action="horse_transfer.accepted",
                    user=user,
                    barn_id=transfer.get("destination_barn_id") or transfer.get("source_barn_id"),
                    resource_type="horse_transfer",
                    resource_id=transfer["id"],
                    metadata={
                        "horse_id": transfer["horse_id"],
                        "categories": transfer.get("categories") or [],
                        "policy_version": TRANSFER_POLICY_VERSION,
                        "archive_id": transfer.get("archive_id"),
                    },
                    _db=db,
                )
        except Exception:
            logger.exception("Transfer %s: a step after acceptance failed; the new owner's retry finishes it",
                             transfer["id"])
            try:
                await db[TRANSFER_REQUEST_COLLECTION].update_one(mine, {"$set": {"acceptance_effects": "due"}})
            except Exception:   # left claimed: the ten-minute takeover finds it
                logger.exception("Transfer %s: the claim could not be handed back", transfer["id"])
            return
        try:
            await db[TRANSFER_REQUEST_COLLECTION].update_one(mine, {"$set": {"acceptance_effects": "done"}})
        except Exception:   # left claimed: a takeover repeats steps that are safe to repeat
            logger.exception("Transfer %s: the steps ran but could not be marked done", transfer["id"])

    async def _finish_acceptance_effects(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """A retry by the new owner runs the steps an acceptance left due, even after a later transfer: the audit row
        is still owed, and the list pull and the Care Ledger move each check this transfer is the latest themselves."""
        if transfer.get("status") != "accepted" or transfer.get("acceptance_effects") not in ("due", "running") or not (
                user.get("id") == transfer.get("to_owner_user_id") or await _accepts(user, transfer)):
            return
        await _acceptance_effects(transfer, user)

    async def _finish_arrival(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """A retry by the new owner finishes an arrival a failure cut short, while this transfer is the horse's latest."""
        source, destination = transfer.get("arrived_from_barn_id"), transfer.get("destination_barn_id")
        if transfer.get("status") != "accepted" or transfer.get("arrival") not in ("due", "carrying") or not source or not destination or not (
                user.get("id") == transfer.get("to_owner_user_id") or await _accepts(user, transfer)):
            return
        horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0, "barn_id": 1, "ownership_transfer_last_id": 1})
        if horse and horse.get("ownership_transfer_last_id") == transfer["id"] and horse.get("barn_id") == destination:
            await _arrive(transfer["id"], transfer["horse_id"], source, destination, _now_iso())

    async def _finish_grant_hold(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        """FF-07-R004 gap 3: an accepted transfer's new owner coming back (a
        retry) finishes the hold of the previous owner's grants, which is safe
        to repeat and only reaches grants issued before the acceptance."""
        if transfer.get("status") != "accepted" or not (user.get("id") == transfer.get("to_owner_user_id") or await _accepts(user, transfer)):
            return
        # FF-07-R008: notices a failure kept from the acceptance are sent now (never twice).
        await _notify_accepted(transfer, user)
        horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0})
        # Only while this transfer is still the horse's latest: a later transfer's
        # new owner reviews from then on.
        if horse and horse.get("ownership_transfer_last_id") == transfer["id"]:
            await transfer_grant_review.hold_prior_owner_grants(
                db, horse=horse, transfer_id=transfer["id"], new_owner_id=transfer["to_owner_user_id"],
                issued_before=transfer.get("accepted_at"))

    async def _accept_staged(transfer: Dict[str, Any], body: TransferAccept, user: Dict[str, Any]):
        request_id = continuity.request_id_of(body.request_id)
        accepted = ((transfer.get("continuity") or {}).get("stages") or {}).get("acceptance") or {}
        new_owner_side = user.get("id") == transfer.get("to_owner_user_id") or await _accepts(user, transfer)
        if new_owner_side and accepted.get("request_id") == request_id:
            await _finish_grant_hold(transfer, user)  # FF-07-R004 gap 3: finish a hold that failed
            return await _view(user, transfer)  # the same attempt, already recorded
        await _finish_grant_hold(transfer, user)  # a different attempt after acceptance: finish, then 409 below
        if transfer.get("requires_barn_approval") and transfer.get("status") != "barn_approved":
            raise HTTPException(409, "Barn approval is required before new-owner acceptance.")
        if transfer.get("status") not in {"pending_acceptance", "barn_approved"}:
            raise HTTPException(409, "Transfer must be ready for new-owner acceptance.")
        await _refuse_all_but_the_new_owner(transfer, user)
        horse = await db.horses.find_one({"id": transfer["horse_id"]}, {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found.")
        snapshot = await _build_export_snapshot(transfer, horse)
        updated = await continuity.accept(
            db, user, transfer, horse, request_id=request_id, reviewed_version=body.review_version,
            reason=body.reason, snapshot=snapshot, policy_version=TRANSFER_POLICY_VERSION,
            previous_owner_people=await _people_who_own(horse))
        # FF-07-R004 gap 3: the previous owner's grants wait for the new owner (switch-gated).
        await transfer_grant_review.hold_prior_owner_grants(
            db, horse=horse, transfer_id=transfer["id"], new_owner_id=transfer["to_owner_user_id"],
            issued_before=updated.get("accepted_at"))
        await audit.record(
            action="horse_transfer.accepted",
            user=user,
            barn_id=transfer.get("source_barn_id"),
            resource_type="horse_transfer",
            resource_id=transfer["id"],
            metadata={
                "horse_id": transfer["horse_id"],
                "categories": transfer.get("categories") or [],
                "policy_version": TRANSFER_POLICY_VERSION,
                "archive_id": updated.get("archive_id"),
                "staged": True,
                "physical_movement": updated["continuity"]["stages"]["physical_movement"]["state"],
            },
            _db=db,
        )
        await _notify_accepted(updated, user)
        return await _view(user, updated)

    async def _staged_transfer(transfer_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        # The switch governs new staged acceptances. A transfer already accepted
        # in stages keeps its actions, so it can always be finished.
        transfer = await _load_transfer(transfer_id)
        if not transfer.get("continuity") or not await _can_view_transfer(user, transfer):
            raise HTTPException(404, "Transfer request not found.")
        return await continuity.sync_physical(db, transfer)

    async def _refuse_a_minor_new_owner(transfer: Dict[str, Any], user: Dict[str, Any]) -> None:
        if user.get("id") == transfer.get("to_owner_user_id") and not await _accepts(user, transfer):
            raise HTTPException(403, owners.MINOR_OWNER_MESSAGE)

    @router.post("/{transfer_id}/start-move")
    async def start_transfer_move(transfer_id: str, body: TransferMoveStart, user=Depends(get_current_user)):
        transfer = await _staged_transfer(transfer_id, user)
        await _refuse_a_minor_new_owner(transfer, user)
        return await _view(user, await continuity.start_move(db, user, transfer, note=body.note))

    @router.post("/{transfer_id}/successor-access")
    async def retry_successor_access(transfer_id: str, user=Depends(get_current_user)):
        transfer = await _staged_transfer(transfer_id, user)
        await _refuse_a_minor_new_owner(transfer, user)
        view = continuity.project(user, transfer, await _accepts(user, transfer))
        if not view["can_retry_successor_access"]:
            raise HTTPException(409, "There is no failed access step to retry.")
        await continuity.grant_successor_access(db, transfer)
        return await _view(user, await _load_transfer(transfer_id))

    @router.post("/{transfer_id}/reconcile")
    async def reconcile_transfer(transfer_id: str, body: TransferReconcile, user=Depends(get_current_user)):
        transfer = await _staged_transfer(transfer_id, user)
        await _refuse_a_minor_new_owner(transfer, user)
        request_id = continuity.request_id_of(body.request_id)
        updated = await continuity.reconcile(
            db, user, transfer, request_id=request_id, continuity_version=body.continuity_version,
            acknowledged=body.acknowledged_item_ids, note=body.note)
        if updated is not transfer:
            await audit.record(
                action="horse_transfer.reconciled",
                user=user,
                barn_id=updated["continuity"]["stages"]["physical_movement"].get("to_barn_id")
                or transfer.get("source_barn_id"),
                resource_type="horse_transfer",
                resource_id=transfer_id,
                metadata={"horse_id": transfer["horse_id"],
                          "acknowledged_items": len(body.acknowledged_item_ids)},
                _db=db,
            )
        return await _view(user, updated)

    from core import care_editor_commands as editors
    editors.register_source(router, db, get_current_user, "transfer")
    async def transfer_subject(body, user, context):
        if body.horse_id != context['subject_id']: raise HTTPException(422, "Transfer belongs to another horse.")
        await _what_a_transfer_needs(body, user)
    editors.bind(router, db, get_current_user, "transfer", "create", create_transfer, model=TransferCreate, validator=transfer_subject,
                 project_result=lambda row: {"id": row["id"], "status": row["status"]})
    async def cancel_subject(body, user, context):
        transfer = await _load_transfer(body.get('transfer_id'))
        if transfer.get('horse_id') != context['subject_id']: raise HTTPException(404, "Transfer unavailable.")
        await _what_a_cancel_needs(transfer, user)
    editors.bind(router, db, get_current_user, "transfer", "cancel", cancel_transfer, arguments={"transfer_id": lambda body, ctx: body.get('transfer_id')}, body_transform=lambda body, ctx: TransferStatusPatch(), validator=cancel_subject)

    return router


def build_ownership_completion_router(*, db, get_current_user) -> APIRouter:
    """Unmounted P0 ownership adapter; existing product router is unchanged.

    G3 must integrate both terminal paths, current source/client transport and
    action/read/writer participants together before mounting this router.
    """
    from core.horse_ownership_transfers import register_ownership_editor
    router = APIRouter(prefix="/horse-transfers", tags=["horse-ownership-completion"])
    register_ownership_editor(router, db=db, get_current_user=get_current_user, action="accept")
    return router
