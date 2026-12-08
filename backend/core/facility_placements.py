"""Versioned horse placements. Only the server creates approval snapshots."""

from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from uuid import uuid4

from fastapi import HTTPException
from core import facility_locations as fl, turnout_approvals as ta
from core.location_occupancy import Placement, PlacementRead, count_planned_occupancy


def _date(value):
    if not isinstance(value, str):
        raise ValueError
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError
    return moment.astimezone(timezone.utc)


def command(body):
    strings = ("request_id", "horse_id", "location_id")
    if any(
        not isinstance(body.get(k), str) or not 1 <= len(body[k].strip()) <= 128
        for k in strings
    ):
        raise HTTPException(422, "Choose a horse and place and supply a request ID.")
    rev = body.get("revision")
    if type(rev) is not int or rev < 0:
        raise HTTPException(422, "A current placement revision is required.")
    try:
        start, end = _date(body.get("start")), _date(body.get("end"))
        if end <= start:
            raise ValueError
    except (ValueError, OverflowError):
        raise HTTPException(
            422, "Choose a dated interval with an offset and an end after its start."
        )
    return {
        **{k: body[k].strip() for k in strings},
        "revision": rev,
        "start": start.isoformat(),
        "end": end.isoformat(),
    }


async def save_state(db, user, horse_id):
    barn = user["barn_id"]
    if user["role"] in ta.OPERATORS:
        return "approved" if await ta.has_authority(db, barn, horse_id) else "pending"
    if user["role"] == "trainer" and await ta._trainer_grounds(
        db, user, barn, {horse_id}
    ):
        return "pending"
    raise HTTPException(403, "Placement authority is required.")


async def save(db, user, body, placement_id=None):
    if (
        not user.get("id")
        or not user.get("barn_id")
        or user.get("role") not in ta.OPERATORS | {"trainer"}
    ):
        raise HTTPException(403, "Placement authority is required.")
    cmd = command(body)
    if bool(placement_id) != bool(cmd["revision"]):
        raise HTTPException(409, "Refresh the placement revision.")
    barn, actor = user["barn_id"], user["id"]
    receipt_key = sha256(
        json.dumps([barn, actor, cmd["request_id"]]).encode()
    ).hexdigest()
    identity = placement_id or "pl_" + uuid4().hex
    target = {"_id": identity, "barn_id": barn}

    async def apply(session):
        state = await save_state(db, user, cmd["horse_id"])
        prior = await db.placement_save_receipts.find_one(
            {"_id": receipt_key}, session=session
        )
        if prior:
            if prior["command"] != cmd or prior["target"] != placement_id:
                raise HTTPException(
                    409, "This request ID was used for another placement save."
                )
            return prior["result"]
        old = await db.facility_placements.find_one(target, session=session)
        if placement_id and (not old or old["revision"] != cmd["revision"]):
            raise HTTPException(409, "The placement changed. Refresh it before saving.")
        proposal_id = identity
        basis = old.get("replaces") if old else None
        if old and old["state"] not in {"approved", "pending"}:
            raise HTTPException(409, "This placement is no longer current.")
        if old:
            previous_state = await save_state(db, user, old["horse_id"])
            if old["state"] == "approved" and (
                previous_state != "approved" or state != "approved"
            ):
                # Preserve the approved revision until someone with both authorities acts.
                state = "pending"
                basis = {
                    "placement_id": identity,
                    "revision": old["revision"],
                    "horse_id": old["horse_id"],
                }
                proposal_id = "pl_" + uuid4().hex
            if (
                old["state"] == "pending"
                and user["role"] not in ta.OPERATORS
                and actor != old["saved_by"]
            ):
                raise HTTPException(403, "This proposal belongs to another requester.")
        horse = await db.horses.find_one(
            {
                "id": cmd["horse_id"],
                "barn_id": barn,
                "archived_at": {"$exists": False},
                "lifecycle_state": {"$ne": "merged"},
            },
            {"_id": 1},
            session=session,
        )
        place = await db.facility_locations.find_one(
            {"id": cmd["location_id"], "barn_id": barn}, {"status": 1}, session=session
        )
        if not horse or not place:
            raise HTTPException(404, "Horse or location unavailable.")
        if place.get("status") != "active":
            raise HTTPException(409, "Choose an active location.")
        if basis:
            source = {
                "_id": basis["placement_id"],
                "barn_id": barn,
                "revision": basis["revision"],
                "state": "approved",
            }
            if not await db.facility_placements.find_one(
                source, {"_id": 1}, session=session
            ):
                raise HTTPException(
                    409, "The original placement changed. Review the current placement."
                )
            prior_authority = await save_state(db, user, basis["horse_id"])
            if prior_authority != "approved":
                state = "pending"
            if state == "approved":
                await db.facility_placements.update_one(
                    source, {"$set": {"state": "superseded"}}, session=session
                )
        snapshot = {
            key: cmd[key] for key in ("horse_id", "location_id", "start", "end")
        }
        snapshot.update(
            placement_id=proposal_id,
            barn_id=barn,
            revision=cmd["revision"] + 1 if identity == proposal_id else 1,
        )
        now = datetime.now(timezone.utc).isoformat()
        result = {
            **snapshot,
            "state": state,
            "saved_by": actor,
            "saved_at": now,
            "approval": (
                {"actor_id": actor, "at": now, "placement": snapshot}
                if state == "approved"
                else None
            ),
        }
        if basis and state == "pending":
            result["replaces"] = basis
        if old and proposal_id == identity:
            update = await db.facility_placements.replace_one(
                {**target, "revision": cmd["revision"]},
                {"_id": identity, **result},
                session=session,
            )
            if update.matched_count != 1:
                raise HTTPException(
                    409, "The placement changed. Refresh it before saving."
                )
        else:
            await db.facility_placements.insert_one(
                {"_id": proposal_id, **result}, session=session
            )
        await db.placement_save_receipts.insert_one(
            {
                "_id": receipt_key,
                "command": cmd,
                "target": placement_id,
                "result": result,
            },
            session=session,
        )
        return result

    return await fl.transaction(db, barn, apply)


def _placement(row):
    return Placement(
        row["placement_id"],
        row["revision"],
        row["barn_id"],
        row["location_id"],
        row["horse_id"],
        _date(row["start"]),
        _date(row["end"]),
    )


async def board(db, user, barn, visible_ids, legacy_present):
    """All current placement revisions for this board audience, independently of display pagination."""

    groups = defaultdict(list)
    invalid = set()
    editable = user.get("role") in ta.OPERATORS
    entries = []
    if user.get("role") in {"parent", "horse_owner"}:
        # Bulk lease and guardian lists are bounded. Resolve any remaining placed
        # horses through the existing per-horse access rules before counting.
        from core.care_item_instructions import guardian_of_minor_owner
        from core.provider_lessee_reads import is_active_lessee

        visible_ids = set(visible_ids)
        # The scoped board includes movement-only and placement-only horses.
        # Check candidates through the per-horse predicates when their bulk
        # relationship lists did not return them.
        query = {
            "barn_id": barn,
            "id": {"$nin": sorted(visible_ids)},
            "archived_at": {"$exists": False},
            "lifecycle_state": {"$ne": "merged"},
        }
        if user["role"] != "parent":
            query["lessee_user_ids"] = user["id"]
        async for horse in db.horses.find(query):
            if horse and (
                await is_active_lessee(db, user, horse)
                or (
                    user["role"] == "parent"
                    and await guardian_of_minor_owner(db, user, horse, barn)
                )
            ):
                visible_ids.add(horse["id"])
    query = {"barn_id": barn, "horse_id": {"$in": sorted(visible_ids)}}
    async for row in db.facility_placements.find(query, {"_id": 0}):
        if row.get("state") in {"rejected", "withdrawn", "superseded"}:
            continue
        loc = row.get("location_id") or ""
        basis = row.get("replaces")
        if basis and row.get("state") == "pending":
            current = await db.facility_placements.find_one(
                {
                    "_id": basis["placement_id"],
                    "barn_id": barn,
                    "revision": basis["revision"],
                    "state": "approved",
                },
                {"_id": 1},
            )
            if not current:
                invalid.add(loc)
                continue
        try:
            value = _placement(row)
            proof = row.get("approval") or {}
            signed = _placement(proof["placement"]) if proof.get("actor_id") else None
            groups[loc].append(PlacementRead(value, row["state"], signed))
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid.add(loc)
            continue
        if editable:
            entries.append(
                {
                    key: row[key]
                    for key in (
                        "placement_id",
                        "revision",
                        "location_id",
                        "horse_id",
                        "start",
                        "end",
                        "state",
                    )
                }
            )
    now = datetime.now(timezone.utc)
    loc_ids = set(groups) | invalid
    places_query = {"barn_id": barn}
    if not editable:
        places_query["id"] = {"$in": sorted(loc_ids)}
    names = {
        place["id"]: place.get("name", place["id"])
        async for place in db.facility_locations.find(
            places_query, {"id": 1, "name": 1}
        )
    }
    totals = []
    for loc in sorted(loc_ids):
        counts = count_planned_occupancy(
            groups[loc],
            at=now,
            barn_id=barn,
            location_id=loc,
            visible_horse_ids=visible_ids,
            source_complete=loc not in invalid and loc in names,
        )
        totals.append(
            {
                "location_id": loc,
                "location": names.get(loc, "Unavailable location"),
                **asdict(counts),
            }
        )
    from core import facility_movement_occupancy

    out = {
        "actual": await facility_movement_occupancy.read(
            db, user, barn, visible_ids, now
        ),
        "at": now.isoformat(),
        "locations": totals,
        "legacy_unverified": legacy_present,
    }
    if editable:
        horses = [
            {"id": h["id"], "name": h.get("name") or h["id"]}
            async for h in db.horses.find(
                {"barn_id": barn, "id": {"$in": sorted(visible_ids)}},
                {"id": 1, "name": 1},
            )
        ]
        out.update(
            placements=entries,
            horses=horses,
            places=[{"id": k, "name": v} for k, v in names.items()],
        )
    return out
