"""RF10 provider grant helpers.

Provider roles must not inherit barn-wide horse or care visibility. Access is
driven by active `horse_provider_assignments` rows linked to the provider user
by stable ID.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException


PROVIDER_ROLES = {"service_provider", "veterinarian", "farrier"}
PROVIDER_CATEGORY_BY_ROLE = {
    "veterinarian": {"vet"},
    "farrier": {"farrier"},
}
ACTIVE_GRANT_STATUS = "active"


def role_name(user: Dict[str, Any]) -> str:
    return (user.get("role") or "").strip().lower()


def is_provider_user(user: Dict[str, Any]) -> bool:
    return role_name(user) in PROVIDER_ROLES


def _uniq(values: Iterable[Optional[str]]) -> List[str]:
    out: List[str] = []
    for value in values:
        if value and value not in out:
            out.append(value)
    return out


def _category_allowed(user: Dict[str, Any], category: Optional[str]) -> bool:
    allowed = PROVIDER_CATEGORY_BY_ROLE.get(role_name(user))
    return not allowed or category in allowed


async def catalog_email_clause(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A barn's provider catalogue row can name its provider by email alone. That links it to the account using that
    email only once the account has shown it holds the inbox (``config.inbox_proven``; lead, 9 Nov 2026): otherwise
    whoever signed up with a vet's address first would read that vet's horses. Every resolver that reads the catalogue
    for a user uses this, so they stay the same query.

    A missing flag counts as proven (legacy and invited accounts), so a user read with a projection that kept the
    email but dropped ``email_verified`` would pass unchecked. When the key is absent, the flag is read here."""
    if not user.get("email"):
        return []
    from core.config import inbox_proven
    flags = user
    if "email_verified" not in user and user.get("id"):
        flags = await db.users.find_one({"id": user["id"]}, {"_id": 0, "email_verified": 1}) or {}
    return [{"email": user["email"]}] if inbox_proven(flags) else []


async def provider_service_provider_ids(db, user: Dict[str, Any]) -> List[str]:
    """Return service-provider catalog rows explicitly linked to this user."""
    uid = user.get("id")
    clauses: List[Dict[str, Any]] = []
    if uid:
        clauses.extend([
            {"provider_user_id": uid},
            {"user_id": uid},
            {"linked_user_id": uid},
        ])
    clauses += await catalog_email_clause(db, user)
    if not clauses:
        return []
    rows = await db.service_providers.find(
        {"$or": clauses, "status": {"$ne": "archived"}},
        {"_id": 0, "id": 1},
    ).to_list(500)
    return _uniq([row.get("id") for row in rows])


async def provider_grants(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Active provider-horse grants visible to this provider user."""
    if not is_provider_user(user):
        return []
    uid = user.get("id")
    provider_ids = await provider_service_provider_ids(db, user)
    clauses: List[Dict[str, Any]] = []
    if uid:
        clauses.extend([
            {"provider_user_id": uid},
            {"provider_user_ids": uid},
        ])
    if provider_ids:
        clauses.append({"provider_id": {"$in": provider_ids}})
    if not clauses:
        return []

    rows = await db.horse_provider_assignments.find(
        {"status": ACTIVE_GRANT_STATUS, "$or": clauses},
        {"_id": 0},
    ).to_list(1000)
    # FD-2026-09-09-27: a ``provider`` ledger grant issued by the owner, the
    # trainer, or a barn owner or manager reads exactly like an assignment
    # row, so every provider read below follows it (and its redactions).
    from core import horse_ledger_grants as hlg  # local: hlg imports PROVIDER_ROLES from here
    rows = rows + await hlg.provider_grant_rows(db, user)
    filtered = [
        row for row in rows
        if row.get("horse_id") and _category_allowed(user, row.get("category"))
    ]
    if not filtered:
        return []

    barn_ids = _uniq([row.get("barn_id") for row in filtered])
    disabled: Set[str] = set()
    try:
        barns = await db.barns.find(
            {"id": {"$in": barn_ids}},
            {"_id": 0, "id": 1, "status": 1},
        ).to_list(1000)
    except Exception:
        raise HTTPException(503, "Provider access is temporarily unavailable") from None
    try:
        disabled = {
            row["id"] for row in barns
            if (row.get("status") or "").strip().lower() == "disabled"
        }
    except Exception:
        # Preserve legacy incomplete/malformed-row handling. A failed lookup
        # above is different: it cannot establish the target barn's status.
        disabled = set()
    return [row for row in filtered if row.get("barn_id") not in disabled]


async def provider_granted_horse_ids(db, user: Dict[str, Any]) -> List[str]:
    return _uniq([row.get("horse_id") for row in await provider_grants(db, user)])


def grant_horse_filter(grants: List[Dict[str, Any]], horse_id: Optional[str] = None) -> Dict[str, Any]:
    clauses = []
    for grant in grants:
        if horse_id and grant.get("horse_id") != horse_id:
            continue
        clause = {"id": grant.get("horse_id")}
        if grant.get("barn_id"):
            clause["barn_id"] = grant["barn_id"]
        clauses.append(clause)
    if not clauses:
        return {"id": "__no_provider_grants__"}
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


def grant_care_filter(grants: List[Dict[str, Any]], horse_id: Optional[str] = None) -> Dict[str, Any]:
    clauses = []
    for grant in grants:
        if horse_id and grant.get("horse_id") != horse_id:
            continue
        clause = {"horse_id": grant.get("horse_id")}
        if grant.get("barn_id"):
            clause["barn_id"] = grant["barn_id"]
        clauses.append(clause)
    if not clauses:
        return {"horse_id": "__no_provider_grants__"}
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


async def grant_note_filter(db, grants: List[Dict[str, Any]]) -> Dict[str, Any]:
    """grant_care_filter for provider visit notes: each granted horse with its merged-away profiles, where their merge
    run would have moved a note, still under the grant's own barn. A note stays on the profile merged away (founder
    C93) and is read through the kept horse, so every reader of a provider's notes sees what it saw when notes moved
    (the lead, 11 Nov 2026): the operating center and the provider's visit-notes export alike."""
    from core.horse_merge_preview import merged_away
    merged: Dict[str, List[Dict[str, Any]]] = {}
    clauses = []
    for grant in grants:
        horse_id = grant.get("horse_id")
        if horse_id and horse_id not in merged:
            merged[horse_id] = await merged_away(db, horse_id)
        away = merged.get(horse_id, []) if horse_id else []
        clause: Dict[str, Any] = {"$or": [{"horse_id": horse_id}, *away]} if away else {"horse_id": horse_id}
        if grant.get("barn_id"):
            clause = {**clause, "barn_id": grant["barn_id"]}
        clauses.append(clause)
    if not clauses:
        return grant_care_filter(grants)
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


def grant_redactions(grants: List[Dict[str, Any]], horse_id: Optional[str], barn_id: Optional[str] = None) -> List[str]:
    """The FD-27 identity redactions in force for this provider on this horse.
    An unredacted assignment or grant on the same horse lifts them; with the
    horse's ``barn_id``, one left over from a barn it has moved from doesn't,
    because that row reaches nothing here."""
    keys: Optional[set] = None
    for row in grants:
        if row.get("horse_id") != horse_id:
            continue
        if barn_id and row.get("barn_id") and row.get("barn_id") != barn_id:
            continue
        current = set(row.get("redactions") or [])
        keys = current if keys is None else (keys & current)
    return sorted(keys or [])


def redact_for_grants(horse: Dict[str, Any], grants: List[Dict[str, Any]]) -> Dict[str, Any]:
    keys = grant_redactions(grants, (horse or {}).get("id"), (horse or {}).get("barn_id"))
    if not keys:
        return horse
    from core import horse_ledger_grants as hlg
    return hlg.redact_horse(horse, keys)


# The barn's own access bookkeeping on a horse row: who else may see or lease
# the horse, who was removed, and member sharing choices. A provider outside
# the barn never needs these (FF-04-R011: no default all-record exchange).
# Internal checks still read them from the stored row; only the response a
# provider receives drops them. FF-06-R010: who last edited the horse's details
# (a staff user id) and that edit's request id are the barn's too, as are its command records: editor_proofs (each
# with the acting manager's id, kept after a board move) and an in-flight board_move_command (actor, owner, recorder).
BARN_ACCESS_FIELDS = ("lessee_user_ids", "ledger_viewer_user_ids", "removed_custodian_user_ids", "member_sharing",
                      "profile_updated_by", "profile_last_request_id", "editor_proofs", "board_move_command")


# Account ids on a horse whose names don't end in _user_id(s). A provider never receives them (lead, 9 Nov 2026: "a
# share never hands its recipient an account id"), and neither does a provider the barn assigned. pending_owner_id is
# the incoming owner of a staged transfer (an account id when they have one); rider_id a manager-set rider.
HORSE_ACCOUNT_FIELDS = ("trainer_id", "owner_id", "primary_owner_id", "secondary_owner_ids", "pending_owner_id",
                        "rider_id")


def _is_account_key(key: Any) -> bool:
    return isinstance(key, str) and (key in ("user_id", "user_ids") or key.endswith("_user_id")
                                     or key.endswith("_user_ids"))


def strip_account_ids(value: Any) -> Any:
    """Every key named user_id or user_ids, or ending _user_id or _user_ids, at any depth. An account id stored under
    another name isn't caught: a writer uses one of those names, or adds the field to HORSE_ACCOUNT_FIELDS."""
    if isinstance(value, dict):
        return {k: strip_account_ids(v) for k, v in value.items() if not _is_account_key(k)}
    if isinstance(value, list):
        return [strip_account_ids(v) for v in value]
    return value


def provider_horse_view(horse: Dict[str, Any], grants: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The horse as a provider receives it: FD-27 redactions, then without the barn's access bookkeeping, and without
    anyone's account id: the trainer's, the owners' (whatever the owner_identity redaction; owners' names still follow
    it), a guardian's, or whoever listed the horse. Internal checks still read the stored row. #1588: the emergency
    veterinary authorization without its excluded vets, since the provider reading may be the vet the owner excluded."""
    from core.emergency_vet_lists import without_excluded
    from core.emergency_vet_record import RECORD, for_horse_response
    shown = redact_for_grants(for_horse_response(horse), grants)
    kept = {k: v for k, v in (shown or {}).items() if k not in BARN_ACCESS_FIELDS and k not in HORSE_ACCOUNT_FIELDS}
    if RECORD in kept:
        kept[RECORD] = without_excluded(kept[RECORD])
    return strip_account_ids(kept)


async def require_provider_horse_access(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    grants = await provider_grants(db, user)
    if not any(row.get("horse_id") == horse_id for row in grants):
        raise HTTPException(404, "Horse not found")
    horse = await db.horses.find_one(grant_horse_filter(grants, horse_id), {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return redact_for_grants(horse, grants)


async def service_provider_user_exists(db, user: Dict[str, Any], provider_user_id: Optional[str]) -> bool:
    if not provider_user_id:
        return True
    found = await db.users.find_one(
        {
            "id": provider_user_id,
            "barn_id": user.get("barn_id"),
            "role": {"$in": sorted(PROVIDER_ROLES)},
        },
        {"_id": 0, "id": 1},
    )
    return bool(found)
