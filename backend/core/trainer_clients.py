"""A trainer's clients (C72 slice c, ground G2), behind FACILITY_FEATURES=trainer_authority.

Founder, Facilities session, 3 Nov 2026 ~08:51Z: a trainer may change a horse's turnout "if the horse owner's profile
is attached to the trainer's profile". ~09:11Z (Q1, defaults accepted): "attached" means the trainer invites the owner
as a client and the owner accepts; it is a two-way link either side can end. Lead (d): a minor owner's verified
guardian stands in for the owner everywhere, and a minor's own account never acts.

* invited -> active (the client accepts) | declined (the client) | withdrawn (the trainer, before an answer);
  active -> ended (either side). One live link (invited or active) per trainer and client in a barn.
* G2: while a link is active and both people are still current members of the barn, the trainer's roster
  (core/trainer_authority.roster) includes every horse the client speaks for here: horses they own (named on the horse
  or on an owner record it names) and, as a verified guardian, horses owned by their minor.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

LINKS = "trainer_client_links"
INVITED, ACTIVE, DECLINED, WITHDRAWN, ENDED = "invited", "active", "declined", "withdrawn", "ended"
LIVE = (INVITED, ACTIVE)
CLIENT_ROLES = ("horse_owner", "parent")  # people who own horses or stand in for a minor who does
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,100}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _view(row: Dict[str, Any], user_id: Optional[str] = None) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "trainer_user_id", "trainer_name", "client_user_id", "client_name", "state",
                                    "version", "invited_at", "answered_at", "ended_at", "ended_by_user_id")}
    if user_id:
        mine_as_trainer = row.get("trainer_user_id") == user_id
        out["side"] = "trainer" if mine_as_trainer else "client"
        out["can_accept"] = out["can_decline"] = row.get("state") == INVITED and not mine_as_trainer
        out["can_withdraw"] = row.get("state") == INVITED and mine_as_trainer
        out["can_end"] = row.get("state") == ACTIVE
    return out


async def ensure_indexes(db) -> None:
    await db[LINKS].create_index([("barn_id", 1), ("trainer_user_id", 1), ("client_user_id", 1)], unique=True,
                                 partialFilterExpression={"live": True}, name="trainer_client_links_live")
    await db[LINKS].create_index([("barn_id", 1), ("client_user_id", 1), ("state", 1)], name="trainer_client_links_client")


async def _member(db, barn_id: str, user_id: Any) -> Optional[Dict[str, Any]]:
    from core.facility_maintenance import barn_principal
    return await barn_principal(db, barn_id, user_id)


async def _is_minor(db, barn_id: str, user_id: str) -> bool:
    from core.minor_communication import resolve_minor_recipients
    return bool(await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[user_id]))


async def _notify(db, user_id: str, *, event_id: str, event_type: str, title: str, summary: str) -> None:
    from core import turnout_approvals
    await turnout_approvals._notify(db, [user_id], event_id=event_id, event_type=event_type, title=title,
                                    summary=summary, link="/trainer-connections")


# --- G2: the horses an active link reaches --------------------------------------------------------

async def client_horse_ids(db, barn_id: str, client_id: str) -> Set[str]:
    """The barn's horses this client speaks for: owned (named on the horse or on an owner record it names), or owned
    by a minor they are the verified guardian of."""
    from core import care_item_instructions as ci
    from core import trainer_authority as ta
    return set(await ta._owned(db, barn_id, client_id)) | set(await ci.guardian_horse_ids(db, {"id": client_id}, barn_id))


async def attached_horse_ids(db, barn_id: str, trainer_id: str) -> Set[str]:
    """G2 for trainer_authority.roster: horses of clients with an active link, while both are current members here
    and the client is not a minor's own account."""
    rows = await db[LINKS].find({"barn_id": barn_id, "trainer_user_id": trainer_id, "state": ACTIVE},
                                {"_id": 0, "client_user_id": 1}).to_list(500)
    clients = sorted({r["client_user_id"] for r in rows if r.get("client_user_id")})
    if not clients or not await _member(db, barn_id, trainer_id):
        return set()
    from core.facility_maintenance import barn_principals
    current = await barn_principals(db, barn_id, clients)
    out: Set[str] = set()
    for client in clients:
        if client in current and not await _is_minor(db, barn_id, client):
            out |= await client_horse_ids(db, barn_id, client)
    return out


# --- the link -----------------------------------------------------------------------------------------

async def candidates(db, barn_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """For a trainer: current members here who may become clients (owners and guardians, never a minor's own
    account), with no live link to this trainer."""
    if (user or {}).get("role") != "trainer" or not await _member(db, barn_id, user.get("id")):
        raise HTTPException(403, "Only a trainer at this barn invites clients.")
    rows = await db.users.find({"barn_id": barn_id, "role": {"$in": list(CLIENT_ROLES)}},
                               {"_id": 0, "id": 1, "full_name": 1}).to_list(500)
    live = {r["client_user_id"] for r in await db[LINKS].find(
        {"barn_id": barn_id, "trainer_user_id": user["id"], "state": {"$in": list(LIVE)}},
        {"_id": 0, "client_user_id": 1}).to_list(500)}
    from core.facility_maintenance import barn_principals
    current = await barn_principals(db, barn_id, [r["id"] for r in rows if r.get("id")])
    out = []
    for r in rows:
        if r.get("id") in current and r["id"] not in live and r["id"] != user["id"] and not await _is_minor(db, barn_id, r["id"]):
            out.append({"user_id": r["id"], "name": r.get("full_name") or "Member"})
    return sorted(out, key=lambda c: c["name"].lower())


async def list_mine(db, barn_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    uid = user.get("id")
    rows = await db[LINKS].find({"barn_id": barn_id, "$or": [{"trainer_user_id": uid}, {"client_user_id": uid}]},
                                {"_id": 0}).sort([("invited_at", -1), ("id", 1)]).to_list(200)
    return [_view(r, uid) for r in rows]


async def invite(db, barn_id: str, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    trainer = await _member(db, barn_id, user.get("id"))
    if not trainer or trainer.get("role") != "trainer":
        raise HTTPException(403, "Only a trainer at this barn invites clients.")
    client_id = body.get("client_user_id")
    client = await _member(db, barn_id, client_id)
    if not client or client.get("role") not in CLIENT_ROLES or client["id"] == trainer["id"]:
        raise HTTPException(422, "Choose a horse owner or guardian at this barn.")
    if await _is_minor(db, barn_id, client["id"]):
        raise HTTPException(422, "Invite a minor owner's guardian, not the minor.")
    rid = body.get("request_id")
    if rid is not None and (not isinstance(rid, str) or not _REQUEST_ID.match(rid)):
        raise HTTPException(422, "request_id is 8-100 letters, digits, '-' or '_'.")
    await ensure_indexes(db)
    if rid:
        seen = await db[LINKS].find_one({"barn_id": barn_id, "trainer_user_id": trainer["id"], "request_id": rid}, {"_id": 0})
        if seen:
            if seen.get("client_user_id") != client["id"]:
                raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was used for another invitation."})
            return {**_view(seen, user.get("id")), "replayed": True}
    live = await db[LINKS].find_one({"barn_id": barn_id, "trainer_user_id": trainer["id"], "client_user_id": client["id"],
                                     "live": True}, {"_id": 0})
    if live:
        raise HTTPException(409, {"code": "already_linked", "message": "This person is already invited or your client."})
    now = _now()
    row = {"id": f"tcl_{uuid.uuid4().hex}", "barn_id": barn_id, "trainer_user_id": trainer["id"],
           "trainer_name": trainer.get("name"), "client_user_id": client["id"], "client_name": client.get("name"),
           "state": INVITED, "live": True, "version": 1, "invited_at": now, "answered_at": None, "ended_at": None,
           "ended_by_user_id": None, **({"request_id": rid} if rid else {})}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[LINKS].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, {"code": "already_linked", "message": "This person is already invited or your client."})
    await _notify(db, client["id"], event_id=row["id"], event_type="trainer_client.invited",
                  title=f"{trainer.get('name') or 'A trainer'} invites you to be a client",
                  summary="Accepting lets this trainer look after your horses' care and turnout here. Either of you can end it.")
    return {**_view(row, user.get("id")), "replayed": False}


async def _move(db, barn_id: str, user: Dict[str, Any], link_id: str, body: Dict[str, Any], *, allowed_from: str,
                to: str, who: str) -> Dict[str, Any]:
    row = await db[LINKS].find_one({"id": link_id, "barn_id": barn_id}, {"_id": 0})
    uid = user.get("id")
    if not row or uid not in (row.get("trainer_user_id"), row.get("client_user_id")):
        raise HTTPException(404, "Connection not found")
    side = "trainer" if row["trainer_user_id"] == uid else "client"
    if who != "either" and side != who:
        raise HTTPException(403, "Only the trainer withdraws an invitation; only the invited person answers it.")
    if row["state"] != allowed_from:
        raise HTTPException(409, {"code": "connection_changed", "message": f"This connection is already {row['state']}."})
    if body.get("version") != row["version"]:
        raise HTTPException(409, {"code": "connection_changed", "message": "This connection changed. Reload it."})
    if to == ACTIVE and await _is_minor(db, barn_id, uid):
        raise HTTPException(403, "A minor owner's guardian answers this.")
    now = _now()
    changes = {"state": to, "live": to in LIVE, "version": row["version"] + 1,
               **({"answered_at": now} if allowed_from == INVITED else {}),
               **({"ended_at": now, "ended_by_user_id": uid} if to in (ENDED, WITHDRAWN) else {})}
    done = await db[LINKS].update_one({"id": link_id, "state": allowed_from, "version": row["version"]}, {"$set": changes})
    if not done.matched_count:
        raise HTTPException(409, {"code": "connection_changed", "message": "This connection changed. Reload it."})
    row = {**row, **changes}
    other = row["client_user_id"] if side == "trainer" else row["trainer_user_id"]
    name = (row.get("client_name") if side == "client" else row.get("trainer_name")) or "Your connection"
    words = {ACTIVE: "accepted your invitation", DECLINED: "declined your invitation", ENDED: "ended your connection"}
    if to in words:
        await _notify(db, other, event_id=f"{row['id']}:{row['version']}", event_type=f"trainer_client.{to}",
                      title=f"{name} {words[to]}", summary="See your trainer connections.")
    return _view(row, uid)


async def accept(db, barn_id, user, link_id, body):
    return await _move(db, barn_id, user, link_id, body, allowed_from=INVITED, to=ACTIVE, who="client")


async def decline(db, barn_id, user, link_id, body):
    return await _move(db, barn_id, user, link_id, body, allowed_from=INVITED, to=DECLINED, who="client")


async def withdraw(db, barn_id, user, link_id, body):
    return await _move(db, barn_id, user, link_id, body, allowed_from=INVITED, to=WITHDRAWN, who="trainer")


async def end(db, barn_id, user, link_id, body):
    return await _move(db, barn_id, user, link_id, body, allowed_from=ACTIVE, to=ENDED, who="either")
