"""A provider's complete roster of granted horses, by location (FF-26-R001).

Behind ``PROVIDER_FEATURES=location_roster``. The operating center keeps its
recent-activity view (bounded at 500 horses); this roster is the complete one.

It applies the same access rules as ``provider_access.provider_grants``:
active RF10 assignments linked to the provider, FD-27 ``provider`` ledger
grants, the provider's category filter, and no horse in a disabled barn. It
then adds what the requirement asks for:

* **Nothing silently cut.** Every read is complete. Above a safety ceiling the
  roster is refused (503 ``roster_too_large``), never truncated.
* **By location.** Horses are grouped by the barn they are currently in, which
  must be the barn the grant was issued for: a horse that moved away is not
  shown there and is not shown anywhere else either.
* **Stable identity.** Each horse is keyed by its id, so two horses with the
  same name stay two rows. FD-27 identity redactions are applied per horse.
* **Only permitted service context.** For each horse, the categories it is
  granted for, with the last and next service dates the grant carries.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import horse_ledger_grants as hlg
from core import provider_features
from core.provider_access import (ACTIVE_GRANT_STATUS, _category_allowed, catalog_email_clause, is_provider_user,
                                  redact_for_grants)

FEATURE = provider_features.LOCATION_ROSTER
# Far above any real practice; past it the roster is refused, never cut.
CEILING = 5000
_BATCH = 500
HORSE_FIELDS = ("id", "barn_id", "name", "breed", "age", "sex", "status", "discipline", "allergies")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _too_large() -> HTTPException:
    return HTTPException(503, {"code": "roster_too_large",
                               "message": f"This roster is larger than {CEILING} grants; it cannot be shown "
                                          "completely here. Contact support."})


async def _all(cursor) -> List[Dict[str, Any]]:
    rows = await cursor.to_list(CEILING + 1)
    if len(rows) > CEILING:
        raise _too_large()
    return rows


async def complete_grants(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """``provider_grants`` with no read caps; fails closed past the ceiling."""
    if not is_provider_user(user):
        return []
    uid = user.get("id")
    # The shared provider_service_provider_ids reads at most 500 catalog rows;
    # the roster reads them all, under the same ceiling.
    links: List[Dict[str, Any]] = []
    if uid:
        links += [{"provider_user_id": uid}, {"user_id": uid}, {"linked_user_id": uid}]
    links += await catalog_email_clause(db, user)
    provider_ids: List[str] = []
    if links:
        catalog = await _all(db.service_providers.find(
            {"$or": links, "status": {"$ne": "archived"}}, {"_id": 0, "id": 1}))
        provider_ids = list(dict.fromkeys(r.get("id") for r in catalog if r.get("id")))
    clauses: List[Dict[str, Any]] = []
    if uid:
        clauses += [{"provider_user_id": uid}, {"provider_user_ids": uid}]
    if provider_ids:
        clauses.append({"provider_id": {"$in": provider_ids}})
    rows: List[Dict[str, Any]] = []
    if clauses:
        rows = await _all(db.horse_provider_assignments.find(
            {"status": ACTIVE_GRANT_STATUS, "$or": clauses}, {"_id": 0}))
    # FD-27 provider ledger grants, shaped exactly as hlg.provider_grant_rows.
    category_by_role = {"veterinarian": "vet", "farrier": "farrier"}
    role = (user.get("role") or "").strip().lower()
    ledger = await _all(db[hlg.COLLECTION].find(
        {"grant_type": hlg.GRANT_TYPE, "grantee_user_id": uid, "status": hlg.STATUS_ACTIVE,
         "category": hlg.CATEGORY_PROVIDER}, {"_id": 0}))
    now = hlg.now_utc()
    for row in ledger:
        if row.get("category") != hlg.CATEGORY_PROVIDER or hlg.effective_status(row, now) != hlg.STATUS_ACTIVE:
            continue
        rows.append({
            "id": row["id"], "horse_id": row.get("horse_id"), "barn_id": row.get("barn_id"),
            "provider_user_id": row.get("grantee_user_id"), "status": hlg.STATUS_ACTIVE,
            "category": category_by_role.get(role, "other"),
            "source": "fd27_grant", "redactions": list(row.get("redactions") or []),
        })
    if len(rows) > CEILING:
        raise _too_large()
    filtered = [r for r in rows if r.get("horse_id") and _category_allowed(user, r.get("category"))]
    barn_ids = sorted({r.get("barn_id") for r in filtered if r.get("barn_id")})
    disabled = set()
    if barn_ids:
        try:
            barns = await db.barns.find({"id": {"$in": barn_ids}}, {"_id": 0, "id": 1, "status": 1}).to_list(None)
        except Exception:
            raise HTTPException(503, "Provider access is temporarily unavailable") from None
        disabled = {b.get("id") for b in barns if (b.get("status") or "").strip().lower() == "disabled"}
    return [r for r in filtered if r.get("barn_id") not in disabled]


def _chunks(values: List[str]) -> Iterable[List[str]]:
    for i in range(0, len(values), _BATCH):
        yield values[i:i + _BATCH]


async def location_roster(db, user: Dict[str, Any], *, barn_id: Optional[str] = None) -> Dict[str, Any]:
    grants = await complete_grants(db, user)
    by_horse: Dict[str, List[Dict[str, Any]]] = {}
    for g in grants:
        by_horse.setdefault(g["horse_id"], []).append(g)
    projection = {"_id": 0, **{f: 1 for f in HORSE_FIELDS}}
    horses: Dict[str, Dict[str, Any]] = {}
    for ids in _chunks(sorted(by_horse)):
        for row in await db.horses.find({"id": {"$in": ids}}, projection).to_list(None):
            hid = row.get("id")
            if hid not in by_horse:
                continue
            # If two documents share an id, keep the one a grant's barn matches.
            fits = any(not g.get("barn_id") or g.get("barn_id") == row.get("barn_id") for g in by_horse[hid])
            if hid not in horses or (fits and not horses[hid][1]):
                horses[hid] = (row, fits)
    locations: Dict[str, Dict[str, Any]] = {}
    for horse_id, rows in by_horse.items():
        found = horses.get(horse_id)
        if found is None:
            continue
        horse = found[0]
        # The grant's barn must be the horse's barn now, as grant_horse_filter
        # requires; a grant with no barn follows the horse. Only those grants
        # describe the service here.
        applying = [g for g in rows if not g.get("barn_id") or g.get("barn_id") == horse.get("barn_id")]
        if not applying:
            continue
        if barn_id is not None and horse.get("barn_id") != barn_id:
            continue
        shown = redact_for_grants(dict(horse), grants)
        services = sorted(({
            "category": g.get("category"), "source": g.get("source") or "assignment",
            "last_service_date": g.get("last_service_date"), "next_due_date": g.get("next_due_date"),
        } for g in applying), key=lambda s: (s["category"] or "", s["source"]))
        location = locations.setdefault(horse.get("barn_id") or "", {
            "barn_id": horse.get("barn_id"), "barn_name": None, "horses": []})
        location["horses"].append({**{f: shown.get(f) for f in HORSE_FIELDS},
                                   "allergies": shown.get("allergies") or [], "services": services})
    names = {}
    ids = [b for b in locations if b]
    if ids:
        names = {b["id"]: b.get("name") for b in await db.barns.find(
            {"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(None)}
    out = []
    for key, location in locations.items():
        location["barn_name"] = names.get(key)
        location["horses"].sort(key=lambda h: ((h.get("name") or "").casefold(), h.get("id") or ""))
        location["horse_count"] = len(location["horses"])
        out.append(location)
    out.sort(key=lambda l: ((l.get("barn_name") or "").casefold(), l.get("barn_id") or ""))
    return {"complete": True, "locations": out, "horse_count": sum(l["horse_count"] for l in out),
            "location_count": len(out)}
