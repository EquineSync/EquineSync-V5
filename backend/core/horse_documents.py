"""core/horse_documents.py — owner horse documents (D-V11, FD-2026-09-20-12; G1 A9).

Externally issued certificates a horse carries through its life: Coggins or
EIA results, certificates of veterinary inspection (CVIs) and vaccination
certificates. They are the horse owner's documents, uploaded by the owner or
by a provider on the owner's behalf into the horse's documents from Gate A,
and shared routinely for transport, boarding or training enrolment and
competition entry. They sit outside the Premium gate. Laboratory reports,
imaging and other clinical results are not this class: they stay behind
Gate B as part of the veterinary record, and a request to file one here is
refused by kind.

Storage is the provider-document plumbing (storage.py presigned PUT and
signed reads; the intent-and-confirm pattern of core/provider_documents.py)
with its own collection, document class, access rules and audit. Storage
does not mean EquineSync issued, validated or certified the contents; the
row records provenance (who uploaded, in which role) and the certificate's
own dates as entered.

Access:
  read      the horse's owner; the facility's staff with ``health:read`` on a
            horse in their barn; a provider holding an active grant on the
            horse. Guardians and other providers do not see them.
  upload    the owner, or a granted provider on the owner's behalf; with
            ``CARE_STAFF_CERTIFICATE_FILING_ENABLED`` on, also the barn's staff
            with health:read and health:write, on the owner's behalf (founder,
            7 Nov 2026). Whoever files it, the owner sees who filed it, in which
            role and barn, and who issued it, on every path that shows the
            owner the document, and is told when barn staff file one.
  confirm   the uploader.
  archive   the owner only. Retention removes the object first and the row
            thirty days later (core/retention.py).
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from fastapi import HTTPException

from core.community_help import notify_users
from core.horse_scope import REMOVED_FIELD
from core.leasee_grants import is_owner_of
from core.permissions import has_capability
from core.provider_access import is_provider_user, require_provider_horse_access
from core.tenancy import resolve_barn_id
from storage import UploadIntent, build_key, get_provider, validate_upload

COLLECTION = "horse_documents"
# Founder, 7 Nov 2026 (D-V11): barn staff may file a client's certificate on the owner's behalf. Off by default.
STAFF_FILING_ENV = "CARE_STAFF_CERTIFICATE_FILING_ENABLED"
FILED_FOR_OWNER_EVENT = "document.filed_for_owner"
STORAGE_KIND = "document"  # pdf, jpeg, png up to 20 MB (storage.ALLOWED_MIME / MAX_BYTES)
HEALTH_READ = "health:read"

DOCUMENT_KINDS = ("coggins_eia", "cvi", "vaccination_certificate")
KIND_LABELS = {
    "coggins_eia": "Coggins / EIA result",
    "cvi": "Certificate of veterinary inspection",
    "vaccination_certificate": "Vaccination certificate",
}
# Named in D-V11 as Gate B material; refused here so they are never filed as a certificate.
GATE_B_KINDS = ("lab_result", "imaging", "clinical_result", "vet_report", "treatment_plan")

STATUS_PENDING = "upload_pending"
STATUS_UPLOADED = "uploaded"
# G1 WS-E documents (ES-FEAT-DOCUMENTS-009, -011, -012): a document the barn
# declined (with a reason), one its owner or the barn revoked (no longer
# served), and one replaced by a correction (kept as history).
STATUS_DECLINED = "declined"
STATUS_REVOKED = "revoked"
STATUS_SUPERSEDED = "superseded"
LISTED_STATUSES = (STATUS_UPLOADED, STATUS_DECLINED)
HISTORY_STATUSES = (STATUS_REVOKED, STATUS_SUPERSEDED)
# FF-31-R006: only a listed document's bytes are served. A version replaced by a correction stays as history (its
# title and when it was replaced) but its file is no longer served, as a file kept in private recovery already was:
# a correction is how a wrong file is taken back.
SERVED_STATUSES = LISTED_STATUSES
SUPERSEDED_NOT_SERVED = "This version was replaced by a correction and is no longer served"
REQUESTS_COLLECTION = "horse_document_requests"
EXPIRY_SOON_DAYS = 30
READ_TTL_MINUTES = 15
UPLOAD_TTL_MINUTES = 15

VIEWER_OWNER, VIEWER_FACILITY, VIEWER_PROVIDER = "owner", "facility", "provider"
VIEWER_MINOR_OWNER = "minor_owner"   # reads as an owner does and writes nothing (founder C103)

SAFE_FIELDS = (
    "id", "horse_id", "horse_name", "barn_id", "owner_user_id", "kind", "kind_label", "title", "filename",
    "mime_type", "byte_size", "status", "sha256", "issued_at", "expires_at", "issuer", "issuer_entry",
    "uploaded_by_user_id", "uploaded_by_role", "uploaded_by_name", "uploaded_by_barn_name", "created_at", "uploaded_at", "archived_at",
    "declined_at", "declined_by_name", "decline_reason", "revoked_at", "revoked_by_name", "revoked_by_role", "revoke_reason",
    "supersedes_document_id", "superseded_by_document_id", "superseded_at", "correction_reason", "request_id", "expiry_state",
)


def expiry_state(row: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """ES-FEAT-DOCUMENTS-010: none, valid, expiring_soon (within 30 days) or expired."""
    value = row.get("expires_at")
    if not value:
        return None
    try:
        exp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if exp < now:
        return "expired"
    if exp <= now + timedelta(days=EXPIRY_SOON_DAYS):
        return "expiring_soon"
    return "valid"


def owner_user_ids(horse: Dict[str, Any]) -> List[str]:
    ids = [horse.get(k) for k in ("owner_id", "primary_owner_id", "owner_user_id")]
    for k in ("secondary_owner_ids", "owner_user_ids"):
        ids.extend(horse.get(k) or [])
    return sorted({i for i in ids if i})


async def manager_user_ids(db, barn_id: str) -> List[str]:
    from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts (call time)
    return await member_ids(db, barn_id, ["admin", "barn_manager"])


async def managers_told(db, horse: Dict[str, Any], barn_id: Optional[str]) -> List[str]:
    """The managers to tell about this horse's document: those of the barn it is in now (a document keeps the barn it
    was uploaded in when the horse moves), never one the owner removed (FD-27). Someone on the list who is also an
    owner of the horse stays: the fence is for removed custodians."""
    removed = set(horse.get(REMOVED_FIELD) or []) - set(owner_user_ids(horse))
    return [uid for uid in await manager_user_ids(db, horse.get("barn_id") or barn_id) if uid not in removed]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _coll(db):
    return getattr(db, COLLECTION)


def new_id() -> str:
    return f"hdoc_{uuid.uuid4().hex[:24]}"


def safe_document(row: Dict[str, Any]) -> Dict[str, Any]:
    row = {**row, "expiry_state": expiry_state(row)}
    """Every response uses this projection: never the storage key or URLs."""
    out = {field: row.get(field) for field in SAFE_FIELDS}
    out["kind_label"] = KIND_LABELS.get(row.get("kind"), row.get("kind"))
    out["issuer_entry"] = row.get("issuer_entry") or ("typed" if row.get("issuer") else None)   # always so, older rows too
    from core import care_document_review  # FF-10-R007 slice 3: the review and a stated unknown expiry, when on
    if care_document_review.enabled():
        out.update(care_document_review.projected(row))
    return out


def issuer_fields(issuer: Optional[str]) -> Dict[str, Any]:
    """Who issued it, as the person adding the document typed it. Nothing fills this from a model's reading of the file;
    ``issuer_entry`` says so on the record, including for a vet's name they typed answering an AI draft's question."""
    issuer = (issuer or "").strip()[:160] or None
    return {"issuer": issuer, "issuer_entry": "typed" if issuer else None}


def _clean_filename(filename: str) -> str:
    name = (filename or "").strip().replace("\\", "/").split("/")[-1]
    if not name:
        raise HTTPException(422, "filename is required")
    return name[:120]


def _clean_date(value: Optional[str], field: str) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"{field} must be an ISO date")
    return str(value)[:32]


async def _is_minor(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """A known minor by any age record (founder C26). An explicit unknown age fails closed, as billing_access does; an
    account with no age at all is an adult's legacy access."""
    from core.billing_access import is_minor_account
    from core.leasee_grants import _known_minor
    account = await db.users.find_one({"id": user.get("id")}, {"_id": 0, "minor_status": 1, "birthdate": 1}) or user
    return is_minor_account(account) or await _known_minor(db, user.get("id"), horse.get("barn_id") or "")


# FD11 (founder, 10 Nov 2026: "Yes health docs follow the horse"): a horse's documents follow it to its next owner,
# keeping who filed each one and when (D-V11). A filing or revocation made on the owner's side under an earlier
# ownership is flagged as a previous owner's. Their name stays unless they were a minor or acted for one, so a child's
# name never reaches the buyer (lead, 10 Nov 2026). Who was on the owner's side, and whether a minor was, is stamped
# when the act is made and never re-derived to un-hide a name: a barn record ending or a birthday changes nothing.
async def owner_side_people(db, horse: Dict[str, Any]) -> Set[str]:
    """The horse's owners now: every owner field, and the people behind an owner record (founder B7-5)."""
    from core.leasee_grants import people_behind
    named = owner_user_ids(horse)
    return set(named) | set(await people_behind(db, named))


async def _any_minor(db, ids: Iterable[Any], barns: Iterable[str], cache: Dict[Tuple[str, str], bool]) -> bool:
    for user_id in sorted({i for i in ids if isinstance(i, str) and i}):
        for barn in sorted(set(barns)):
            key = (user_id, barn)
            if key not in cache:
                cache[key] = await _is_minor(db, {"id": user_id}, {"barn_id": barn})
            if cache[key]:
                return True
    return False


async def owner_side_stamp(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, *, act: str) -> Dict[str, Any]:
    """Written with an owner-side filing (``act="filed"``) or revocation (``act="revoked"``): who was on the owner's
    side, and whether the actor or any owner was a minor (a guardian acts for one). Never shown; ids only."""
    if viewer != VIEWER_OWNER:
        return {}
    people = await owner_side_people(db, horse)
    minor = await _any_minor(db, people | {user.get("id")}, [horse.get("barn_id") or ""], {})
    return {f"{act}_owner_side_ids": sorted(people), f"{act}_name_withheld_later": minor}


async def view_context(db, horse: Dict[str, Any]) -> Dict[str, Any]:
    """What ``view`` needs, worked out once per request: the horse's owners now, and a cache of minor checks."""
    return {"people": await owner_side_people(db, horse), "minor": {}, "deciders": None}


async def _current_deciders(db, horse: Dict[str, Any], ctx: Dict[str, Any]) -> Set[str]:
    """Who decides for the horse now: its owners, and a minor owner's verified guardians with the minor they act for
    (provider_dormancy.deciders, as the ledger reads it). Worked out once, and only when a row needs it."""
    if ctx["deciders"] is None:
        from core.provider_dormancy import deciders
        decide = await deciders(db, horse)
        ctx["deciders"] = ctx["people"] | set(decide) | {v for v in decide.values() if v}
    return ctx["deciders"]


async def _earlier(db, horse: Dict[str, Any], row: Dict[str, Any], ctx: Dict[str, Any], act: str, actor_field: str) -> bool:
    people = ctx["people"]
    actor = row.get(actor_field)
    if isinstance(actor, str) and (actor in people or actor in await _current_deciders(db, horse, ctx)):
        return False   # the actor still decides for the horse: an owner, or a current minor owner's guardian
    stamped = row.get(f"{act}_owner_side_ids")
    if isinstance(stamped, list):
        return not (set(stamped) & people)
    filed_under = row.get("owner_user_id")          # older rows: the owner the document was filed under
    return not (isinstance(filed_under, str) and filed_under in people)


async def _name_withheld(db, horse: Dict[str, Any], row: Dict[str, Any], act: str, actor_field: str,
                         ctx: Dict[str, Any]) -> bool:
    stamp = row.get(f"{act}_name_withheld_later")
    if stamp is True:
        return True
    if stamp is None:
        # A row from before the stamp: who was on the owner's side then (a minor co-owner, a minor behind an owner
        # record) can no longer be known, so a previous owner's name is not sent (lead: a child's name never reaches
        # the buyer).
        return True
    ids = {row.get(actor_field), row.get("owner_user_id"), *(row.get(f"{act}_owner_side_ids") or [])}
    barns = {b for b in (horse.get("barn_id"), row.get("barn_id")) if b} or {""}
    return await _any_minor(db, ids, barns, ctx["minor"])   # fail closed for rows older than the stamp, or later news


async def view(db, horse: Dict[str, Any], row: Dict[str, Any], ctx: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``safe_document`` for a reader of this horse, with the previous-owner provenance (FD11)."""
    ctx = ctx or await view_context(db, horse)
    out = safe_document(row)
    out["filed_by_previous_owner"] = (row.get("uploaded_by_role") == VIEWER_OWNER
                                      and await _earlier(db, horse, row, ctx, "filed", "uploaded_by_user_id"))
    out["revoked_by_previous_owner"] = (row.get("revoked_by_role") == VIEWER_OWNER
                                        and await _earlier(db, horse, row, ctx, "revoked", "revoked_by_user_id"))
    if out["filed_by_previous_owner"] and await _name_withheld(db, horse, row, "filed", "uploaded_by_user_id", ctx):
        out["uploaded_by_name"] = None
        # The filename is typed text too ("Emma_coggins.pdf"): withheld with the name it may carry.
        out["filename"] = None
    if out["revoked_by_previous_owner"] and await _name_withheld(db, horse, row, "revoked", "revoked_by_user_id", ctx):
        out["revoked_by_name"] = None
    return out


_EXTENSIONS = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
               "image/heic": ".heic"}


def neutral_filename(row: Dict[str, Any]) -> str:
    """A download name that says what the document is and when it arrived, from nothing anyone typed."""
    label = re.sub(r"[^A-Za-z0-9]+", "-", str(KIND_LABELS.get(row.get("kind")) or "document")).strip("-") or "document"
    day = next((str(row[f])[:10] for f in ("uploaded_at", "created_at") if row.get(f)), "")
    mime = str(row.get("mime_type") or "").split(";")[0].strip().lower()
    return f"{label}{'-' + day if day else ''}{_EXTENSIONS.get(mime, '')}"


async def filename_withheld(db, horse: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """True when the row has a filename that ``view`` withholds from this horse's readers."""
    return bool(row.get("filename")) and not (await view(db, horse, row)).get("filename")


async def download_name(db, horse: Dict[str, Any], row: Dict[str, Any], stored_name: str) -> str:
    """The name a downloaded copy is saved under: the stored one, unless ``view`` withholds the filename from this
    horse's readers (a previous owner who was, or acted for, a minor), when it is ``neutral_filename``."""
    return stored_name if (await view(db, horse, row)).get("filename") else neutral_filename(row)


async def read_url_view(db, horse: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """``read_url`` with the document as ``view`` gives it."""
    result = read_url(row)
    return {**result, "document": await view(db, horse, row)}


async def resolve_horse_for_reader(db, user: Dict[str, Any], horse_id: str, *, for_review: bool = False) -> Tuple[Dict[str, Any], str]:
    """The horse and the viewer class, or 404. A provider's access is grant-scoped. FD-27: barn staff the owner
    removed from the horse read it as if it were not there; the fence never applies to its owner or a provider.
    Founder C103: a minor is never an owner independently. One named on the horse reads as ``VIEWER_MINOR_OWNER``.
    Founder C104: a horse's actions are controlled by the minor's guardian, so a verified guardian of a known minor owner
    reads as the owner, whatever their role here, unless the owner side removed them or they are a minor themselves.
    ``for_review`` is opted into by listing, opening and accepting a document only: someone with no health:read reads as
    facility while they may review this horse (FF-10-R007). Export, share and the emergency authorization never opt in."""
    return await _reader_of(db, user, horse_id, await db.horses.find_one({"id": horse_id}, {"_id": 0}),
                            for_review=for_review)


async def holds_guardian_link(db, user: Dict[str, Any]) -> bool:
    """Whether this person holds any guardian link: the guardian reading's first question, the same for every horse."""
    return bool(await db.guardian_links.find_one({"guardian_user_id": user.get("id")}, {"_id": 1}))


async def _reader_of(db, user: Dict[str, Any], horse_id: str, horse: Optional[Dict[str, Any]], *,
                     for_review: bool = False, linked: Optional[bool] = None) -> Tuple[Dict[str, Any], str]:
    """``resolve_horse_for_reader``'s rule for a horse already read (``horse``: its stored row or a horse answer's row,
    which keeps every field the rule reads; None for none).
    ``linked``: whether the person holds any guardian link, when the caller has asked already (a list asks once)."""
    from core.leasee_grants import may_write_as_owner
    # The link's existence first: this runs for every reader, and most hold no guardian link.
    if horse and not is_owner_of(user, horse) and user.get("id") not in (horse.get(REMOVED_FIELD) or []) \
            and (linked if linked is not None else await holds_guardian_link(db, user)) \
            and await may_write_as_owner(db, user, horse) and not await _is_minor(db, user, horse):
        return horse, VIEWER_OWNER
    if is_provider_user(user):
        horse = await require_provider_horse_access(db, user, horse_id)
        return horse, VIEWER_PROVIDER
    if not horse:
        raise HTTPException(404, "Horse not found")
    if is_owner_of(user, horse):
        return horse, VIEWER_MINOR_OWNER if await _is_minor(db, user, horse) else VIEWER_OWNER
    if horse.get("barn_id") == resolve_barn_id(user) and user.get("id") not in (horse.get(REMOVED_FIELD) or []):
        if has_capability(user, HEALTH_READ):
            return horse, VIEWER_FACILITY
        from core import care_document_review
        if for_review and care_document_review.enabled() and await care_document_review.may_review(db, user, horse):
            return horse, VIEWER_FACILITY
    raise HTTPException(404, "Horse not found")


async def emergency_record_reader(db, user: Dict[str, Any], horse_id: str, *, row: Optional[Dict[str, Any]] = None,
                                  linked: Optional[bool] = None) -> Tuple[Dict[str, Any], str]:
    """Who reads a horse's emergency veterinary authorization: the horse and the viewer class, or 404. The one rule
    for every answer that carries the record: GET /horses/{id}/emergency-authorization admits by it
    (routes/safeguarding.py), and a horse row keeps the record only for a reader it admits (``reads_emergency_record``).
    It is ``resolve_horse_for_reader`` without ``for_review``: someone who only reviews the horse's documents never
    reads it. ``row``: the horse as the caller already read it (read once). ``linked``: as ``_reader_of``."""
    horse = row if row is not None else await db.horses.find_one({"id": horse_id}, {"_id": 0})
    return await _reader_of(db, user, horse_id, horse, linked=linked)


async def reads_emergency_record(db, user: Dict[str, Any], row: Dict[str, Any], *,
                                 linked: Optional[bool] = None) -> bool:
    """Whether ``emergency_record_reader`` admits this reader to the horse in ``row`` (a horse answer about to carry the
    record, routes/horses.py)."""
    try:
        await emergency_record_reader(db, user, row["id"], row=row, linked=linked)
    except HTTPException:
        return False
    return True


def is_review_only(user: Dict[str, Any], viewer: str) -> bool:
    """A facility viewer with no health:read, here through ``for_review``: they list, open and accept, and nothing else."""
    return viewer == VIEWER_FACILITY and not has_capability(user, HEALTH_READ)


def refuse_minor_owner(viewer: str) -> None:
    if viewer == VIEWER_MINOR_OWNER:
        raise HTTPException(403, "A minor cannot do this for a horse.")


def staff_filing_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(STAFF_FILING_ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def may_upload(user: Dict[str, Any], viewer: str) -> bool:
    """The owner, a granted provider, and (switch on) barn staff who read and write the barn's health records. A
    reviewer reading only through ``for_review`` holds no health:read, so never files one."""
    if viewer in (VIEWER_OWNER, VIEWER_PROVIDER):
        return True
    return (viewer == VIEWER_FACILITY and staff_filing_enabled()
            and has_capability(user, HEALTH_READ) and has_capability(user, "health:write"))


def require_uploader(viewer: str, user: Optional[Dict[str, Any]] = None) -> None:
    if not may_upload(user or {}, viewer):
        if staff_filing_enabled():
            raise HTTPException(403, "Only the horse's owner, a provider on the owner's behalf, or barn health staff can add a horse document.")
        raise HTTPException(403, "Only the horse's owner, or a provider on the owner's behalf, can add a horse document.")


def staff_may_correct(prior: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Barn staff correct only what their own barn's staff filed: never the owner's or a provider's document, nor one
    another barn's staff filed before the horse moved."""
    return prior.get("uploaded_by_role") == VIEWER_FACILITY and prior.get("barn_id") == horse.get("barn_id")


def require_may_correct(viewer: str, prior: Dict[str, Any], horse: Dict[str, Any]) -> None:
    if viewer == VIEWER_FACILITY and not staff_may_correct(prior, horse):
        raise HTTPException(403, "Barn staff can correct only a document barn staff filed.")


async def uploader_fields(db, horse: Dict[str, Any], viewer: str) -> Dict[str, Any]:
    """Barn staff's filing names the barn, so the owner sees whose staff filed it."""
    if viewer != VIEWER_FACILITY:
        return {}
    from core.tenancy import find_barn_doc   # the barn's one record, as the notice's barn label reads it
    barn = await find_barn_doc(db, horse.get("barn_id"), {"_id": 0, "name": 1}) or {}
    return {"uploaded_by_barn_name": (barn.get("name") or "").strip()[:160] or None}


def filed_for_owner_notice(row: Dict[str, Any], horse: Dict[str, Any]) -> Dict[str, str]:
    """What the owner is told when barn staff file a document: who filed it, where, and who issued it."""
    label = row.get("title") or KIND_LABELS.get(row.get("kind"), "Document")
    barn = f", {row['uploaded_by_barn_name']}" if row.get("uploaded_by_barn_name") else ""
    issued = f" Issued by {row['issuer']} (as typed)." if row.get("issuer") else " No issuer was entered."
    return {"title": f"{label} filed for {horse.get('name') or 'your horse'}",
            "summary": f"{row.get('uploaded_by_name') or 'Barn staff'} (barn staff{barn}) filed it for you.{issued}"[:240]}


# Lead, 7 Nov 2026: whoever filed a document never accepts or declines it. Fixed text, naming no one.
FILER_REVIEW_REFUSAL = "Someone other than the person who filed this document must review it."


def filed_by(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Read from the uploader stored on the row, never from anything the request says."""
    return bool(row.get("uploaded_by_user_id")) and row.get("uploaded_by_user_id") == (user or {}).get("id")


def refuse_filer_review(user: Dict[str, Any], row: Dict[str, Any]) -> None:
    if filed_by(user, row):
        raise HTTPException(403, {"code": "document_filer_review", "message": FILER_REVIEW_REFUSAL})


def owners_told_of_filing(horse: Dict[str, Any], row: Dict[str, Any]) -> List[str]:
    return [uid for uid in owner_user_ids(horse) if uid != row.get("uploaded_by_user_id")]


async def create_upload_intent(
    db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, *, kind: str, filename: str, mime_type: str,
    byte_size: int, title: Optional[str] = None, issued_at: Optional[str] = None, expires_at: Optional[str] = None,
    issuer: Optional[str] = None, supersedes_document_id: Optional[str] = None, correction_reason: Optional[str] = None,
    review_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    require_uploader(viewer, user)
    supersedes = None
    if supersedes_document_id:
        # ES-FEAT-DOCUMENTS-012: a correction replaces a document with a
        # reason; the replaced one stays as history.
        supersedes = await _coll(db).find_one({"id": supersedes_document_id, "horse_id": horse.get("id"), "archived_at": {"$exists": False}}, {"_id": 0})
        if not supersedes or supersedes.get("status") not in (STATUS_UPLOADED, STATUS_DECLINED):
            raise HTTPException(404, "The document to correct was not found on this horse")
        if not (correction_reason or "").strip():
            raise HTTPException(422, "A correction needs its reason")
        require_may_correct(viewer, supersedes, horse)
        kind = supersedes.get("kind") or kind
    if kind in GATE_B_KINDS:
        raise HTTPException(422, "Laboratory reports, imaging and clinical results are part of the veterinary record, not a horse document.")
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(DOCUMENT_KINDS)}")
    filename = _clean_filename(filename)
    validate_upload(STORAGE_KIND, mime_type, byte_size)
    barn_id = horse.get("barn_id") or resolve_barn_id(user)
    key = build_key("default", STORAGE_KIND, f"horse-documents/{horse['id']}", filename, barn_id=barn_id)
    from core import upload_verification
    intent: UploadIntent = get_provider().prepare_upload(
        key=key, mime=mime_type, byte_size=byte_size, ttl_minutes=UPLOAD_TTL_MINUTES,
        **upload_verification.signed_length_kwargs(byte_size),
    )
    now = _now_iso()
    row = {
        "id": new_id(),
        "barn_id": barn_id,
        "horse_id": horse["id"],
        "horse_name": horse.get("name"),
        "owner_user_id": horse.get("owner_id"),
        "kind": kind,
        "title": (title or "").strip()[:160] or KIND_LABELS[kind],
        "filename": filename,
        "mime_type": mime_type,
        "byte_size": int(byte_size),
        "issued_at": _clean_date(issued_at, "issued_at"),
        "expires_at": _clean_date(expires_at, "expires_at"),
        **issuer_fields(issuer),
        "uploaded_by_user_id": user.get("id"),
        "uploaded_by_role": viewer,
        "uploaded_by_name": user.get("full_name") or user.get("email"),
        **(await uploader_fields(db, horse, viewer)),
        **(await owner_side_stamp(db, user, horse, viewer, act="filed")),
        "storage_key": intent.storage_key,
        "storage_provider": get_provider().name(),
        "status": STATUS_PENDING,
        "sha256": None,
        "created_at": now,
        "uploaded_at": None,
        "supersedes_document_id": supersedes["id"] if supersedes else None,
        "correction_reason": (correction_reason or "").strip()[:1000] or None,
        **(review_fields or {}),   # FF-10-R007 slice 3, when on: awaiting review, and a stated unknown expiry
    }
    await _coll(db).insert_one(dict(row))
    return {
        "document": await view(db, horse, row),
        "upload": {
            "upload_url": intent.upload_url,
            "upload_method": intent.upload_method,
            "expires_at": intent.expires_at,
            "mime_type": mime_type,
        },
    }


async def _document_on_horse(db, horse: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    row = await _coll(db).find_one({"id": document_id, "horse_id": horse.get("id")}, {"_id": 0})
    if not row or row.get("archived_at"):
        raise HTTPException(404, "Document not found")
    return row


async def confirm_upload(db, user: Dict[str, Any], horse: Dict[str, Any], document_id: str, *,
                         sha256: Optional[str] = None, byte_size: Optional[int] = None) -> Dict[str, Any]:
    row = await _document_on_horse(db, horse, document_id)
    from core.document_editor_effects import ensure_idle
    ensure_idle(row)
    if row.get("uploaded_by_user_id") != user.get("id"):
        raise HTTPException(403, "Only the uploader can confirm this document.")
    if row.get("status") == STATUS_UPLOADED:
        if row.get("side_effects_pending"):
            # An earlier confirmation stopped part way: finish what it left undone.
            await _after_upload(db, user, horse, row)
            row = await _document_on_horse(db, horse, document_id)
        return await view(db, horse, row)
    if row.get("status") != STATUS_PENDING:
        raise HTTPException(409, "This upload is no longer pending")
    if row.get("uploaded_by_role") == VIEWER_FACILITY:
        # D-V11: a staff upload (by the role stored on the row, whoever calls) becomes a document only while staff filing is on. One already uploaded still finishes
        # what an earlier confirmation left undone (above), so turning the switch off strands nothing.
        require_uploader(VIEWER_FACILITY, user)
    if byte_size is not None and int(byte_size) != int(row.get("byte_size") or 0):
        raise HTTPException(409, "Uploaded size does not match the intent")
    # FF-31-R001 (COMMS_FEATURES=verified_uploads): the store, not the client, says what arrived.
    from core import upload_verification
    from storage import get_provider
    stored = await upload_verification.require_stored_object(
        get_provider(), row.get("storage_key"), byte_size=row.get("byte_size"), mime=row.get("mime_type"))
    update = {"status": STATUS_UPLOADED, "uploaded_at": _now_iso()}
    if stored is not None:
        update["storage_verified_at"] = update["uploaded_at"]
        update["storage_etag"] = stored.get("etag")
    if sha256:
        update["sha256"] = sha256.strip().lower()
    # Claim the row first: of two concurrent confirmations only one moves it
    # out of pending. The side effects are marked pending with it and are safe
    # to run again, so a retry (or the loser of a race) finishes any a failure
    # left undone, and nothing is ever done twice.
    update["side_effects_pending"] = True
    claimed = await _coll(db).update_one({"id": document_id, "status": STATUS_PENDING}, {"$set": update})
    if getattr(claimed, "matched_count", 0) != 1:
        current = await _document_on_horse(db, horse, document_id)
        if current.get("status") == STATUS_UPLOADED:
            if current.get("side_effects_pending"):
                await _after_upload(db, user, horse, current)
                current = await _document_on_horse(db, horse, document_id)
            return await view(db, horse, current)
        raise HTTPException(409, "This upload is no longer pending")
    row.update(update)
    await _after_upload(db, user, horse, row)
    return await view(db, horse, await _document_on_horse(db, horse, row["id"]))


async def _after_upload(db, user: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any]) -> None:
    """What an upload settles: a correction retires the document it replaces,
    and an open request for its kind is fulfilled (once: the request moves out
    of "open" by compare-and-set, and only that write notifies the barn)."""
    document_id, uploaded_at = row["id"], row.get("uploaded_at") or _now_iso()
    if row.get("supersedes_document_id"):
        await _coll(db).update_one({"id": row["supersedes_document_id"], "status": {"$in": [STATUS_UPLOADED, STATUS_DECLINED]}},
                                   {"$set": {"status": STATUS_SUPERSEDED, "superseded_by_document_id": document_id, "superseded_at": uploaded_at}})
    request = await db[REQUESTS_COLLECTION].find_one({"horse_id": horse.get("id"), "kind": row.get("kind"), "status": "open"}, {"_id": 0})
    if request:
        fulfilled = await db[REQUESTS_COLLECTION].update_one(
            {"id": request["id"], "status": "open"},
            {"$set": {"status": "fulfilled", "fulfilled_at": uploaded_at, "fulfilled_by_document_id": document_id}})
        if getattr(fulfilled, "matched_count", 0) == 1:
            await _coll(db).update_one({"id": document_id}, {"$set": {"request_id": request["id"]}})
            await notify_users(db, await managers_told(db, horse, row.get("barn_id")), event_type="document.request_fulfilled",
                               title=f"{KIND_LABELS.get(row.get('kind'), 'Document')} received for {horse.get('name')}",
                               summary=f"{user.get('full_name') or 'The owner'} uploaded the document the barn asked for.", barn_id=horse.get("barn_id"), resource_id=document_id, horse_ids=[horse.get("id")])
    elif not row.get("request_id"):
        # A request this document already fulfilled (a failure struck before
        # the link was written): record it, so a later decline can reopen it.
        done = await db[REQUESTS_COLLECTION].find_one({"fulfilled_by_document_id": document_id}, {"_id": 0, "id": 1})
        if done:
            await _coll(db).update_one({"id": document_id}, {"$set": {"request_id": done["id"]}})
    if row.get("uploaded_by_role") == VIEWER_FACILITY:
        # Barn staff filed it for the owner: one notice per owner under a stable id, written on every run, so a retry
        # after a failure part way sends the ones still missing and never a second copy.
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        notice = filed_for_owner_notice(row, horse)
        for uid in owners_told_of_filing(horse, row):
            nid = f"document-filed:{document_id}:{uid}"
            await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
                "_id": nid, "id": nid, "user_id": uid, "event_id": document_id, "event_type": FILED_FOR_OWNER_EVENT,
                "category": "community_help", **notice, "task_id": None, "subject_horse_ids": [horse.get("id")],
                "occurred_at": uploaded_at, "read_at": None, "created_at": uploaded_at, "barn_id": horse.get("barn_id")}}, upsert=True)
    await _coll(db).update_one({"id": document_id}, {"$unset": {"side_effects_pending": ""}})


async def decline_document(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, document_id: str, *, reason: str) -> Dict[str, Any]:
    """ES-FEAT-DOCUMENTS-009: the barn declines a document with a reason;
    the owner is told and any request for that kind reopens."""
    if viewer != VIEWER_FACILITY or not has_capability(user, "health:write"):
        raise HTTPException(403, "Only barn staff can decline a horse document.")
    row = await _document_on_horse(db, horse, document_id)
    refuse_filer_review(user, row)
    from core.document_editor_effects import ensure_idle
    ensure_idle(row)
    if row.get("status") != STATUS_UPLOADED:
        raise HTTPException(409, "Only an uploaded document can be declined")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required to decline a document")
    stamp = _now_iso()
    update = {"status": STATUS_DECLINED, "declined_at": stamp, "declined_by_user_id": user.get("id"),
              "declined_by_name": user.get("full_name"), "decline_reason": reason.strip()[:1000]}
    changed = await _coll(db).update_one({"id": document_id, "status": row["status"]}, {"$set": update})
    if not changed.matched_count:
        raise HTTPException(409, "The document changed; review its current status before acting")
    if row.get("request_id"):
        await db[REQUESTS_COLLECTION].update_one({"id": row["request_id"]}, {"$set": {"status": "open", "fulfilled_at": None, "fulfilled_by_document_id": None}})
    await notify_users(db, owner_user_ids(horse), event_type="document.declined",
                       title=f"{row.get('title') or KIND_LABELS.get(row.get('kind'), 'Document')} for {horse.get('name')} was declined",
                       summary=update["decline_reason"][:240], barn_id=horse.get("barn_id"), resource_id=document_id, horse_ids=[horse.get("id")])
    row.update(update)
    return await view(db, horse, row)


async def revoke_document(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, document_id: str, *, reason: str) -> Dict[str, Any]:
    """ES-FEAT-DOCUMENTS-011: the owner or the barn revokes a document; it is
    no longer served, stays as history, and the other party is told."""
    if viewer == VIEWER_FACILITY and not has_capability(user, "health:write"):
        raise HTTPException(403, "Only barn staff or the owner can revoke a horse document.")
    if viewer == VIEWER_PROVIDER:
        raise HTTPException(403, "A provider cannot revoke a horse document.")
    refuse_minor_owner(viewer)
    row = await _document_on_horse(db, horse, document_id)
    from core.document_editor_effects import ensure_idle
    ensure_idle(row)
    if row.get("status") not in (STATUS_UPLOADED, STATUS_DECLINED):
        raise HTTPException(409, "This document cannot be revoked in its current state")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required to revoke a document")
    stamp = _now_iso()
    update = {"status": STATUS_REVOKED, "revoked_at": stamp, "revoked_by_user_id": user.get("id"),
              "revoked_by_name": user.get("full_name"), "revoked_by_role": viewer, "revoke_reason": reason.strip()[:1000],
              **(await owner_side_stamp(db, user, horse, viewer, act="revoked"))}
    changed = await _coll(db).update_one({"id": document_id, "status": row["status"]}, {"$set": update})
    if not changed.matched_count:
        raise HTTPException(409, "The document changed; review its current status before acting")
    told = await managers_told(db, horse, row.get("barn_id")) if viewer == VIEWER_OWNER else owner_user_ids(horse)
    await notify_users(db, [t for t in told if t != user.get("id")], event_type="document.revoked",
                       title=f"{row.get('title') or KIND_LABELS.get(row.get('kind'), 'Document')} for {horse.get('name')} was revoked",
                       summary=update["revoke_reason"][:240], barn_id=horse.get("barn_id"), resource_id=document_id, horse_ids=[horse.get("id")])
    row.update(update)
    return await view(db, horse, row)


async def request_document(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, *, kind: str, note: Optional[str], due_date: Optional[str]) -> Dict[str, Any]:
    """ES-FEAT-DOCUMENTS-006: the barn asks the owner for a document by kind."""
    if viewer != VIEWER_FACILITY or not has_capability(user, "health:write"):
        raise HTTPException(403, "Only barn staff can request a horse document.")
    if kind not in DOCUMENT_KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(DOCUMENT_KINDS)}")
    if await db[REQUESTS_COLLECTION].find_one({"horse_id": horse.get("id"), "kind": kind, "status": "open"}):
        raise HTTPException(409, "A request for this document is already open")
    now = _now_iso()
    row = {"id": new_id(), "barn_id": horse.get("barn_id"), "horse_id": horse.get("id"), "horse_name": horse.get("name"), "kind": kind,
           "kind_label": KIND_LABELS.get(kind, kind), "note": (note or "").strip()[:1000] or None, "due_date": _clean_date(due_date, "due_date"),
           "status": "open", "requested_by_user_id": user.get("id"), "requested_by_name": user.get("full_name"), "created_at": now}
    await db[REQUESTS_COLLECTION].insert_one(dict(row))
    await notify_users(db, owner_user_ids(horse), event_type="document.requested",
                       title=f"{row['kind_label']} requested for {horse.get('name')}",
                       summary=(row["note"] or f"Please upload {horse.get('name')}'s {row['kind_label']}") + (f" by {row['due_date'][:10]}" if row["due_date"] else ""),
                       barn_id=horse.get("barn_id"), resource_id=row["id"], horse_ids=[horse.get("id")])
    return row


async def cancel_request(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, request_id: str, *, reason: str) -> Dict[str, Any]:
    if viewer != VIEWER_FACILITY or not has_capability(user, "health:write"):
        raise HTTPException(403, "Only barn staff can cancel a document request.")
    row = await db[REQUESTS_COLLECTION].find_one({"id": request_id, "horse_id": horse.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    from core.document_editor_effects import ensure_idle
    ensure_idle(row)
    if row.get("status") != "open":
        raise HTTPException(409, "Only an open request can be cancelled")
    if not (reason or "").strip():
        raise HTTPException(422, "A reason is required to cancel a request")
    changed = await db[REQUESTS_COLLECTION].update_one({"id": request_id, "status": "open"}, {"$set": {"status": "cancelled", "cancelled_at": _now_iso(), "cancelled_by_user_id": user.get("id"), "cancel_reason": reason.strip()[:1000]}})
    if not changed.matched_count:
        raise HTTPException(409, "The request changed; review its current status before acting")
    return await db[REQUESTS_COLLECTION].find_one({"id": request_id}, {"_id": 0})


# When the person who asked deletes their account (core/account_lifecycle._request_modules). The request is the barn's:
# it stays open, with its note and dates, and only the name goes.
PERSON_FIELDS = ("requested_by_user_id",)
COPIED_TO = (COLLECTION,)   # the other collections ``copies`` names rows in
DELETED_NAME = "Deleted User"


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests that still name ``people``, a deleted account's id or a filter on one."""
    return {"requested_by_user_id": people, "requested_by_name": {"$nin": [None, DELETED_NAME]}}


async def _snapshots(db, uid: str) -> List[Tuple[str, str]]:
    """(document id, field) for each copy of the name a document keeps. One that answered a request, or reopened it when
    declined, holds that request as it was (core/document_editor_effects: a step's ``before``). Copies made since
    December 2026 leave the name out."""
    asked = await db[REQUESTS_COLLECTION].find(unforgotten(uid), {"_id": 0, "horse_id": 1}).to_list(None)
    horses = sorted({request["horse_id"] for request in asked})
    rows = await _coll(db).find({"horse_id": {"$in": horses}, "document_editor_effects": {"$exists": True}},
                                {"_id": 0, "id": 1, "document_editor_effects": 1}).to_list(None) if horses else []
    return [(row["id"], f"document_editor_effects.{key}.steps.{number}.before.requested_by_name")
            for row in rows for key, plan in (row.get("document_editor_effects") or {}).items()
            for number, step in enumerate(plan.get("steps") or [])
            if step.get("collection") == REQUESTS_COLLECTION
            and (step.get("before") or {}).get("requested_by_user_id") == uid
            and step["before"].get("requested_by_name") not in (None, DELETED_NAME)]


async def copies(db, uid: str) -> Dict[str, List[Dict[str, Any]]]:
    """Collection -> filters for the other rows ``forget_person`` changes. A legal hold on one stops the deletion."""
    ids = sorted({document_id for document_id, _field in await _snapshots(db, uid)})
    return {COLLECTION: [{"id": {"$in": ids}}]} if ids else {}


async def forget_person(db, uid: str) -> None:
    """Clear the name of a person whose account is being deleted. The request is last: it is how the hourly pass finds
    the copies that are left."""
    for document_id, field in await _snapshots(db, uid):
        await _coll(db).update_one({"id": document_id}, {"$set": {field: DELETED_NAME}})
    await db[REQUESTS_COLLECTION].update_many(unforgotten(uid), {"$set": {"requested_by_name": DELETED_NAME}})


async def list_requests_for_horse(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows=await db[REQUESTS_COLLECTION].find({"horse_id": horse.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(100)
    return [{k:v for k,v in row.items() if k not in {'document_editor_effects','document_projection_proofs'}} for row in rows]


async def list_expiring_for_barn(db, barn_id: str, *, days: int = 60, now: Optional[datetime] = None,
                                 fenced_horse_ids: Iterable[str] = ()) -> List[Dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    horizon = (now + timedelta(days=days)).isoformat()
    # The barn's horses now: a document keeps the barn it was uploaded in when its horse moves. FD-27: never a horse
    # whose owner removed the reader.
    fenced = set(fenced_horse_ids)
    horses = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1}).to_list(5000)
    query: Dict[str, Any] = {"horse_id": {"$in": [h["id"] for h in horses if h.get("id") and h["id"] not in fenced]},
                             "status": STATUS_UPLOADED, "archived_at": {"$exists": False},
                             "expires_at": {"$ne": None, "$lte": horizon}}
    rows = await _coll(db).find(query, {"_id": 0}).sort("expires_at", 1).to_list(500)
    return [safe_document(r) for r in rows]


async def sweep_document_expiry(db, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """ES-FEAT-DOCUMENTS-010: once when a document enters its last 30 days,
    once when it expires, the owner and the barn's managers are told."""
    now = now or datetime.now(timezone.utc)
    horizon = (now + timedelta(days=EXPIRY_SOON_DAYS)).isoformat()
    rows = await _coll(db).find({"status": STATUS_UPLOADED, "archived_at": {"$exists": False}, "expires_at": {"$ne": None, "$lte": horizon}}, {"_id": 0}).to_list(2000)
    counts = {"expiring_soon": 0, "expired": 0}
    for row in rows:
        state = expiry_state(row, now)
        flag = "expiry_notice_soon_at" if state == "expiring_soon" else "expiry_notice_expired_at" if state == "expired" else None
        if not flag or row.get(flag):
            continue
        horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0}) or {}
        told = owner_user_ids(horse) + await managers_told(db, horse, row.get("barn_id"))
        label = row.get("title") or KIND_LABELS.get(row.get("kind"), "Document")
        when = str(row.get("expires_at"))[:10]
        await notify_users(db, told, event_type=f"document.{state}",
                           title=f"{label} for {horse.get('name') or 'a horse'} {'expired' if state == 'expired' else 'expires soon'}",
                           summary=f"{'Expired' if state == 'expired' else 'Expires'} {when}. Upload the renewed document to replace it.",
                           barn_id=horse.get("barn_id"), resource_id=row["id"], horse_ids=[row.get("horse_id")], now=now)
        await _coll(db).update_one({"id": row["id"]}, {"$set": {flag: now.isoformat()}})
        counts["expiring_soon" if state == "expiring_soon" else "expired"] += 1
    return counts


async def archive_document(db, user: Dict[str, Any], horse: Dict[str, Any], viewer: str, document_id: str) -> Dict[str, Any]:
    if viewer != VIEWER_OWNER:
        raise HTTPException(403, "Only the horse's owner can remove a horse document.")
    row = await _document_on_horse(db, horse, document_id)
    from core.document_editor_effects import ensure_idle
    ensure_idle(row)
    stamp = _now_iso()
    await _coll(db).update_one({"id": document_id}, {"$set": {"archived_at": stamp, "archived_by": user.get("id")}})
    row["archived_at"] = stamp
    return await view(db, horse, row)


async def list_for_horse(db, horse: Dict[str, Any], *, include_pending_for: Optional[str] = None) -> List[Dict[str, Any]]:
    """Uploaded, unarchived documents on one horse, newest first; the caller's
    own pending intents are included so an interrupted upload is visible."""
    query: Dict[str, Any] = {"horse_id": horse.get("id"), "archived_at": {"$exists": False}}
    if include_pending_for:
        query["$or"] = [{"status": {"$in": list(LISTED_STATUSES)}}, {"uploaded_by_user_id": include_pending_for, "status": STATUS_PENDING}]
    else:
        query["status"] = {"$in": list(LISTED_STATUSES)}
    rows = await _coll(db).find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    ctx = await view_context(db, horse)
    return [await view(db, horse, r, ctx) for r in rows]


async def list_history_for_horse(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await _coll(db).find({"horse_id": horse.get("id"), "archived_at": {"$exists": False}, "status": {"$in": list(HISTORY_STATUSES)}}, {"_id": 0}).sort("created_at", -1).to_list(200)
    ctx = await view_context(db, horse)
    return [await view(db, horse, r, ctx) for r in rows]


async def document_refs_for_reader(db, user: Dict[str, Any], horse_id: Optional[str], refs: Any, *, id_key: str,
                                   _may_list: Optional[Dict[str, bool]] = None) -> List[Dict[str, Any]]:
    """FF-31-R006: a request that names a horse's documents stores their ids and the titles they had then. Read back,
    each title comes from the document as it is now, and only while it is still listed (uploaded or declined, not
    archived) and this reader may list the horse's documents (``resolve_horse_for_reader`` with ``for_review``, the
    same test the documents list applies). Otherwise the id stays with no title and ``available: False``, so the
    request still shows that something was attached without naming it. ``_may_list`` caches the reader test per horse
    for a list that spans horses."""
    refs = [r for r in (refs or []) if isinstance(r, dict)]
    if not refs:
        return []
    cache = _may_list if _may_list is not None else {}
    key = str(horse_id or "")
    if key not in cache:
        try:
            await resolve_horse_for_reader(db, user, key, for_review=True)
            cache[key] = True
        except HTTPException:
            cache[key] = False
    current: Dict[str, Dict[str, Any]] = {}
    if cache[key]:
        ids = sorted({str(r.get(id_key)) for r in refs if r.get(id_key)})
        rows = await _coll(db).find(
            {"id": {"$in": ids}, "horse_id": key, "status": {"$in": list(LISTED_STATUSES)},
             "archived_at": {"$exists": False}}, {"_id": 0, "id": 1, "title": 1}).to_list(len(ids) or 1)
        current = {r["id"]: r for r in rows}
    out: List[Dict[str, Any]] = []
    for ref in refs:
        row = current.get(ref.get(id_key))
        out.append({**ref, "title": row.get("title")} if row else {id_key: ref.get(id_key), "title": None, "available": False})
    return out


def _require_servable(row: Dict[str, Any]) -> None:
    if row.get("status") == STATUS_REVOKED:
        raise HTTPException(409, "This document was revoked and is no longer served")
    if row.get("status") == STATUS_SUPERSEDED:
        raise HTTPException(409, SUPERSEDED_NOT_SERVED)
    if row.get("status") not in SERVED_STATUSES:
        raise HTTPException(409, "Document upload has not been confirmed")


async def read_bytes(row: Dict[str, Any]) -> bytes:
    """A storage-backed document's bytes, served by the API itself: for a row whose filename ``view`` withholds,
    whose storage key (and so any signed link) ends in that filename. Same rules as ``read_url``."""
    _require_servable(row)
    try:
        content = await get_provider().fetch(row["storage_key"])
    except Exception:  # noqa: BLE001 - a store error is not a verdict on the document
        content = None
    if content is None:
        raise HTTPException(503, "This document cannot be opened just now. Try again shortly.")
    return content


def read_url(row: Dict[str, Any]) -> Dict[str, Any]:
    _require_servable(row)
    url = get_provider().prepare_read(key=row["storage_key"], ttl_minutes=READ_TTL_MINUTES)
    return {"document": safe_document(row), "url": url, "ttl_minutes": READ_TTL_MINUTES, "mime_type": row.get("mime_type")}


async def document_for_read(db, horse: Dict[str, Any], document_id: str) -> Dict[str, Any]:
    return await _document_on_horse(db, horse, document_id)


async def ensure_horse_document_indexes(db) -> None:
    await _coll(db).create_index([("horse_id", 1), ("status", 1), ("created_at", -1)])
    await _coll(db).create_index([("owner_user_id", 1), ("created_at", -1)])
    await _coll(db).create_index([("archived_at", 1)])
    await db[REQUESTS_COLLECTION].create_index([("horse_id", 1), ("status", 1)])
    await _coll(db).create_index([("expires_at", 1)])
