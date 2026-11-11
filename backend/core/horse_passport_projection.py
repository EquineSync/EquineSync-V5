"""A horse's passport as one read projection (FF-06-R004).

The identity a horse carries, composed for a stated purpose and filtered by who
asks, so the owner side, management and a grantee read the same shape:

- every identity field is ``{value, state, source, as_of, disputed}``:
  ``state`` is ``known`` or ``unknown`` (a blank is never shown as a value);
  ``source`` says where the value came from: ``correction`` while the value is
  still the one a reasoned correction set (``as_of`` is that correction's
  time), ``passport`` for a microchip only the passport record carries, and
  ``profile`` otherwise, where the platform keeps no per-field time, so
  ``as_of`` is None ("date not recorded") rather than an unrelated date;
  ``disputed`` (with a reason) when another horse in the barn shares the name
  or microchip, never naming it, or the passport record and the profile give
  different microchip numbers;
- for the owner side and management: the passport record, the horse's life
  status (from life facts when ``HLC_FEATURES=lifecycle_facts`` is on) and any
  merge into another profile;
- ``generated_at``, the ``purpose`` and a notice that profile edits neither
  transfer ownership nor establish medical clearance.

Purposes and who may read them:

- ``owner_view``: the owner side (an owner, an owner record's people, a minor
  owner's verified guardian; ``care_item_instructions.speaks_for_horse``) or
  the management of the barn the horse is at;
- ``grant_review``: a person holding an in-effect ledger grant on the horse.
  They get exactly the identity values the granted view already shares with
  them (the horse's own fields, under its keys), as known or unknown and
  nothing more: no passport record or passport-only value, no source or
  correction time, no disputes (those are the barn's reconciliation state),
  no life status or merges. Any further recipient share (a transfer's new
  owner before acceptance, for one) is Family 07's to govern, not this read's.

Behind ``HLC_FEATURES=passport_projection``. A read only: nothing here writes.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core import hlc_features

FEATURE = hlc_features.PASSPORT_PROJECTION
PURPOSES = ("owner_view", "grant_review")
IDENTITY_FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number",
                   "registry_numbers", "date_of_birth", "sex")
# Older horse records carry the birth date as ``dob`` (the owner summary and
# the granted view read that name).
FIELD_ALIASES = {"date_of_birth": ("date_of_birth", "dob")}
# What the granted view (horse_ledger_grants._identity) shares, by its keys.
GRANTEE_KEYS = {"date_of_birth": ("dob",)}
PASSPORT_META = ("passport_number", "registry_name", "issued_by", "updated_at", "lifecycle_state", "document_url",
                 "notes")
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


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


async def _access(db, user: Dict[str, Any], horse: Dict[str, Any], purpose: str) -> Dict[str, Any]:
    """Whether this person may read this purpose: {"full": bool}. Raises
    PassportRefused 404 otherwise, so a refusal never says the horse exists."""
    from core import barn_scope
    from core import horse_ledger_grants as hlg
    from core.care_item_instructions import speaks_for_horse
    if hlg.is_removed_custodian(user, horse):
        raise PassportRefused(404, "Horse not found")
    if purpose == "owner_view":
        manages = barn_scope.is_barn_management(user) and user.get("barn_id") == horse.get("barn_id")
        if manages or await speaks_for_horse(db, user, horse, horse.get("barn_id")):
            return {"full": True}
    elif purpose == "grant_review":
        if any(hlg.in_effect(r, horse) for r in await hlg.active_grants_for_user(db, user, horse_id=horse.get("id"))):
            return {"full": False}
    raise PassportRefused(404, "Horse not found")


def _exactly(value: str) -> Dict[str, Any]:
    """Matches a stored text equal to ``value`` ignoring case and surrounding
    whitespace (the identity read compares names this way; it compares chips
    case-sensitively, which makes no difference to numeric chips)."""
    return {"$regex": f"^\\s*{re.escape(value)}\\s*$", "$options": "i"}


async def _disputes(db, horse: Dict[str, Any], passport: Optional[Dict[str, Any]], chip: str) -> Dict[str, str]:
    """Field -> why it is disputed, for the microchip shown (the profile's, or
    the passport's when the profile has none). Another horse's identity is
    never named."""
    out: Dict[str, str] = {}
    if horse.get("lifecycle_state") != "merged":
        others = {"barn_id": horse.get("barn_id"), "id": {"$ne": horse.get("id")}, "lifecycle_state": {"$ne": "merged"}}
        name = _text(horse.get("name")).replace("\x00", "")
        if name and await db.horses.find_one({**others, "name": _exactly(name)}, {"_id": 0, "id": 1}):
            out["name"] = "Another horse in this barn has the same name; the barn has not reconciled them."
        chip = chip.replace("\x00", "")
        if chip and await db.horses.find_one({**others, "microchip_number": _exactly(chip)}, {"_id": 0, "id": 1}):
            out["microchip_number"] = "Another horse in this barn has the same microchip number."
    passport_chip, profile_chip = _text((passport or {}).get("microchip_number")), _text(horse.get("microchip_number"))
    if passport_chip and profile_chip and passport_chip != profile_chip:
        out.setdefault("microchip_number", "The passport record and the horse profile give different microchip numbers.")
    return out


async def _life_status(db, horse: Dict[str, Any]) -> Dict[str, Any]:
    if not hlc_features.enabled("lifecycle_facts"):
        return {"available": False, "life_status": None, "meaning": "Life status is not recorded here yet."}
    from core import horse_life_facts as lf
    facts = await db[lf.COLLECTION].find({"horse_id": horse.get("id")}, {"_id": 0}).sort("recorded_at", 1).to_list(500)
    effective = lf.effective(facts)
    return {"available": True, "life_status": effective["life_status"], "meaning": effective["meaning"],
            "as_of": max((f.get("recorded_at") for f in facts), default=None)}


def _field(horse: Dict[str, Any], field: str) -> Any:
    if field == "date_of_birth":   # founder C83: a date, or an age stated on a day
        from core.horse_identity_authority import AGE_RANGE_FIELD, stated_birth
        span = horse.get(AGE_RANGE_FIELD)
        if isinstance(span, dict) and not horse.get("date_of_birth"):
            return f"{stated_birth(horse)}, as of {span.get('as_of')}"
    for name in FIELD_ALIASES.get(field, (field,)):
        if not _blank(horse.get(name)):
            return horse.get(name)
    return None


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
    if not access["full"]:
        # A grantee: the granted view's own values, known or unknown, nothing more.
        fields = {}
        for field in IDENTITY_FIELDS:
            value = next((horse.get(k) for k in GRANTEE_KEYS.get(field, (field,)) if not _blank(horse.get(k))), None)
            fields[field] = {"value": value, "state": "unknown" if _blank(value) else "known", "source": None,
                             "as_of": None, "disputed": False, "disputed_reason": None}
        return {"horse_id": horse_id, "purpose": purpose, "generated_at": _now(), "fields": fields,
                "notice": NOT_AUTHORITY_NOTICE}
    passport = await db.horse_passports.find_one({"horse_id": horse_id, "barn_id": horse.get("barn_id")}, {"_id": 0})
    corrections = await db.horse_corrections.find(
        {"horse_id": horse_id, "status": "applied"}, {"_id": 0, "updates": 1, "created_at": 1}).sort("created_at", 1).to_list(500)
    from core import horse_identity_authority as identity
    fields: Dict[str, Dict[str, Any]] = {}
    cleared_chip_conflict = False
    for field in IDENTITY_FIELDS:
        value = _field(horse, field)
        source, as_of, blanked_at = "profile", None, None
        # Credit a correction only while the value is still the one it set: a
        # later plain profile edit is not a reasoned correction.
        for c in reversed(corrections):
            updates = c.get("updates") or {}
            if field in updates:
                if _blank(updates[field]):
                    blanked_at = c.get("created_at") or ""
                stated = identity.stated_birth(horse) if field == "date_of_birth" else value   # a range says its day
                if updates[field] == stated or (blanked_at is not None and _blank(value)):
                    source, as_of = "correction", c.get("created_at")
                break
        # A microchip only the passport record carries; when a correction
        # cleared the profile's chip, the passport counts only if it was
        # recorded after that correction (an older one is held as disputed).
        passport_chip = _text((passport or {}).get("microchip_number"))
        if field == "microchip_number" and _blank(value) and passport_chip:
            if blanked_at is None or str(passport.get("updated_at") or "") > blanked_at:
                value, source, as_of = passport_chip, "passport", passport.get("updated_at")
            else:
                cleared_chip_conflict = True
        fields[field] = {"value": None if _blank(value) else value, "state": "unknown" if _blank(value) else "known",
                         "source": source, "as_of": as_of}
    disputes = await _disputes(db, horse, passport, _text(fields["microchip_number"]["value"]))
    if cleared_chip_conflict:
        disputes.setdefault("microchip_number", "The passport record still carries a microchip number that a profile "
                                                "correction cleared; the barn has not reconciled them.")
    if identity.enabled():   # founder C84: a value someone has asked the owner to change is disputed until they answer
        from core import horse_identity_requests as requests
        for row in await requests.open_fields(db, horse):
            disputes.setdefault(row, "A change to this is waiting for the owner.")
    for field, entry in fields.items():
        entry.update({"disputed": field in disputes, "disputed_reason": disputes.get(field)})
    recorded = identity.passport_recorded(passport)
    return {"horse_id": horse_id, "purpose": purpose, "generated_at": _now(), "fields": fields,
            "notice": NOT_AUTHORITY_NOTICE, "passport_recorded": recorded,
            "passport_record": {k: passport.get(k) for k in PASSPORT_META if k in passport} if recorded else None,
            "identity_notes": identity.notes_of(passport),
            "life": await _life_status(db, horse), "merged_into_horse_id": horse.get("merged_into_horse_id"),
            "corrections_count": len(corrections)}
