"""Who may log a training session on a horse (founder item 19d, 11 Nov 2026), behind
``TRAINING_FEATURES=session_logging_restricted`` (off by default; the founder turns it on).

Founder 19d: "Trainer's may log sessions for horses of which they have been named, primary (lead) trainer, secondary
(or specialty trainer)". The lead's rulings of 11 Nov 2026 (plan training-19d-session-logging-plan-2026-11-11):

* (a) the horse's named trainer (``horses.trainer_id``, or the older ``trainer_user_id``), or the trainer of an
  accepted training enrollment of the horse covering the session's day. This counts for logging only: Facilities'
  C72 rule that the plain assignment gives no care authority stands for everything else (Q4).
* (b) a temporary specialty or clinic grant (core/training_secondary_grants) whose dates cover the session's day and
  that is in force (Q5: a one-off grant ends at its last session or its window, whichever is first).
* cover: while a lesson cover stands (core/barn_grants), the covering trainer may log on the horses the trainer they
  cover may log on (Q7). A trainer who delegated ``training:write`` (founder row 19) counts the same way for their
  delegate. A covered or delegating trainer's own grounds are read as they stand; their cover or delegations add
  nothing for someone else.

Management (admin, barn manager) keeps logging and names the session's trainer as today. Substituting a session is not
logging one, so it stays unrestricted. Sessions already logged are never touched. With the switch off nothing here runs.

The founder's third ground (profiles made from a trainer's invitation) and the facility's own per-horse list wait on
founder questions Q1 and Q2.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException

MANAGEMENT = frozenset({"admin", "barn_manager"})
NOT_YOURS = "You can log sessions only for horses you train here."


def enabled() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.SESSION_LOGGING_RESTRICTED)


def restricts(user: Optional[Dict[str, Any]]) -> bool:
    """The switch is on and this caller isn't barn management."""
    from core import barn_scope
    return enabled() and barn_scope.role_of(user) not in MANAGEMENT


# ---------------------------------------------------------------- the grounds

async def _named(db, barn_id: str, trainer_id: str) -> Set[str]:
    from core.leasee_grants import TRAINER_FIELDS
    rows = await db.horses.find({"barn_id": barn_id, "archived_at": {"$exists": False},
                                 "$or": [{f: trainer_id} for f in TRAINER_FIELDS]}, {"_id": 0, "id": 1}).to_list(None)
    return {r["id"] for r in rows if r.get("id")}


async def _led(db, barn_id: str, trainer_id: str, day: str) -> Set[str]:
    """Horses in an accepted enrollment with this trainer covering ``day`` (one ended early runs to its end date)."""
    from core import training_programs as tp
    rows = await db[tp.ENROLLMENTS].find(
        {"barn_id": barn_id, "trainer_user_id": trainer_id, "effective_from": {"$lte": day},
         "$and": [{"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
                  {"$or": [{"effective_to": None}, {"effective_to": {"$gte": day}}]}]},
        {"_id": 0, "horse_id": 1}).to_list(None)
    return {r["horse_id"] for r in rows if r.get("horse_id")}


async def _granted(db, barn_id: str, trainer_id: str, day: str, today: str) -> Set[str]:
    """Horses this trainer holds a specialty or clinic grant on, in force, whose dates cover ``day``."""
    from core import training_secondary_grants as secondary
    if not secondary.enabled():
        return set()
    rows = await db[secondary.GRANTS].find({"barn_id": barn_id, "trainer_user_id": trainer_id, "state": secondary.ACTIVE},
                                           {"_id": 0}).to_list(None)
    rows = [r for r in rows if r.get("date_from") and r["date_from"] <= day and (not r.get("date_to") or day <= r["date_to"])]
    horses = {h["id"]: h for h in await db.horses.find(
        {"barn_id": barn_id, "id": {"$in": sorted({r["horse_id"] for r in rows})}}, {"_id": 0}).to_list(None)}
    out: Set[str] = set()
    for row in rows:
        horse = horses.get(row.get("horse_id"))
        if horse and row["horse_id"] not in out and await secondary._in_force(db, row, horse, today):
            out.add(row["horse_id"])
    return out


async def _own_grounds(db, barn_id: str, trainer_id: str, day: str, today: str) -> Set[str]:
    return (await _named(db, barn_id, trainer_id)) | (await _led(db, barn_id, trainer_id, day)) | (
        await _granted(db, barn_id, trainer_id, day, today))


async def _whose(db, user: Dict[str, Any]) -> List[str]:
    """The trainers whose grounds this caller logs on: their own (a trainer), those whose cover they hold, and those who
    delegated training:write to them."""
    from core import barn_grants, barn_scope
    from core import training_programs as tp
    whose = {user["id"]} if barn_scope.role_of(user) == "trainer" and user.get("id") else set()
    whose |= set(await barn_grants.cover_grantor_ids(db, user))
    whose |= await tp._delegated_trainers(db, user)
    return sorted(whose)


async def loggable(db, user: Dict[str, Any], barn_id: str, day: str, today: str) -> Optional[Set[str]]:
    """The horse ids this caller may log a session on for ``day``; None when nothing restricts them."""
    if not restricts(user):
        return None
    out: Set[str] = set()
    for trainer_id in await _whose(db, user):
        out |= await _own_grounds(db, barn_id, trainer_id, day, today)
    return out


# ---------------------------------------------------------------- days and refusals

async def _zone(db, barn_id: str):
    from core import barn_clock
    from core import training_programs as tp
    return barn_clock.zone_for(((await tp._barn_doc(db, barn_id)) or {}).get("timezone"))


async def session_day(db, barn_id: str, value: Any, today: str) -> str:
    """The barn-local day a session's ``date`` falls on, or today when it can't be read."""
    from core import training_secondary_grants as secondary
    return secondary._session_day(value, await _zone(db, barn_id)) or today


async def barn_today(db, barn_id: str) -> str:
    from core import training_programs as tp
    return await tp._today(db, barn_id)


async def ask_whom(db, horse: Dict[str, Any], day: str) -> str:
    """The refusal, naming who can add the caller: the horse's lead trainers that day, then barn management."""
    from core import training_secondary_grants as secondary
    leads = sorted(await secondary.lead_trainers(db, horse, day))
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": leads}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1})
             .to_list(len(leads) or 1)}
    names = [(users.get(i) or {}).get("full_name") or (users.get(i) or {}).get("name") for i in leads]
    names = [n for n in names if n]
    if not names:
        return f"{NOT_YOURS} Ask barn management to add you."
    return f"{NOT_YOURS} Ask {' or '.join(names)} or barn management to add you."


async def require_may_log(db, user: Dict[str, Any], horse: Dict[str, Any], date_value: Any) -> None:
    """POST /training's check: refused (403) when the switch is on and no ground holds for this horse that day."""
    if not restricts(user):
        return
    barn_id = horse["barn_id"]
    today = await barn_today(db, barn_id)
    day = await session_day(db, barn_id, date_value, today)
    if horse["id"] not in await loggable(db, user, barn_id, day, today):
        raise HTTPException(403, await ask_whom(db, horse, day))


async def refusals_for(db, user: Dict[str, Any], barn_id: str, pairs: Iterable[tuple]) -> Dict[tuple, str]:
    """For an import: {(horse, day): refusal} for each (horse document, YYYY-MM-DD) the caller may not log on.
    Empty when nothing restricts them."""
    if not restricts(user):
        return {}
    today = await barn_today(db, barn_id)
    by_day: Dict[str, Set[str]] = {}
    out: Dict[tuple, str] = {}
    for horse, day in pairs:
        if day not in by_day:
            by_day[day] = await loggable(db, user, barn_id, day, today)
        if horse["id"] not in by_day[day]:
            out[(horse["id"], day)] = await ask_whom(db, horse, day)
    return out
