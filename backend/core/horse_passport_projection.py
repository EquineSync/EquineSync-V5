"""A horse's passport as one read projection (FF-06-R004).

The identity a horse carries, composed for a stated purpose and filtered by who
asks, so an owner, a grantee and a transfer's new owner read the same shape:

- every identity field is ``{value, state, source, as_of, disputed}``:
  ``state`` is ``known`` or ``unknown`` (a blank is never shown as a value),
  ``source`` says where the value came from (the horse profile, or a reasoned
  correction), ``as_of`` when it was last set, and ``disputed`` (with a
  reason) when another horse in the barn shares the name or microchip, or the
  passport record and the profile disagree;
- the passport record's metadata, the horse's life status (from life facts
  when ``HLC_FEATURES=lifecycle_facts`` is on), ``generated_at`` and the
  ``purpose``;
- a notice that profile edits neither transfer ownership nor establish
  medical clearance.

Purposes and who may read them:

- ``owner_view``: the owner side (an owner, an owner record's people, a minor
  owner's verified guardian; ``care_item_instructions.speaks_for_horse``) or
  the management of the barn the horse is at;
- ``grant_review``: a person holding an in-effect ledger grant on the horse,
  with that grant's redactions (the least redacted of their grants);
- ``transfer_review``: the named new owner of an open staged transfer.

Behind ``HLC_FEATURES=passport_projection``. A read only: nothing here writes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core import hlc_features

FEATURE = hlc_features.PASSPORT_PROJECTION
PURPOSES = ("owner_view", "grant_review", "transfer_review")
IDENTITY_FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number",
                   "registry_numbers", "date_of_birth", "sex")
OPEN_TRANSFER_STATUSES = ("pending_acceptance", "owner_approved", "barn_approved")
PASSPORT_META = ("passport_number", "registry_name", "issued_by", "updated_at", "lifecycle_state")
# The passport record's own document and notes are the barn's working material.
PASSPORT_PRIVATE = ("document_url", "notes")
NOT_AUTHORITY_NOTICE = ("Profile details describe the horse. Editing them does not transfer ownership and does not "
                        "establish medical clearance.")


class PassportRefused(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and not value)


async def _access(db, user: Dict[str, Any], horse: Dict[str, Any], purpose: str) -> Dict[str, Any]:
    """What this person may read for this purpose: {"redactions": [...],
    "passport_private": bool}. Raises PassportRefused 404 otherwise, so a
    refusal never says the horse exists."""
    from core import barn_scope
    from core import horse_ledger_grants as hlg
    from core.care_item_instructions import speaks_for_horse
    if hlg.is_removed_custodian(user, horse):
        raise PassportRefused(404, "Horse not found")
    if purpose == "owner_view":
        manages = barn_scope.is_barn_management(user) and user.get("barn_id") == horse.get("barn_id")
        if manages or await speaks_for_horse(db, user, horse, horse.get("barn_id")):
            return {"redactions": [], "passport_private": True}
    elif purpose == "grant_review":
        rows = [r for r in await hlg.active_grants_for_user(db, user, horse_id=horse.get("id"))
                if hlg.in_effect(r, horse)]
        if rows:
            row = min(rows, key=lambda r: len(r.get("redactions") or []))
            return {"redactions": list(row.get("redactions") or []), "passport_private": False}
    elif purpose == "transfer_review":
        from core.horse_transfer_continuity import REQUESTS
        open_transfer = await db[REQUESTS].find_one(
            {"horse_id": horse.get("id"), "to_owner_user_id": user.get("id"),
             "status": {"$in": list(OPEN_TRANSFER_STATUSES)}}, {"_id": 0, "id": 1})
        if open_transfer:
            return {"redactions": [], "passport_private": False}
    raise PassportRefused(404, "Horse not found")


async def _disputes(db, horse: Dict[str, Any], passport: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Field -> why it is disputed. Another horse's identity is never named."""
    out: Dict[str, str] = {}
    if horse.get("lifecycle_state") != "merged":
        name = (horse.get("name") or "").strip().lower()
        chip = (horse.get("microchip_number") or "").strip()
        others = await db.horses.find(
            {"barn_id": horse.get("barn_id"), "id": {"$ne": horse.get("id")}, "lifecycle_state": {"$ne": "merged"}},
            {"_id": 0, "name": 1, "microchip_number": 1}).to_list(2000)
        if name and any((o.get("name") or "").strip().lower() == name for o in others):
            out["name"] = "Another horse in this barn has the same name; the barn has not reconciled them."
        if chip and any((o.get("microchip_number") or "").strip() == chip for o in others):
            out["microchip_number"] = "Another horse in this barn has the same microchip number."
    passport_chip = ((passport or {}).get("microchip_number") or "").strip()
    profile_chip = (horse.get("microchip_number") or "").strip()
    if passport_chip and profile_chip and passport_chip != profile_chip:
        out.setdefault("microchip_number", "The passport record and the horse profile give different microchip numbers.")
    return out


async def _life_status(db, horse: Dict[str, Any]) -> Dict[str, Any]:
    if not hlc_features.enabled("lifecycle_facts"):
        return {"available": False, "life_status": None,
                "meaning": "Life status is not recorded here yet."}
    from core import horse_life_facts as lf
    facts = await db[lf.COLLECTION].find({"horse_id": horse.get("id")}, {"_id": 0}).sort("recorded_at", 1).to_list(500)
    effective = lf.effective(facts)
    return {"available": True, "life_status": effective["life_status"], "meaning": effective["meaning"],
            "as_of": max((f.get("recorded_at") for f in facts), default=None)}


async def compose(db, *, user: Dict[str, Any], horse_id: str, purpose: str) -> Dict[str, Any]:
    """The passport projection of one horse for one purpose. Raises
    PassportRefused (404 when the horse is not readable for this purpose,
    422 for an unknown purpose)."""
    if purpose not in PURPOSES:
        raise PassportRefused(422, f"purpose must be one of {', '.join(PURPOSES)}")
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise PassportRefused(404, "Horse not found")
    access = await _access(db, user, horse, purpose)
    from core import horse_ledger_grants as hlg
    withheld = set(hlg.redacted_fields(access["redactions"]))
    passport = await db.horse_passports.find_one({"horse_id": horse_id, "barn_id": horse.get("barn_id")}, {"_id": 0})
    corrections = await db.horse_corrections.find(
        {"horse_id": horse_id, "status": "applied"}, {"_id": 0, "updates": 1, "created_at": 1}).sort("created_at", 1).to_list(500)
    corrected_at: Dict[str, str] = {}
    for c in corrections:
        for field in (c.get("updates") or {}):
            corrected_at[field] = c.get("created_at")
    disputes = await _disputes(db, horse, passport)
    profile_as_of = horse.get("updated_at") or horse.get("created_at")
    fields: Dict[str, Dict[str, Any]] = {}
    for field in IDENTITY_FIELDS:
        if field in withheld:
            fields[field] = {"value": None, "state": "withheld", "source": None, "as_of": None, "disputed": False}
            continue
        value = horse.get(field)
        fields[field] = {
            "value": None if _blank(value) else value,
            "state": "unknown" if _blank(value) else "known",
            "source": "correction" if field in corrected_at else "profile",
            "as_of": corrected_at.get(field) or profile_as_of,
            "disputed": field in disputes,
            "disputed_reason": disputes.get(field),
        }
    record = None
    if passport:
        keep = PASSPORT_META + (PASSPORT_PRIVATE if access["passport_private"] else ())
        record = {k: passport.get(k) for k in keep if k in passport}
    return {
        "horse_id": horse_id,
        "purpose": purpose,
        "generated_at": _now(),
        "fields": fields,
        "passport_record": record,
        "passport_recorded": bool(passport),
        "life": await _life_status(db, horse),
        "merged_into_horse_id": horse.get("merged_into_horse_id"),
        "redactions_applied": access["redactions"],
        "corrections_count": len(corrections),
        "notice": NOT_AUTHORITY_NOTICE,
    }
