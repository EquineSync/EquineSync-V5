"""FF-15-R004: Select a lesson horse (founder QR-115, QR-117), behind ``TRAINING_FEATURES=lesson_horse_choice``.

* **Opt-in for each rider.** The trainer enables it for that rider and keeps that rider's approved-horse list. A list
  is the trainer's own (one per trainer and rider), so it stays within the trainer's program; enabling another rider,
  or another trainer's list, enables nothing for this one.
* **What the family sees.** The family member who may act for the rider (an adult rider, an adult's account holder or
  a minor's verified guardian; never a minor's own login) sees only the rider's current approved horses for that
  trainer, under the label ``Select a lesson horse``, and may name one on a lesson request to that trainer.
* **Never a bypass.** A horse on the list still goes through every check a booking makes when the trainer approves the
  request (safety stops, the horse's lease, overlaps, guardian agreement), and suitability stays the trainer's
  judgement. A selection is not re-approved by itself: the trainer's approval of the request is the approval.
* **Off.** With the list disabled the family names no horse and staff assign one as before; lessons already booked
  keep their horse.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.tenancy import resolve_barn_id

COLLECTION = "lesson_horse_choices"
LABEL = "Select a lesson horse"
LIST_LIMIT = 50


def _key(barn_id: str, trainer_user_id: str, rider_id: str) -> str:
    return f"{barn_id}:{trainer_user_id}:{rider_id}"


def _current(row: Optional[Dict[str, Any]]) -> bool:
    """A record still in use (routes/operations.py ``_current_participant_record``'s rule)."""
    return bool(row and not row.get("deleted_at") and not row.get("archived_at")
                and row.get("lifecycle_state") != "merged"   # FF-06-R005: a merged profile is not offered
                and str(row.get("status") or "").lower() not in {"deleted", "archived", "inactive"})


def _trainer(user: Dict[str, Any]) -> str:
    if (user.get("role") or "").strip().lower() != "trainer":
        raise HTTPException(403, "A rider's lesson horses are chosen by their trainer.")
    return user["id"]


async def _rider(db, user: Dict[str, Any], barn_id: str, rider_id: Any) -> Dict[str, Any]:
    """The trainer's rider row; a rider whose student is withheld from this trainer reads as missing."""
    from core import student_reach
    rider = await db.riders.find_one({"id": rider_id, "barn_id": barn_id}, {"_id": 0}) if isinstance(rider_id, str) else None
    return await student_reach.refuse_rider(db, user, rider if _current(rider) else None, missing="Rider not found",
                                            unread=student_reach.RIDER_UNREAD)


async def _current_horses(db, barn_id: str, trainer_user_id: str, horse_ids: List[str]) -> List[Dict[str, Any]]:
    """The barn's current horses among ``horse_ids``, in the list's order, never one whose owner removed this trainer
    (core/horse_scope: nothing reveals that such a horse exists to them, nor through their list)."""
    from core.horse_scope import with_fence
    rows = await db.horses.find(with_fence({"id": {"$in": horse_ids}, "barn_id": barn_id}, {"id": trainer_user_id}),
                                {"_id": 0}).to_list(LIST_LIMIT)
    current = {row["id"]: row for row in rows if _current(row)}
    return [{"id": hid, "name": current[hid].get("name")} for hid in horse_ids if hid in current]


async def _row(db, barn_id: str, trainer_user_id: str, rider_id: str) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"_id": _key(barn_id, trainer_user_id, rider_id)})


def _trainer_view(rider_id: str, row: Optional[Dict[str, Any]], horses: List[Dict[str, Any]]) -> Dict[str, Any]:
    # The current horses only: one archived, or whose owner removed this trainer, is not named (core/horse_scope).
    return {"rider_id": rider_id, "label": LABEL, "enabled": bool((row or {}).get("enabled")),
            "horse_ids": [horse["id"] for horse in horses], "horses": horses, "version": (row or {}).get("version", 0)}


async def trainer_read(db, user, rider_id: str) -> Dict[str, Any]:
    trainer_user_id, barn_id = _trainer(user), resolve_barn_id(user)
    rider = await _rider(db, user, barn_id, rider_id)
    row = await _row(db, barn_id, trainer_user_id, rider["id"])
    return _trainer_view(rider["id"], row, await _current_horses(db, barn_id, trainer_user_id,
                                                                list((row or {}).get("horse_ids") or [])))


async def trainer_set(db, user, rider_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Enable or disable the option for this rider and set their approved horses; ``version`` is the one read."""
    trainer_user_id, barn_id = _trainer(user), resolve_barn_id(user)
    rider = await _rider(db, user, barn_id, rider_id)
    enabled, horse_ids, version = body.get("enabled"), body.get("horse_ids"), body.get("version")
    if type(enabled) is not bool:
        raise HTTPException(422, "enabled must be true or false.")
    if not isinstance(horse_ids, list) or not all(isinstance(h, str) and h for h in horse_ids) or len(horse_ids) > LIST_LIMIT:
        raise HTTPException(422, f"horse_ids must be a list of up to {LIST_LIMIT} horse ids.")
    if type(version) is not int or version < 0:
        raise HTTPException(422, "version must be the version you read.")
    horse_ids = list(dict.fromkeys(horse_ids))
    horses = await _current_horses(db, barn_id, trainer_user_id, horse_ids)
    if len(horses) != len(horse_ids):
        raise HTTPException(422, "Every approved horse must be a current horse in this barn.")
    from pymongo.errors import DuplicateKeyError
    from core import training_events as te
    sets = {"barn_id": barn_id, "trainer_user_id": trainer_user_id, "rider_id": rider["id"], "enabled": enabled,
            "horse_ids": horse_ids, "version": version + 1, "updated_at": te._now(), "updated_by_user_id": user["id"]}
    key = _key(barn_id, trainer_user_id, rider["id"])
    try:
        if version == 0:
            await db[COLLECTION].insert_one({"_id": key, **sets})
            changed = True
        else:
            changed = (await db[COLLECTION].update_one({"_id": key, "version": version}, {"$set": sets})).matched_count == 1
    except DuplicateKeyError:
        changed = False
    if not changed:
        raise te._changed("version_changed", "This rider's lesson horses changed. Review them again.")
    return _trainer_view(rider["id"], sets, horses)


async def family_read(db, user, rider_id: Any, trainer_user_id: Any, opening_id: Any = None) -> Dict[str, Any]:
    """The rider's current approved horses for this trainer, for the family member who may ask for the rider.

    The trainer is named by their id, or by an opening the rider may ask for (``opening_id``), as Find a lesson time
    gives a family a time and the trainer's name, never the trainer's id. By opening, the reply names the opening and
    not the trainer, and an opening the rider could not ask for is not found, as when asking for it."""
    from core import lesson_booking_requests as lbr
    rider = await lbr._asker(db, user, rider_id)
    barn_id = resolve_barn_id(user)
    if (trainer_user_id is None) == (opening_id is None):
        raise HTTPException(422, "Name the trainer one way: trainer_user_id or opening_id.")
    if opening_id is not None:
        from core import lesson_openings as lo
        opening = await lo._opening(db, user, opening_id)
        trainer = await lo.current_trainer(db, barn_id, opening["trainer_user_id"])
        if opening["status"] != "active" or not lo._includes(opening.get("audience") or {}, rider["id"]) or not lo._active_person(trainer):
            raise HTTPException(404, "Opening not found")  # as asking for it: a departed trainer's openings are gone
        trainer_user_id, named = opening["trainer_user_id"], {"opening_id": opening["id"]}
    elif not isinstance(trainer_user_id, str) or not trainer_user_id:
        raise HTTPException(422, "trainer_user_id is required.")
    else:
        named = {"trainer_user_id": trainer_user_id}
    row = await _row(db, barn_id, trainer_user_id, rider["id"])
    if not (row or {}).get("enabled"):
        return {"rider_id": rider["id"], **named, "label": LABEL, "enabled": False, "horses": []}
    return {"rider_id": rider["id"], **named, "label": LABEL, "enabled": True,
            "horses": await _current_horses(db, barn_id, trainer_user_id, list(row.get("horse_ids") or []))}


async def requested_horse(db, barn_id: str, rider_id: str, trainer_user_id: str, horse_id: Any) -> Dict[str, Any]:
    """The horse a family names on a request: on the rider's current approved list for that trainer, else 409
    ``horse_not_approved``."""
    from core import training_events as te
    row = await _row(db, barn_id, trainer_user_id, rider_id) if isinstance(horse_id, str) and horse_id else None
    if not (row or {}).get("enabled") or horse_id not in (row.get("horse_ids") or []):
        raise te._changed("horse_not_approved", "That horse is not one of this rider's lesson horses with this trainer.")
    horses = await _current_horses(db, barn_id, trainer_user_id, [horse_id])
    if not horses:
        raise te._changed("horse_not_approved", "That horse is not one of this rider's lesson horses with this trainer.")
    return horses[0]
