"""The providers who hold a current grant on a horse, and whether that grant shows them who owns it.

One rule for every feature where an owner chooses among them: the guided temporary request (FF-46-R005,
core/temporary_requests.py) and the service menu (FF-46-R002, core/provider_service_menu.py). A provider is on the list
while their account is current, a grant on the horse stands at the barn it is in now (``provider_grants``: every
assignment shape, FD-27 ledger grants, categories, disabled barns; a move leaves the old barn's assignments behind), and
the owner hasn't removed them from the horse (FD-27).
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.account_memberships import principal_is_current
from core.provider_access import ACTIVE_GRANT_STATUS, grant_redactions, is_provider_user, provider_grants

Grants = List[Dict[str, Any]]


async def grants_on(db, provider: Dict[str, Any], horses: Iterable[Dict[str, Any]]) -> Dict[str, Grants]:
    """The provider's grants that reach each horse now, by horse id; a horse none reaches isn't in the answer. A horse
    read with a projection takes ``horse_ledger_grants.FENCE_FIELDS``."""
    from core import horse_ledger_grants as hlg
    held = await provider_grants(db, provider)
    out = {}
    for horse in horses:
        here = [g for g in held if g.get("horse_id") == horse.get("id")
                and g.get("barn_id") in (None, "", horse.get("barn_id"))]
        if here and not hlg.is_removed_custodian(provider, horse):
            out[horse["id"]] = here
    return out


def shows_owner(grants: Optional[Grants]) -> bool:
    """Whether these grants on one horse show who owns it: there is one, and not every one hides the owner."""
    return bool(grants) and "owner_identity" not in grant_redactions(grants, grants[0].get("horse_id"))


async def granted_provider(db, horse: Dict[str, Any], provider_user_id: str) -> Optional[Tuple[Dict[str, Any], Grants]]:
    """The provider's account and their grants on this horse, or None when no grant of theirs stands."""
    account = await db.users.find_one({"id": provider_user_id}, {"_id": 0})
    if not principal_is_current(account) or not is_provider_user(account):
        return None
    here = (await grants_on(db, account, [horse])).get(horse.get("id"))
    return (account, here) if here else None


def provider_name(account: Dict[str, Any]) -> Optional[str]:
    for field in ("full_name", "business_name"):
        name = str(account.get(field) or "").strip()[:200]
        if name:
            return name
    return None


async def granted_providers(db, horse: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Grants]]:
    """Everyone an assignment or an FD-27 grant on the horse may lead to, kept only where ``granted_provider`` finds
    them."""
    from core import horse_ledger_grants as hlg
    rows = await db.horse_provider_assignments.find(
        {"horse_id": horse["id"], "status": ACTIVE_GRANT_STATUS},
        {"_id": 0, "provider_user_id": 1, "provider_user_ids": 1, "provider_id": 1}).to_list(500)
    grants = await db[hlg.COLLECTION].find(
        {"horse_id": horse["id"], "category": hlg.CATEGORY_PROVIDER, "status": hlg.STATUS_ACTIVE},
        {"_id": 0, "grantee_user_id": 1}).to_list(500)
    ids = {r.get("provider_user_id") for r in rows} | {g.get("grantee_user_id") for g in grants}
    for r in rows:
        ids.update(r.get("provider_user_ids") or [])
    # A barn's directory entry is linked to an account by id or by its email (provider_service_provider_ids).
    entries = await db.service_providers.find(
        {"id": {"$in": sorted({r["provider_id"] for r in rows if isinstance(r.get("provider_id"), str)})}},
        {"_id": 0, "provider_user_id": 1, "user_id": 1, "linked_user_id": 1, "email": 1}).to_list(500)
    for e in entries:
        ids.update(e.get(f) for f in ("provider_user_id", "user_id", "linked_user_id"))
    emails = sorted({e["email"] for e in entries if isinstance(e.get("email"), str) and e["email"]})
    if emails:
        ids.update(u["id"] for u in await db.users.find({"email": {"$in": emails}}, {"_id": 0, "id": 1}).to_list(500))
    found = [await granted_provider(db, horse, uid) for uid in sorted(i for i in ids if isinstance(i, str) and i)]
    return [one for one in found if one]
