"""Leasees read a leased horse's provider records, read-only (founder decision
27 Oct 2026, "All three", FOUNDER_ROW_DECISIONS B18).

An active leasee (FD-2026-09-09-08 read scope) reads the leased horse's
provider visits, visit prep and provider documents as the owner does, and
writes none of them.

"Active" is checked against the lease itself, not only the denormalised
``lessee_user_ids`` on the horse, because that list can lag an ``ends_at``
until the expiry pass runs (core/leasee_grants.effective_status): the user is
listed on the horse, holds a lessee role, is a current account, and has an
active, unexpired lease grant for this horse. A lease that has ended, been
revoked or whose account is suspended gets nothing. The FD-27 removed-custodian
fence still applies in each route.

Scoped to the lease's barn: only a lease issued in the horse's current barn
counts. A lease is issued in the horse's barn (core/leasee_grants.py), and a
horse move (core/horse_moves.py) leaves it in place, so after a move the old
lease reads nothing, and the visits route keeps a leasee to the horse's current
barn. Like the owner on these routes, and unlike the FD-08 ledger reads
(routes/horse_ledger.py, which also require the active barn), the leasee is not
required to be signed into that barn.
"""
from __future__ import annotations

from typing import Any, Dict

from core import leasee_grants as fd08
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current


async def is_active_lessee(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    uid = user.get("id")
    listed = horse.get(fd08.HORSE_FIELD)
    if not uid or not isinstance(listed, list) or uid not in listed or not fd08.is_lessee_role(user):
        return False
    if not horse.get("barn_id"):
        return False
    me = await db.users.find_one({"id": uid}, PRINCIPAL_STATUS_PROJECTION)
    if not principal_is_current(me):
        return False
    leases = await db[fd08.COLLECTION].find(
        {"horse_id": horse.get("id"), "barn_id": horse.get("barn_id"), "grant_type": fd08.GRANT_TYPE,
         "grantee_user_id": uid, "status": fd08.STATUS_ACTIVE}, {"_id": 0, "status": 1, "ends_at": 1}).to_list(20)
    return any(fd08.effective_status(r) == fd08.STATUS_ACTIVE for r in leases)
