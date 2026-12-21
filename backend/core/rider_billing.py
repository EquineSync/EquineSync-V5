"""Whether an adult rider has taken over their own billing.

Turning 18 changes one thing by itself: messages between a rider and their trainer no longer need a guardian. What else
a guardian decides goes on until the rider is the one who pays. Each record read here is one the app already keeps, and
"accepted and current" is asked of the module that owns it. Nothing is written.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict

from core.tenancy import barn_filter


async def taken_over(db, user: Dict[str, Any], rider: Dict[str, Any], student: Dict[str, Any]) -> bool:
    """True when one of the rider's own logins is the account the barn bills for them, or has accepted a billing
    responsibility or a trainer agreement for them that is current today. An offer nobody accepted is not one."""
    from core import adulthood, billing_responsibility as br, trainer_billing_authority as tba
    logins = await adulthood.rider_user_ids(db, student)
    if not logins:
        return False
    if rider.get("account_user_id") in logins:
        return True
    rows = await db[br.COLLECTION].find(barn_filter(user, {"payer_user_id": {"$in": logins}, "status": "active"}),
                                        {"_id": 0}).to_list(length=None)
    if any(br._active(row) and (row.get("rider_id") == rider["id"] or row.get("student_profile_id") == student["id"])
           for row in rows):
        return True
    themselves = ({"kind": "rider", "id": rider["id"]}, {"kind": "student", "id": student["id"]})
    agreements = await db[tba.AGREEMENTS].find(barn_filter(user, {"versions.payer_user_id": {"$in": logins}, "status": "active"}),
                                               {"_id": 0}).to_list(length=None)
    current = [tba.version_at(agreement, date.today().isoformat()) for agreement in agreements]
    return any(v and v["payer_user_id"] in logins and v.get("accepted_by") == v["payer_user_id"] and v["beneficiary"] in themselves
               for v in current)
