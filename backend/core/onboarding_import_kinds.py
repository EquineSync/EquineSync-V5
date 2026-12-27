"""core/onboarding_import_kinds.py — the CSV import kinds behind
``/onboarding/csv-preview`` and ``/onboarding/csv-commit``.

RF3 shipped two kinds (horses, owners) and named the rest as deferred. G1
WS-D5 activates the remaining kinds from the G0 list: riders (with the
minor-safety hold), staff, feed templates, medications, inventory and
supplies, recurring schedules (calendars), training logs and service
providers.

Every kind is declared once as an :class:`ImportKind`: the template columns,
the read-only context the rows are checked against, and a row builder that
turns one normalised CSV row into the document the matching create route
would have written. Preview and commit run the same builder, so the review
a person approved is exactly what commit writes.

Row statuses:

``ready``    created on commit.
``warning``  created unless the duplicate is still present at commit; then skipped.
``hold``     never created by import. A person must add the record through the
             application (riders whose age is unknown or under 18, FD minor safety).
``error``    never imported; remains itemized while other ready rows may be selected.
"""
from __future__ import annotations

import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from core.horse_scope import horse_read_filter
from core.minor_safety import (
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    minor_status_for_student,
    normalize_minor_status,
    requires_guardian,
)
from core.tenancy import barn_filter, resolve_barn_id
from core.authorship import author_snapshot
from core.inventory_stock import confirmed_quantity

# Shared with routes/care.py so an imported dosage passes the same rule as a
# typed one.
MEDICATION_DOSAGE_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:mg|g|mcg|ml|cc|l|tablet|tablets|tab|tabs|"
    r"capsule|capsules|cap|caps|scoop|scoops|drop|drops|unit|units|oz)\s*$",
    re.IGNORECASE,
)
# Shared with routes/horse_ledger.py.
PROVIDER_CATEGORIES = frozenset({
    "vet", "farrier", "body_worker", "chiropractor", "massage", "acupuncturist",
    "saddle_fitter", "nutritionist", "dentist", "trainer", "other",
})
FEED_MEALS = ("morning", "midday", "evening")
SCHEDULE_TYPES = ("turnout", "feed", "medication", "blanketing", "lesson_block", "training_ride")
SKILL_LEVELS = ("beginner", "intermediate", "advanced")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

STATUS_READY = "ready"
STATUS_WARNING = "warning"
STATUS_HOLD = "hold"
STATUS_ERROR = "error"

MISSING_IDENTITY = "Missing required identity field."
DUPLICATE_MESSAGE = "Possible duplicate; commit will skip if still duplicate."

# Kinds that remain outside CSV import, with the reason a reviewer sees.
DEFERRED_IMPORT_KINDS: Dict[str, str] = {
    "guardian_links": (
        "Guardian links are consent records; each one is captured through the guardian "
        "workflow with the guardian's own confirmation, never by bulk import."
    ),
}

IMPORT_KIND_ALIASES: Dict[str, str] = {
    "horse": "horses",
    "owner": "owners",
    "clients": "owners",
    "rider": "riders",
    "staff_invites": "staff",
    "team": "staff",
    "feed": "feed_templates",
    "feed_template": "feed_templates",
    "medication": "medications",
    "meds": "medications",
    "supply": "inventory",
    "supplies": "inventory",
    "supply_items": "inventory",
    "calendar": "recurring_schedules",
    "calendars": "recurring_schedules",
    "schedule": "recurring_schedules",
    "schedules": "recurring_schedules",
    "training_log": "training",
    "training_logs": "training",
    "training_sessions": "training",
    "provider": "service_providers",
    "providers": "service_providers",
}


def normalize_import_kind(kind: str) -> str:
    key = (kind or "").strip().lower().replace("-", "_").replace(" ", "_")
    return IMPORT_KIND_ALIASES.get(key, key)


def normalize_header(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")


def normalize_row(row: Dict[str, Any]) -> Dict[str, str]:
    return {normalize_header(k): str(v if v is not None else "").strip() for k, v in (row or {}).items()}


@dataclass
class RowResult:
    status: str
    messages: List[str] = field(default_factory=list)
    doc: Optional[Dict[str, Any]] = None
    key: Optional[str] = None          # the duplicate key this row occupies once written
    display: Optional[str] = None      # what a reviewer sees for the row
    is_duplicate: bool = False


@dataclass
class ImportContext:
    user: Dict[str, Any]
    barn_id: str
    existing: Set[str] = field(default_factory=set)
    lookups: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    settings: Dict[str, Any] = field(default_factory=dict)

    def remember(self, key: Optional[str]) -> None:
        if key:
            self.existing.add(key)


ContextLoader = Callable[[Any, Dict[str, Any], List[Dict[str, str]], Dict[str, Any]], Awaitable[ImportContext]]
RowBuilder = Callable[[Dict[str, str], ImportContext], RowResult]


@dataclass(frozen=True)
class ImportKind:
    kind: str
    label: str
    collection: str
    template: Tuple[str, ...]
    load_context: ContextLoader
    build_row: RowBuilder
    setup_role_required: bool = False
    note: str = ""


# ---------------------------------------------------------------- helpers

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _first(row: Dict[str, str], *keys: str) -> str:
    for key in keys:
        value = (row.get(key) or "").strip()
        if value:
            return value
    return ""


def _maybe_int(value: Any) -> Optional[int]:
    try:
        return int(float(value)) if value not in (None, "") else None
    except (TypeError, ValueError, OverflowError):
        return None


def _maybe_float(value: Any) -> Optional[float]:
    """A number the app can store and send back. inf and nan parse, but no response can carry them: one stored in
    height_hands fails the whole barn's horse list, so they read as any other unreadable cell."""
    try:
        number = float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return number if number is None or math.isfinite(number) else None


MAX_AGE = 120  # as rider_access.minor_status_for_rider_fields reads an age
AGE_OUT_OF_RANGE = f"Age must be a whole number from 0 to {MAX_AGE}, or left blank."


def _age_out_of_range(value: Any) -> bool:
    """A readable age that can't be a real one. It stays an error in the preview, because a number too large to store
    would otherwise read as ready and stop the batch at commit."""
    years = _maybe_int(value)
    return years is not None and not 0 <= years <= MAX_AGE


def _split_list(value: str, *seps: str) -> List[str]:
    text = value or ""
    for sep in seps[1:]:
        text = text.replace(sep, seps[0])
    return [part.strip() for part in text.split(seps[0]) if part.strip()]


def _truthy(value: str) -> bool:
    return (value or "").strip().lower() in ("yes", "true", "1", "y")


def _key(*parts: str) -> str:
    return "|".join((part or "").strip().lower() for part in parts)


def _result(status: str, doc: Optional[Dict[str, Any]], messages: List[str],
            key: Optional[str], display: Optional[str], ctx: ImportContext) -> RowResult:
    """A ready row whose key already exists becomes a warning: written at
    commit only if the duplicate has gone away by then."""
    if status == STATUS_READY and key and key in ctx.existing:
        return RowResult(STATUS_WARNING, [*messages, DUPLICATE_MESSAGE], doc, key, display, True)
    return RowResult(status, messages, doc, key, display, False)


async def _rows(cursor) -> List[Dict[str, Any]]:
    return await cursor.to_list(5000)


async def _horses_by_name(db, user) -> Dict[str, Dict[str, Any]]:
    rows = await _rows(db.horses.find(horse_read_filter(user), {"_id": 0, "id": 1, "name": 1, "barn_id": 1}))
    return {(h.get("name") or "").lower(): h for h in rows if h.get("name")}


async def _trainers_by_name(db, user) -> Dict[str, Dict[str, Any]]:
    rows = await _rows(db.users.find(barn_filter(user, {"role": "trainer"}),
                                     {"_id": 0, "id": 1, "full_name": 1, "email": 1}))
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        for key in (row.get("full_name"), row.get("email")):
            if key:
                out[key.lower()] = row
    return out


# ---------------------------------------------------------------- horses

async def _horses_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    ctx.existing = set((await _horses_by_name(db, user)).keys())
    owners = await _rows(db.owners.find(barn_filter(user), {"_id": 0, "id": 1, "full_name": 1}))
    # FF-05-R003: as on the add-horse form, the owner is an owner record or a member of this barn. Every id a name
    # or email points to is kept, so a name that fits more than one person is refused rather than guessed.
    members = await _rows(db.users.find(barn_filter(user), {"_id": 0, "id": 1, "full_name": 1, "email": 1}))
    candidates: Dict[str, Set[str]] = {}
    for o in owners:
        if o.get("id") and o.get("full_name"):
            candidates.setdefault(o["full_name"].lower(), set()).add(o["id"])
    for m in members:
        for key in (m.get("full_name"), m.get("email")):
            if m.get("id") and key:
                candidates.setdefault(key.lower(), set()).add(m["id"])
    ctx.lookups["owner_candidates"] = candidates
    # Founder C103: a minor isn't a horse's owner on their own, so a row naming one is refused rather than left without an owner.
    from core.leasee_grants import names_a_minor
    named = {(_first(normalize_row(row), "owner", "owner_name") or "").lower() for row in rows}
    ctx.lookups["minor_owners"] = {i for name in named for i in candidates.get(name, ()) if await names_a_minor(db, i, ctx.barn_id)}
    # C72 (lead, 3 Nov): a new horse's stall and turnout group are the barn's (or a trainer's off a shared facility).
    from core import turnout_approvals
    ctx.lookups["turnout"] = {"sets_location": (not turnout_approvals.enabled())
                              or await turnout_approvals.sets_location_directly(db, user, ctx.barn_id)}
    return ctx


def _build_horse(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "name")
    if not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    if _age_out_of_range(row.get("age")):
        return RowResult(STATUS_ERROR, [AGE_OUT_OF_RANGE])
    raw_score = row.get("wellness_score")
    wellness_score = _maybe_int(raw_score)
    if raw_score not in (None, "") and wellness_score is None:
        return RowResult(STATUS_ERROR, ["Wellness score must be a finite numeric value or left blank."])
    if not ctx.lookups.get("turnout", {}).get("sets_location", True) and any(
            (row.get(f) or "").strip() for f in ("stall", "turnout_group")):
        return RowResult(STATUS_ERROR, ["The barn sets a new horse's stall and turnout group. Leave those columns blank."])
    # BSON integer storage limits; this does not define a clinical score range.
    if wellness_score is not None and not -(1 << 63) <= wellness_score < (1 << 63):
        return RowResult(STATUS_ERROR, ["Wellness score cannot be stored as entered. Check the value or leave it blank."])
    owner_name = _first(row, "owner", "owner_name")
    owner_id, messages = None, []
    if owner_name:
        matches = ctx.lookups.get("owner_candidates", {}).get(owner_name.lower(), set())
        if not matches:
            return RowResult(STATUS_ERROR, [f"Owner {owner_name!r} not found in this barn. Name an owner record or a "
                                            "member of this barn, or leave the owner blank."])
        if len(matches) > 1:
            return RowResult(STATUS_ERROR, [f"More than one owner in this barn is named {owner_name!r}. Use the "
                                            "owner's email, or add this horse from the horse page."])
        owner_id = next(iter(matches))
        if owner_id in ctx.lookups.get("minor_owners", ()):
            return RowResult(STATUS_ERROR, [f"{owner_name} is a minor and can't be a horse's owner on their own. Name their guardian as the owner."])
    else:
        messages.append("No owner named; the horse is saved marked \"Owner needed\" and stays on management's to-do "
                        "until its owner is chosen on the horse's page.")
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "name": name,
        "barn_name": row.get("barn_name") or name,
        "breed": row.get("breed") or None,
        "age": _maybe_int(row.get("age")),
        "color": row.get("color") or None,
        "height_hands": _maybe_float(row.get("height_hands")),
        "discipline": row.get("discipline") or None,
        "stall": row.get("stall") or None,
        "owner_id": owner_id,
        "status": row.get("status") or "active",
        "wellness_score": wellness_score,
        "allergies": _split_list(row.get("allergies", ""), ";"),
        "feed_plan": row.get("feed_plan") or None,
        "turnout_group": row.get("turnout_group") or None,
        "behavior_flags": _split_list(row.get("behavior_flags", ""), ";"),
        "photo_url": row.get("photo_url") or None,
        "created_at": _now_iso(),
    }
    return _result(STATUS_READY, doc, messages, name.lower(), name, ctx)


# ---------------------------------------------------------------- owners

async def _owners_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    owners = await _rows(db.owners.find(barn_filter(user), {"_id": 0, "email": 1}))
    ctx.existing = {(o.get("email") or "").lower() for o in owners if o.get("email")}
    return ctx


def _build_owner(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "full_name", "name")
    if not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    email = (row.get("email") or "").lower()
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "full_name": name,
        "email": email or None,
        "phone": row.get("phone") or None,
        "horses": [],
        "billing_preferences": row.get("billing_preferences") or None,
        "emergency_contact": row.get("emergency_contact") or None,
        "waiver_signed": _truthy(row.get("waiver_signed", "")),
        "created_at": _now_iso(),
    }
    return _result(STATUS_READY, doc, [], email or None, email or None, ctx)


# ---------------------------------------------------------------- riders

def _minor_status_from_age(age: Any) -> str:
    years = _maybe_int(age)
    if years is None:
        return MINOR_STATUS_UNKNOWN
    if years < 13:
        return MINOR_STATUS_UNDER_13
    if years < 18:
        return MINOR_STATUS_MINOR_13_TO_17
    return MINOR_STATUS_ADULT


def rider_minor_status(row: Dict[str, str]) -> str:
    """Classify an imported rider. Birthdate wins over age; a stated status
    never loosens what the birthdate says; nothing stated is ``unknown``."""
    status = minor_status_for_student({
        "minor_status": row.get("minor_status"),
        "birthdate": row.get("birthdate") or row.get("date_of_birth") or row.get("dob"),
    })
    if status == MINOR_STATUS_UNKNOWN and (row.get("age") or "").strip():
        status = _minor_status_from_age(row.get("age"))
    return status


async def _riders_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    riders = await _rows(db.riders.find(barn_filter(user), {"_id": 0, "full_name": 1}))
    ctx.existing = {(r.get("full_name") or "").lower() for r in riders if r.get("full_name")}
    ctx.lookups["trainers"] = await _trainers_by_name(db, user)
    return ctx


def _build_rider(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "full_name", "name")
    if not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    if _age_out_of_range(row.get("age")):
        return RowResult(STATUS_ERROR, [AGE_OUT_OF_RANGE])
    status = rider_minor_status(row)
    if requires_guardian(status):
        reason = ("age not given" if status == MINOR_STATUS_UNKNOWN else f"classified {status}")
        return RowResult(STATUS_HOLD, [
            f"Guardian review required ({reason}). Import never creates a minor or an unknown-age rider; "
            "add this rider on the Riders page with a guardian link.",
        ])
    messages: List[str] = []
    skill = (row.get("skill_level") or "beginner").lower()
    if skill not in SKILL_LEVELS:
        messages.append(f"Skill level {skill!r} not recognised; set to beginner.")
        skill = "beginner"
    trainer_id = None
    trainer_name = _first(row, "trainer", "trainer_name", "trainer_email")
    if trainer_name:
        trainer = ctx.lookups.get("trainers", {}).get(trainer_name.lower())
        if trainer:
            trainer_id = trainer["id"]
        else:
            messages.append(f"Trainer {trainer_name!r} not found in this barn; left unassigned.")
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "full_name": name,
        "age": _maybe_int(row.get("age")),
        "birthdate": row.get("birthdate") or row.get("date_of_birth") or row.get("dob") or None,
        "minor_status": status,
        "student_profile_id": None,
        "skill_level": skill,
        "goals": row.get("goals") or None,
        "trainer_id": trainer_id,
        "emergency_contact": row.get("emergency_contact") or None,
        "photo_url": row.get("photo_url") or None,
        "created_at": _now_iso(),
        "source": "csv_import",
    }
    return _result(STATUS_READY, doc, messages, name.lower(), name, ctx)


# ---------------------------------------------------------------- staff

async def _staff_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    pending = await _rows(db.invites.find(barn_filter(user, {"status": "pending"}), {"_id": 0, "email": 1}))
    ctx.existing = {(i.get("email") or "").lower() for i in pending if i.get("email")}
    # Whether an address already has an account is never looked up here: the preview would answer it (R1(b)).
    return ctx


def _build_staff(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    email = (row.get("email") or "").lower()
    if not email:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        return RowResult(STATUS_ERROR, [f"Not an email address: {email!r}."])
    role = (row.get("role") or "").lower().replace(" ", "_")
    roles = ctx.settings.get("roles") or []
    if not role:
        return RowResult(STATUS_ERROR, ["Role is required."])
    if role not in roles:
        return RowResult(STATUS_ERROR, [f"Role {role!r} is not one of: {', '.join(roles)}."])
    messages: List[str] = []
    ttl_days = int(ctx.settings.get("invite_ttl_days") or 7)
    now = datetime.now(timezone.utc)
    doc = {
        "id": ctx.settings["new_id"](),
        "email": email,
        "full_name": _first(row, "full_name", "name") or None,
        "role": role,
        "barn_id": ctx.barn_id,
        "token_hash": ctx.settings["new_token_hash"](),
        "status": "pending",
        "message": row.get("message") or None,
        "invited_by_id": ctx.user.get("id"),
        "invited_by_name": ctx.user.get("full_name"),
        "expires_at": (now + timedelta(days=ttl_days)).isoformat(),
        "created_at": now.isoformat(),
        "sends": [],
        "source": "csv_import",
    }
    return _result(STATUS_READY, doc, messages, email, email, ctx)


# ---------------------------------------------------------------- feed templates

async def _feed_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    existing = await _rows(db.feed_templates.find(barn_filter(user), {"_id": 0, "meal": 1, "hay_type": 1, "grain_type": 1}))
    ctx.existing = {_key(t.get("meal", ""), t.get("hay_type") or "", t.get("grain_type") or "") for t in existing}
    return ctx


# FF-05-R002-A (words approved 27 Dec, card Q28 A4 and A5): a named feed with a blank amount imports with its amount
# not set, never as 0, and the preview says so; an amount given must be more than 0.
FEED_AMOUNTS = (("hay", "Hay"), ("grain", "Grain"))


def _feed_amounts(row: Dict[str, str]) -> Tuple[Dict[str, Optional[float]], List[str], List[str]]:
    """Each amount as stored, the refusals and the notes for the preview. A number of 0 or less is refused. A blank
    cell is stored as not set, never as 0, and so is an unreadable one, which reads as none given as before."""
    amounts: Dict[str, Optional[float]] = {}
    refusals: List[str] = []
    notes: List[str] = []
    for kind, label in FEED_AMOUNTS:
        cell = str(row.get(f"{kind}_lbs") or "").strip()
        amount = _maybe_float(cell)   # a finite number, or None when blank or unreadable
        if amount is not None and amount <= 0:
            refusals.append(f"{label} amount must be more than 0, or blank if not known.")
        elif not cell and (row.get(f"{kind}_type") or "").strip():
            notes.append(f"{label} type is given but its amount is blank. "
                         "The meal will say “amount not set” until a barn manager adds it.")
        amounts[f"{kind}_lbs"] = amount
    return amounts, refusals, notes


def _build_feed_template(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    meal = (row.get("meal") or "").lower()
    if not meal:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    if meal not in FEED_MEALS:
        return RowResult(STATUS_ERROR, [f"Meal {meal!r} must be one of: {', '.join(FEED_MEALS)}."])
    amounts, refusals, notes = _feed_amounts(row)
    if refusals:
        return RowResult(STATUS_ERROR, refusals)
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "meal": meal,
        "hay_type": row.get("hay_type") or None,
        "hay_lbs": amounts["hay_lbs"],
        "grain_type": row.get("grain_type") or None,
        "grain_lbs": amounts["grain_lbs"],
        "supplements": row.get("supplements") or None,
        "med_timing": row.get("med_timing") or None,
        "instructions": row.get("instructions") or None,
        "created_at": _now_iso(),
    }
    key = _key(meal, doc["hay_type"] or "", doc["grain_type"] or "")
    return _result(STATUS_READY, doc, notes, key, f"{meal} template", ctx)


# ---------------------------------------------------------------- inventory and supplies

async def _inventory_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    existing = await _rows(db.inventory.find(barn_filter(user, {"archived_at": {"$exists": False}}), {"_id": 0, "category": 1, "name": 1}))
    ctx.existing = {_key(i.get("category") or "", i.get("name") or "") for i in existing}
    return ctx


def _build_inventory(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "name", "item")
    if not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    category = (row.get("category") or "supplies").lower().replace(" ", "_")
    raw_quantity = row.get("quantity")
    quantity = confirmed_quantity(raw_quantity)
    if str(raw_quantity or "").strip() and quantity is None:
        return RowResult(STATUS_ERROR, ["Quantity must be a finite number or left blank for unknown stock."])
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "category": category,
        "name": name,
        "unit": row.get("unit") or "lbs",
        "quantity": quantity,
        "reorder_at": _maybe_float(row.get("reorder_at")) or 0,
        "vendor": row.get("vendor") or None,
        "cost_per_unit": _maybe_float(row.get("cost_per_unit")),  # blank is unknown, not free
        "notes": row.get("notes") or None,
        "created_at": _now_iso(),
    }
    return _result(STATUS_READY, doc, [], _key(category, name), name, ctx)


# ---------------------------------------------------------------- medications

async def _medications_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    ctx.lookups["horses"] = await _horses_by_name(db, user)
    existing = await _rows(db.medications.find(barn_filter(user), {"_id": 0, "horse_id": 1, "name": 1}))
    ctx.existing = {_key(m.get("horse_id") or "", m.get("name") or "") for m in existing}
    # FF-06-R008 and 14d: the person running the import entered each row, as they are now.
    ctx.lookups["author"] = await author_snapshot(db, user, barn_id=ctx.barn_id)
    return ctx


def _build_medication(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    horse_name = _first(row, "horse", "horse_name")
    name = _first(row, "name", "medication")
    if not horse_name or not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY + " Needs horse and name."])
    horse = ctx.lookups.get("horses", {}).get(horse_name.lower())
    if not horse:
        return RowResult(STATUS_ERROR, [f"Horse {horse_name!r} not found in this barn."])
    dosage = (row.get("dosage") or "").strip()
    if not MEDICATION_DOSAGE_RE.match(dosage):
        return RowResult(STATUS_ERROR, ["Dosage must be a number with a supported unit, for example '10 ml' or '2 tablets'."])
    frequency = row.get("frequency") or ""
    if not frequency:
        return RowResult(STATUS_ERROR, ["Frequency is required."])
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "horse_id": horse["id"],
        "name": name,
        "dosage": dosage,
        "route": (row.get("route") or "").strip().lower() or None,   # C54: a blank cell stays blank, never "oral"
        "frequency": frequency,
        "start_date": row.get("start_date") or None,
        "end_date": row.get("end_date") or None,
        "prescribing_vet": row.get("prescribing_vet") or None,
        "notes": row.get("notes") or None,
        "times": _split_list(row.get("times", ""), ";", ","),
        "created_at": _now_iso(),
        # FF-06-R008 and 14d: the person running the import entered it.
        **(ctx.lookups.get("author") or {"created_by_user_id": ctx.user.get("id"),
                                         "created_by_name": ctx.user.get("full_name") or None}),
    }
    return _result(STATUS_READY, doc, [], _key(horse["id"], name), f"{horse_name}: {name}", ctx)


# ---------------------------------------------------------------- recurring schedules (calendars)

async def _schedules_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    existing = await _rows(db.recurring_schedules.find(barn_filter(user), {"_id": 0, "type": 1, "name": 1}))
    ctx.existing = {_key(s.get("type") or "", s.get("name") or "") for s in existing}
    locations = await _rows(db.locations.find(barn_filter(user), {"_id": 0, "id": 1, "name": 1}))
    ctx.lookups["locations"] = {(l.get("name") or "").lower(): l["id"] for l in locations if l.get("id")}
    return ctx


def _build_schedule(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "name")
    stype = (row.get("type") or "").lower().replace(" ", "_")
    if not name or not stype:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY + " Needs type and name."])
    if stype not in SCHEDULE_TYPES:
        return RowResult(STATUS_ERROR, [f"Type {stype!r} must be one of: {', '.join(SCHEDULE_TYPES)}."])
    messages: List[str] = []
    time_value = (row.get("time") or "").strip()
    if time_value and not _TIME_RE.match(time_value):
        return RowResult(STATUS_ERROR, [f"Time {time_value!r} must be HH:MM."])
    days = [d[:3].lower() for d in _split_list(row.get("days_of_week", "") or row.get("days", ""), ";", ",", "/")]
    unknown_days = [d for d in days if d not in DAY_NAMES]
    if unknown_days:
        return RowResult(STATUS_ERROR, [f"Unknown day(s): {', '.join(unknown_days)}. Use mon..sun."])
    location_id = None
    location_name = _first(row, "location", "location_name")
    if location_name:
        location_id = ctx.lookups.get("locations", {}).get(location_name.lower())
        if not location_id:
            messages.append(f"Location {location_name!r} not found; schedule saved without a location.")
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "type": stype,
        "name": name,
        "days_of_week": days,
        "time": time_value or None,
        "location_id": location_id,
        "notes": row.get("notes") or None,
        "created_at": _now_iso(),
    }
    return _result(STATUS_READY, doc, messages, _key(stype, name), name, ctx)


# ---------------------------------------------------------------- training logs

async def _training_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    ctx.lookups["horses"] = await _horses_by_name(db, user)
    ctx.lookups["trainers"] = await _trainers_by_name(db, user)
    existing = await _rows(db.training.find(barn_filter(user), {"_id": 0, "horse_id": 1, "date": 1, "discipline": 1}))
    ctx.existing = {_key(t.get("horse_id") or "", t.get("date") or "", t.get("discipline") or "") for t in existing}
    # FF-05-R003: the training form puts a session through the guardian checks when the horse's rider is not a
    # proven adult. An import cannot answer those checks, so such a horse's rows are held for the form.
    ridden = await _rows(db.horses.find(horse_read_filter(user, {"rider_id": {"$nin": [None, ""]}}),
                                        {"_id": 0, "id": 1, "rider_id": 1}))
    ridden = [h for h in ridden if h.get("id") and h.get("rider_id")]
    riders = {r["id"]: r for r in await _rows(db.riders.find(
        barn_filter(user, {"id": {"$in": [h["rider_id"] for h in ridden]}}),
        {"_id": 0, "id": 1, "minor_status": 1, "birthdate": 1, "age": 1, "student_profile_id": 1}))}
    # As on the form: a rider id with no rider record names no one, so it brings no guardian check.
    ctx.lookups["guarded_horses"] = {h["id"] for h in ridden
                                     if h["rider_id"] in riders and not _rider_is_adult(riders[h["rider_id"]])}
    # The form refuses training for a horse under a Safety Stop (or whose safety status cannot be read).
    stopped = await _rows(db.safety_stops.find(barn_filter(user, {"status": {"$in": ["active", "hard_stop"]}}),
                                               {"_id": 0, "subject_id": 1}))
    flagged = await _rows(db.horses.find(horse_read_filter(user, {"$or": [
        {"safety_stop_active": {"$nin": [None, False]}}, {"suitability_status": {"$nin": [None, ""]}}]}),
        {"_id": 0, "id": 1, "safety_stop_active": 1, "suitability_status": 1}))
    ctx.lookups["stopped_horses"] = {s.get("subject_id") for s in stopped if s.get("subject_id")} | {
        h["id"] for h in flagged if h.get("id") and _horse_safety_blocked(h)}
    # Founder 19d: with the switch on, a row for a horse the importer may not log on that day is refused, as on the form.
    from core import training_log_authority
    pairs, seen = [], set()
    for row in rows:
        horse = ctx.lookups["horses"].get((_first(row, "horse", "horse_name") or "").lower())
        day = (row.get("date") or "").strip()
        if horse and horse.get("id") and _DATE_RE.match(day) and (horse["id"], day) not in seen:
            seen.add((horse["id"], day))
            pairs.append(({"id": horse["id"], "barn_id": ctx.barn_id}, day))
    rules = await training_log_authority.import_rules(db, user, ctx.barn_id, pairs)
    ctx.lookups["not_loggable"], ctx.lookups["may_name"] = rules["refusals"], rules["may_name"]
    # #1780: for someone who holds training:write only by delegation, a row for a horse their delegator's authority
    # doesn't reach is refused, as POST /training refuses it. A store that can't answer refuses the import (503).
    from core import lesson_reach
    ctx.lookups["out_of_reach"] = await lesson_reach.out_of_reach(db, user, [horse["id"] for horse, _ in pairs])
    return ctx


def horse_safety_blocked(horse: Dict[str, Any]) -> bool:
    """A horse whose own record stops riding: the stop flag on, a blocking suitability, or either unreadable (the
    training form's _enforce_safety_stop). Shared with planned rides (core/planned_rides.py)."""
    return _horse_safety_blocked(horse)


def _horse_safety_blocked(horse: Dict[str, Any]) -> bool:
    flag, suitability = horse.get("safety_stop_active"), horse.get("suitability_status")
    if (flag is not None and type(flag) is not bool) or (suitability is not None and not isinstance(suitability, str)):
        return True
    return flag is True or (suitability or "").strip().lower() in {"blocked", "not_suitable", "safety_stop"}


def _rider_is_adult(rider: Dict[str, Any]) -> bool:
    """Proven adult from the rider record. A rider linked to a student profile is decided by the form, which
    reads the profile; an import holds it."""
    if rider.get("student_profile_id"):
        return False
    # The training form's order (routes/operations.py _student_from_rider): the stated status, else the age; then
    # the birthdate, which keeps whichever of the two is stricter.
    status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
    if status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
        status = _minor_status_from_age(rider.get("age"))
    status = minor_status_for_student({"minor_status": status, "birthdate": rider.get("birthdate")})
    return status == MINOR_STATUS_ADULT


def _build_training(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    horse_name = _first(row, "horse", "horse_name")
    date_value = (row.get("date") or "").strip()
    if not horse_name or not date_value:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY + " Needs horse and date."])
    if not _DATE_RE.match(date_value):
        return RowResult(STATUS_ERROR, [f"Date {date_value!r} must be YYYY-MM-DD."])
    horse = ctx.lookups.get("horses", {}).get(horse_name.lower())
    if not horse:
        return RowResult(STATUS_ERROR, [f"Horse {horse_name!r} not found in this barn."])
    if horse.get("id") in ctx.lookups.get("out_of_reach", set()):
        from core.lesson_reach import OUT_OF_REACH
        return RowResult(STATUS_ERROR, [OUT_OF_REACH], display=f"{horse_name} {date_value}")
    refused = ctx.lookups.get("not_loggable", {}).get((horse.get("id"), date_value))
    if refused:
        return RowResult(STATUS_ERROR, [refused], display=f"{horse_name} {date_value}")
    if horse.get("id") in ctx.lookups.get("stopped_horses", set()):
        return RowResult(STATUS_ERROR, ["A Safety Stop blocks training for this horse, as on the training page."],
                         display=f"{horse_name} {date_value}")
    if horse.get("id") in ctx.lookups.get("guarded_horses", set()):
        return RowResult(STATUS_HOLD, ["This horse's rider is not recorded as an adult. Record this session from "
                                       "the training page so the guardian checks apply."],
                         display=f"{horse_name} {date_value}")
    messages: List[str] = []
    user = ctx.user
    trainer_col = _first(row, "trainer", "trainer_name", "trainer_email")
    if (user.get("role") or "") == "trainer":
        # A trainer imports their own log; naming someone else is refused, as on the create route.
        own = {user.get("full_name", ""), user.get("email", "")}
        if trainer_col and trainer_col.lower() not in {v.lower() for v in own if v}:
            return RowResult(STATUS_ERROR, ["A trainer can only import their own sessions."])
        trainer_id, trainer_name = user.get("id"), user.get("full_name") or user.get("email") or user.get("id")
    elif trainer_col:
        trainer = ctx.lookups.get("trainers", {}).get(trainer_col.lower())
        if not trainer:
            return RowResult(STATUS_ERROR, [f"Trainer {trainer_col!r} not found in this barn."])
        may_name = ctx.lookups.get("may_name")   # founder 19d, switch on: as on the form, only a trainer they act for,
        if may_name is not None:                 # and the horse judged on the grounds that trainer passes on
            from core.training_log_authority import NOT_THEIRS
            if trainer["id"] not in may_name:
                return RowResult(STATUS_ERROR, [NOT_THEIRS], display=f"{horse_name} {date_value}")
            if horse.get("id") not in may_name[trainer["id"]].on(date_value):
                return RowResult(STATUS_ERROR, [f"Trainer {trainer_col!r} can't log sessions on this horse on {date_value}."],
                                 display=f"{horse_name} {date_value}")
        trainer_id, trainer_name = trainer["id"], trainer.get("full_name") or trainer.get("email") or trainer["id"]
    else:
        trainer_id, trainer_name = None, user.get("full_name")
    rating = _maybe_int(row.get("rating"))
    if rating is not None and not 1 <= rating <= 5:
        messages.append("Rating outside 1 to 5 dropped.")
        rating = None
    discipline = row.get("discipline") or None
    doc = {
        "id": ctx.settings["new_id"](),
        "barn_id": ctx.barn_id,
        "horse_id": horse["id"],
        "horse_name": horse.get("name"),
        "student_profile_id": None,
        "trainer_id": trainer_id,
        "trainer_name": trainer_name,
        "date": date_value,
        "discipline": discipline,
        "exercises": row.get("exercises") or None,
        "notes": row.get("notes") or None,
        "rating": rating,
        "homework": row.get("homework") or None,
        "safety_stop": False,
        "suitability_status": None,
        "owner_visible": False,
        "created_at": _now_iso(),
        "source": "csv_import",
    }
    key = _key(horse["id"], date_value, discipline or "")
    return _result(STATUS_READY, doc, messages, key, f"{horse_name} {date_value}", ctx)


# ---------------------------------------------------------------- service providers

async def _providers_context(db, user, rows, settings) -> ImportContext:
    ctx = ImportContext(user=user, barn_id=resolve_barn_id(user), settings=settings)
    existing = await _rows(db.service_providers.find(barn_filter(user), {"_id": 0, "category": 1, "name": 1, "email": 1}))
    ctx.existing = set()
    for p in existing:
        ctx.existing.add(_key(p.get("category") or "", p.get("name") or ""))
        if p.get("email"):
            ctx.existing.add(_key("email", p["email"]))
    return ctx


def _build_provider(row: Dict[str, str], ctx: ImportContext) -> RowResult:
    name = _first(row, "name", "full_name")
    category = (row.get("category") or "").lower().replace(" ", "_")
    if not name:
        return RowResult(STATUS_ERROR, [MISSING_IDENTITY])
    if category not in PROVIDER_CATEGORIES:
        return RowResult(STATUS_ERROR, [f"Category {category!r} must be one of: {', '.join(sorted(PROVIDER_CATEGORIES))}."])
    email = (row.get("email") or "").lower() or None
    doc = {
        "id": f"sp_{uuid.uuid4().hex[:24]}",
        "barn_id": ctx.barn_id,
        "category": category,
        "name": name,
        "company": row.get("company") or None,
        "phone": row.get("phone") or None,
        "email": email,
        "address": row.get("address") or None,
        "notes": row.get("notes") or None,
        "is_primary_for_barn": _truthy(row.get("is_primary_for_barn", "")),
        "status": "active",
        "provider_user_id": None,
        "created_at": _now_iso(),
        "source": "csv_import",
    }
    key = _key(category, name)
    if email and _key("email", email) in ctx.existing:
        key = _key("email", email)
    return _result(STATUS_READY, doc, [], key, name, ctx)


# ---------------------------------------------------------------- registry

IMPORT_KINDS: Dict[str, ImportKind] = {
    spec.kind: spec for spec in (
        ImportKind("horses", "Horse profiles", "horses",
                   ("name", "barn_name", "breed", "age", "color", "height_hands", "discipline", "stall", "owner",
                    "status", "wellness_score", "allergies", "feed_plan", "turnout_group", "behavior_flags", "photo_url"),
                   _horses_context, _build_horse),
        ImportKind("owners", "Owners and clients", "owners",
                   ("full_name", "email", "phone", "emergency_contact", "billing_preferences", "waiver_signed"),
                   _owners_context, _build_owner),
        ImportKind("riders", "Riders", "riders",
                   ("full_name", "birthdate", "age", "skill_level", "goals", "trainer", "emergency_contact", "photo_url"),
                   _riders_context, _build_rider,
                   note="Adults only. A rider whose birthdate or age is missing or under 18 is held for guardian review."),
        ImportKind("staff", "Team invitations", "invites",
                   ("email", "full_name", "role", "message"),
                   _staff_context, _build_staff, setup_role_required=True,
                   note="Creates pending invitations without sending mail; send each from the Team step with Resend."),
        ImportKind("feed_templates", "Feed templates", "feed_templates",
                   ("meal", "hay_type", "hay_lbs", "grain_type", "grain_lbs", "supplements", "med_timing", "instructions"),
                   _feed_context, _build_feed_template),
        ImportKind("medications", "Medications", "medications",
                   ("horse", "name", "dosage", "route", "frequency", "times", "start_date", "end_date", "prescribing_vet", "notes"),
                   _medications_context, _build_medication),
        ImportKind("inventory", "Inventory and supplies", "inventory",
                   ("category", "name", "quantity", "unit", "reorder_at", "vendor", "cost_per_unit", "notes"),
                   _inventory_context, _build_inventory),
        ImportKind("recurring_schedules", "Recurring schedules and calendars", "recurring_schedules",
                   ("type", "name", "time", "days_of_week", "location", "notes"),
                   _schedules_context, _build_schedule),
        ImportKind("training", "Training logs", "training",
                   ("horse", "date", "trainer", "discipline", "exercises", "notes", "rating", "homework"),
                   _training_context, _build_training,
                   note="Imported sessions are internal (not owner-visible) and carry no safety stop or student link."),
        ImportKind("service_providers", "Service providers", "service_providers",
                   ("name", "category", "company", "phone", "email", "address", "notes", "is_primary_for_barn"),
                   _providers_context, _build_provider),
    )
}


def import_kind_catalog() -> List[Dict[str, Any]]:
    return [
        {"kind": spec.kind, "label": spec.label, "columns": list(spec.template),
         "setup_role_required": spec.setup_role_required, "note": spec.note, "status": "active"}
        for spec in IMPORT_KINDS.values()
    ] + [
        {"kind": kind, "label": kind.replace("_", " ").capitalize(), "columns": [],
         "setup_role_required": False, "note": reason, "status": "deferred"}
        for kind, reason in DEFERRED_IMPORT_KINDS.items()
    ]


# ---------------------------------------------------------------- dry run (FF-05-R003)

# Columns a kind reads besides its template, and the template field each one fills.
COLUMN_ALIASES: Dict[str, Dict[str, str]] = {
    "horses": {"owner_name": "owner"},
    "owners": {"name": "full_name"},
    "riders": {"name": "full_name", "trainer_name": "trainer", "trainer_email": "trainer",
               "date_of_birth": "birthdate", "dob": "birthdate"},
    "staff": {"name": "full_name"},
    "inventory": {"item": "name"},
    "medications": {"horse_name": "horse", "medication": "name"},
    "recurring_schedules": {"days": "days_of_week", "location_name": "location"},
    "training": {"horse_name": "horse", "trainer_name": "trainer", "trainer_email": "trainer"},
    "service_providers": {"full_name": "name"},
}
# Fields a kind reads that its template does not list.
EXTRA_FIELDS: Dict[str, Tuple[str, ...]] = {"riders": ("minor_status",)}

# Who may commit each kind; the same authority the commit checks (core/recovery_onboarding.py).
COMMIT_AUTHORITY: Dict[str, str] = {
    "horses": "Barn management or a trainer.",
    "medications": "Barn staff.",
    "training": "People who record training; a trainer imports only their own sessions.",
    "riders": "Staff who manage rider records.",
}
DEFAULT_COMMIT_AUTHORITY = "Barn management."

# What committing a kind does besides creating its records.
SIDE_EFFECTS: Dict[str, Tuple[str, ...]] = {
    "staff": ("Creates pending invitations. No mail is sent; send each from the Team step.",),
    "riders": ("A rider whose birthdate or age is missing or under 18 is held for guardian review, not created.",),
    "horses": ("An owner named in the file must already be an owner record or a member of this barn.",),
    "medications": ("Creates medication records for the named horses. No dose is given or logged.",),
    "training": ("Imported sessions are internal: not shown to owners, and linked to no student.",
                 "A horse under a Safety Stop is refused, as on the training page.",
                 "A session for a horse whose rider is not recorded as an adult is held for the training page.",),
}
NO_SIDE_EFFECTS = ("Creates records only. No one is notified.",)

RECONCILIATION_STATEMENT = (
    "There is no bulk undo: created records stay, and each is changed or removed on its own page. Every row keeps "
    "a receipt. A retry writes only rows that failed or never started; a row whose outcome is uncertain is held "
    "until its receipt confirms it, so nothing is created twice.")


def column_mapping(spec: ImportKind, columns: List[str]) -> Dict[str, Any]:
    """Which uploaded column fills which field, which are ignored, and which template fields are absent."""
    fields = set(spec.template) | set(EXTRA_FIELDS.get(spec.kind, ()))
    aliases = COLUMN_ALIASES.get(spec.kind, {})
    mapping = [{"column": column, "field": column if column in fields else aliases.get(column)} for column in columns]
    filled = {m["field"] for m in mapping if m["field"]}
    return {
        "mapping": mapping,
        "ignored_columns": [m["column"] for m in mapping if not m["field"]],
        "absent_fields": [f for f in spec.template if f not in filled],
    }


def dry_run_statement(spec: ImportKind, columns: List[str], barn: Dict[str, Any]) -> Dict[str, Any]:
    """What a commit would do, stated before it: destination, mapping, authority, effects and constraints."""
    return {
        "destination": {"barn_id": barn.get("id"), "barn_name": barn.get("name"), "kind": spec.kind,
                        "record_type": spec.label},
        **column_mapping(spec, columns),
        "permission": {"who_may_commit": COMMIT_AUTHORITY.get(spec.kind, DEFAULT_COMMIT_AUTHORITY),
                       "actor_may_commit": True},
        "side_effects": list(SIDE_EFFECTS.get(spec.kind, NO_SIDE_EFFECTS)),
        "constraints": {"undo": False, "reconciliation": "receipt", "statement": RECONCILIATION_STATEMENT},
    }


async def load_import_context(db, user: Dict[str, Any], spec: ImportKind,
                              rows: List[Dict[str, str]], settings: Dict[str, Any]) -> ImportContext:
    return await spec.load_context(db, user, rows, settings)


def review_rows(spec: ImportKind, rows: List[Dict[str, str]], ctx: ImportContext) -> Dict[str, Any]:
    """Dry run: classify every row against the context without writing.

    Rows are checked in order and duplicates inside the file count too, so a
    name that appears twice in the CSV is flagged on its second appearance.
    """
    seen = ImportContext(user=ctx.user, barn_id=ctx.barn_id, existing=set(ctx.existing),
                         lookups=ctx.lookups, settings=ctx.settings)
    row_reviews: List[Dict[str, Any]] = []
    duplicates: List[str] = []
    for index, row in enumerate(rows, start=1):
        result = spec.build_row(row, seen)
        if result.is_duplicate and result.display:
            duplicates.append(result.display)
        if result.status == STATUS_READY:
            seen.remember(result.key)
        row_reviews.append({"row": index, "status": result.status, "messages": result.messages,
                            "display": result.display})
    summary = {
        "ready": sum(1 for r in row_reviews if r["status"] == STATUS_READY),
        "warnings": sum(1 for r in row_reviews if r["status"] == STATUS_WARNING),
        "holds": sum(1 for r in row_reviews if r["status"] == STATUS_HOLD),
        "errors": sum(1 for r in row_reviews if r["status"] == STATUS_ERROR),
    }
    return {
        "row_reviews": row_reviews,
        "review_summary": summary,
        "duplicates": duplicates,
        # Historical all-row clients use this flag. The selective editor uses
        # explicit ready-row selections while retaining every reviewed row.
        "commit_allowed": summary["errors"] == 0 and (summary["ready"] + summary["warnings"]) > 0,
    }
