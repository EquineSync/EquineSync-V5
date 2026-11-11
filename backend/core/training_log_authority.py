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
  cover may log on (Q7). A trainer who delegated ``training:write`` (founder row 19; core/delegation) counts the same
  way for their delegate, a trainer or not. A covered or delegating trainer's named and lead grounds pass on; their
  grants don't (a grant is its trainer's own, each session under it counted as they log it), and their cover or
  delegations don't chain. A delegate naming the session's trainer names one they act for.
* An import counts no grant, for the same reason: it logs many sessions at once, uncounted.

Management (admin, barn manager) keeps logging and names the session's trainer as today. Substituting a session is not
logging one, so it stays unrestricted. Sessions already logged are never touched. With the switch off nothing here runs.

The founder's third ground (profiles made from a trainer's invitation) and the facility's own per-horse list wait on
founder questions Q1 and Q2.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from fastapi import HTTPException

MANAGEMENT = frozenset({"admin", "barn_manager"})
NOT_YOURS = "You can log sessions only for horses you train here."
BAD_DATE = "The session's date must be a real date (YYYY-MM-DD)."


def enabled() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.SESSION_LOGGING_RESTRICTED)


def restricts(user: Optional[Dict[str, Any]]) -> bool:
    """The switch is on and this caller isn't barn management."""
    from core import barn_scope
    return enabled() and barn_scope.role_of(user) not in MANAGEMENT


# ---------------------------------------------------------------- whose grounds

async def _delegators(db, user: Dict[str, Any]) -> Set[str]:
    """Current trainers here who delegated training:write to this caller, now (core/delegation's rule: active, inside
    its window, a delegator still current; suspended pauses it). Read without training_programs' short-cut for callers
    whose role holds training:write already: a trainer covering a colleague's leave is delegated to as anyone is."""
    from core.barn_members import members  # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    now = datetime.now(timezone.utc).isoformat()   # as core/delegation stamps and compares its windows
    barn_id = resolve_barn_id(user)
    try:
        rows = await db.delegations.find({"to_user_id": user.get("id"), "barn_id": barn_id, "status": "active",
                                          "capabilities": "training:write", "starts_at": {"$lte": now}, "ends_at": {"$gt": now}},
                                         {"_id": 0, "from_user_id": 1}).to_list(50)
        ids = sorted({r["from_user_id"] for r in rows if r.get("from_user_id") and r["from_user_id"] != user.get("id")})
        return set(await members(db, barn_id, {"trainer"}, only=ids)) if ids else set()
    except Exception:  # a store that cannot answer delegates nothing
        return set()


async def _whose(db, user: Dict[str, Any]) -> Tuple[Optional[str], List[str]]:
    """(the caller themselves if a trainer, the trainers whose cover they hold or who delegated training:write to them).
    The others pass on only their named and lead grounds: a specialty or clinic grant is the trainer's own, and each
    session under it is counted when they log it (core/training_secondary_grants.mark_session)."""
    from core import barn_grants, barn_scope
    own = user["id"] if barn_scope.role_of(user) == "trainer" and user.get("id") else None
    others = set(await barn_grants.cover_grantor_ids(db, user)) | await _delegators(db, user)
    others.discard(own)
    return own, sorted(others)


# ---------------------------------------------------------------- the grounds, read once and judged per day

class Grounds:
    """What these trainers stand on at this barn, read in three queries; days are judged in memory."""

    def __init__(self, named: Set[str], spans: List[Tuple[str, str, Optional[str]]]):
        self.named = named
        self.spans = spans   # (horse, first day, last day or None): enrollments and grants in force

    def on(self, day: str) -> Set[str]:
        return self.named | {h for h, first, last in self.spans if first <= day and (not last or day <= last)}

    def __or__(self, other: "Grounds") -> "Grounds":
        return Grounds(self.named | other.named, self.spans + other.spans)


async def grounds(db, barn_id: str, trainer_ids: List[str], today: str, *, grants: bool = True) -> Grounds:
    """``grants``: count specialty or clinic grants (only for a trainer's own sessions, logged one at a time)."""
    from core import training_programs as tp
    from core import training_secondary_grants as secondary
    from core.leasee_grants import TRAINER_FIELDS
    from core import horse_ledger_grants as hlg
    if not trainer_ids:
        return Grounds(set(), [])
    wanted = set(trainer_ids)
    named: Set[str] = set()
    # A trainer the horse's owner removed from it stands on nothing there, whoever logs for them. Judged by the owner
    # rule (is_removed_custodian: the fence never reaches one of the horse's owners).
    for row in await db.horses.find({"barn_id": barn_id, "$or": [{f: {"$in": trainer_ids}} for f in TRAINER_FIELDS]},
                                    {"_id": 0, "id": 1, **hlg.FENCE_FIELDS, **{f: 1 for f in TRAINER_FIELDS}}).to_list(None):
        if row.get("id") and any(row.get(f) in wanted and not hlg.is_removed_custodian({"id": row.get(f)}, row)
                                 for f in TRAINER_FIELDS):
            named.add(row["id"])
    held: List[Tuple[str, str, str, Optional[str]]] = []   # (trainer, horse, first day, last day or None)
    # (a) an accepted enrollment, or one ended after it was accepted, which runs to its end date.
    for row in await db[tp.ENROLLMENTS].find(
            {"barn_id": barn_id, "trainer_user_id": {"$in": trainer_ids},
             "$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
            {"_id": 0, "trainer_user_id": 1, "horse_id": 1, "effective_from": 1, "effective_to": 1}).to_list(None):
        if row.get("horse_id") and row.get("effective_from"):
            held.append((row["trainer_user_id"], row["horse_id"], row["effective_from"], row.get("effective_to")))
    # (b) a specialty or clinic grant in force, over its dates.
    if grants and secondary.enabled():
        rows = await db[secondary.GRANTS].find({"barn_id": barn_id, "trainer_user_id": {"$in": trainer_ids},
                                                "state": secondary.ACTIVE}, {"_id": 0}).to_list(None)
        horses = {h["id"]: h for h in await db.horses.find(
            {"barn_id": barn_id, "id": {"$in": sorted({r["horse_id"] for r in rows})}}, {"_id": 0}).to_list(None)}
        for row in rows:
            horse = horses.get(row.get("horse_id"))
            if horse and row.get("date_from") and await secondary._in_force(db, row, horse, today):
                held.append((row["trainer_user_id"], row["horse_id"], row["date_from"], row.get("date_to")))
    fences = {h["id"]: h for h in await db.horses.find(
        {"barn_id": barn_id, "id": {"$in": sorted({horse for _, horse, _, _ in held})}},
        {"_id": 0, "id": 1, **hlg.FENCE_FIELDS}).to_list(None)}
    spans = [(horse, first, last) for trainer, horse, first, last in held
             if not hlg.is_removed_custodian({"id": trainer}, fences.get(horse, {}))]
    return Grounds(named, spans)


async def _held(db, user: Dict[str, Any], barn_id: str, today: str, *, grants: bool) -> Grounds:
    own, others = await _whose(db, user)
    held = await grounds(db, barn_id, [own] if own else [], today, grants=grants)
    return held | await grounds(db, barn_id, others, today, grants=False)


async def loggable(db, user: Dict[str, Any], barn_id: str, day: str, today: str) -> Optional[Set[str]]:
    """The horse ids this caller may log a session on, one at a time, for ``day``; None when nothing restricts them."""
    if not restricts(user):
        return None
    return (await _held(db, user, barn_id, today, grants=True)).on(day)


# ---------------------------------------------------------------- days and refusals

def _real_day(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


async def _zone(db, barn_id: str):
    from core import barn_clock
    from core import training_programs as tp
    try:
        barn = await tp._barn_doc(db, barn_id) or {}
    except Exception:
        raise HTTPException(503, {"code": "barn_date_unavailable",
                                  "message": "The barn's date can't be read right now. Try again in a moment."}) from None
    return barn_clock.zone_for(barn.get("timezone"))


async def session_day(db, barn_id: str, value: Any, today: str, *, default_today: bool = False) -> Optional[str]:
    """The barn-local day a session's ``date`` falls on, or None when it can't be read. ``default_today``: an absent
    one is today (the loggable list); a session always gives its own."""
    from core import training_secondary_grants as secondary
    if default_today and (value is None or value == ""):
        return today
    return secondary._session_day(value, await _zone(db, barn_id))


async def barn_today(db, barn_id: str) -> str:
    from core import training_programs as tp
    return await tp._today(db, barn_id)


async def _ask(db, horse_leads: Dict[str, List[str]], names: Dict[str, str], horse_id: str) -> str:
    who = sorted({names[i] for i in horse_leads.get(horse_id, []) if names.get(i)})
    if not who:
        return f"{NOT_YOURS} Ask barn management to add you."
    return f"{NOT_YOURS} Ask {' or '.join(who)} or barn management to add you."


async def ask_whom(db, horse: Dict[str, Any], day: str) -> str:
    """The refusal, naming who can add the caller: the horse's lead trainers that day, then barn management."""
    return (await _refusals(db, horse["barn_id"], [(horse["id"], day)]))[(horse["id"], day)]


async def _refusals(db, barn_id: str, pairs: List[Tuple[str, str]]) -> Dict[Tuple[str, str], str]:
    """Each (horse, day)'s refusal, from one read of their horses' enrollments and of the leads' names."""
    from core import training_programs as tp
    from core.barn_members import members  # call time: harnesses stub core modules
    horse_ids = sorted({h for h, _ in pairs})
    rows = await db[tp.ENROLLMENTS].find(
        {"barn_id": barn_id, "horse_id": {"$in": horse_ids},
         "$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
        {"_id": 0, "horse_id": 1, "trainer_user_id": 1, "effective_from": 1, "effective_to": 1}).to_list(None)
    candidates = sorted({r["trainer_user_id"] for r in rows if r.get("trainer_user_id")})
    current = set(await members(db, barn_id, tp.TRAINER_ROLES, only=candidates)) if candidates else set()
    users = await db.users.find({"id": {"$in": sorted(current)}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(None)
    names = {u["id"]: u.get("full_name") or u.get("name") for u in users}
    from core import horse_ledger_grants as hlg
    fences = {h["id"]: h for h in await db.horses.find(
        {"barn_id": barn_id, "id": {"$in": horse_ids}}, {"_id": 0, "id": 1, **hlg.FENCE_FIELDS}).to_list(None)}
    out: Dict[Tuple[str, str], str] = {}
    for horse_id, day in pairs:
        # A lead the owner removed from the horse can't add anyone there: they aren't named (the owner rule, as above).
        leads = {horse_id: [r["trainer_user_id"] for r in rows if r.get("horse_id") == horse_id and r.get("trainer_user_id") in current
                            and not hlg.is_removed_custodian({"id": r["trainer_user_id"]}, fences.get(horse_id, {}))
                            and r.get("effective_from") and r["effective_from"] <= day
                            and (not r.get("effective_to") or day <= r["effective_to"])]}
        out[(horse_id, day)] = await _ask(db, leads, names, horse_id)
    return out


NOT_THEIRS = "You can name only a trainer you cover or act for as this session's trainer."
GRANT_FULL = ("Your specialty or clinic permission for this horse no longer covers this session. Ask its owner or lead "
              "trainer.")
GRANT_ON_FORM = "Sessions under a specialty or clinic permission are logged one at a time on the training form."


async def require_may_log(db, user: Dict[str, Any], horse: Dict[str, Any], date_value: Any,
                          trainer_id: Optional[str] = None) -> bool:
    """POST /training's check: refused (403) when the switch is on and no ground holds for this horse that day; a date
    it can't read is refused (422) rather than judged as some other day.

    A caller who isn't a trainer and names the session's trainer (a delegate) names one they act for, and the horse is
    judged on that trainer's named and lead grounds. A trainer names only themselves (operations._stamp_trainer_identity).

    True when only a grant of the caller's own lets them log it: the session must then use one of its sessions in its
    own transaction, or be refused there (GRANT_FULL), so two at once can't both pass the last one."""
    from core import barn_scope
    if not restricts(user):
        return False
    barn_id = horse["barn_id"]
    today = await barn_today(db, barn_id)
    day = await session_day(db, barn_id, date_value, today)
    if not day:
        raise HTTPException(422, BAD_DATE)
    own, others = await _whose(db, user)
    if trainer_id and barn_scope.role_of(user) != "trainer":
        if trainer_id not in others:
            raise HTTPException(403, NOT_THEIRS)
        if horse["id"] not in (await grounds(db, barn_id, [trainer_id], today, grants=False)).on(day):
            raise HTTPException(403, await ask_whom(db, horse, day))
        return False
    without_grants = await grounds(db, barn_id, [own, *others] if own else others, today, grants=False)
    if horse["id"] in without_grants.on(day):
        return False
    if own and horse["id"] in (await grounds(db, barn_id, [own], today, grants=True)).on(day):
        return True
    raise HTTPException(403, await ask_whom(db, horse, day))


async def import_rules(db, user: Dict[str, Any], barn_id: str, pairs: Iterable[tuple]) -> Dict[str, Any]:
    """For an import: {"refusals": {(horse id, day): refusal}, "may_name": {trainer id: Grounds} or None}. A refusal
    for each (horse document, YYYY-MM-DD) the caller may not log on, or whose day isn't a real date; ``may_name``, the
    trainers a caller who isn't one may name in the trainer column, each with the named and lead grounds a row naming
    them is judged on, as on the form (None: no limit). Nothing when nothing restricts them.

    A grant counts for none of it: each session under a grant is counted as it's logged on the form, which an import
    doesn't do, so a grantee's own rows say so rather than send them to ask."""
    if not restricts(user):
        return {"refusals": {}, "may_name": None}
    own, others = await _whose(db, user)
    pairs = list(pairs)
    out: Dict[tuple, str] = {}
    if pairs:
        today = await barn_today(db, barn_id)
        held = await grounds(db, barn_id, [own, *others] if own else others, today, grants=False)
        granted = await grounds(db, barn_id, [own], today, grants=True) if own else Grounds(set(), [])
        refused: List[Tuple[str, str]] = []
        for horse, day in pairs:
            if not _real_day(day):
                out[(horse["id"], day)] = BAD_DATE
            elif horse["id"] in held.on(day):
                continue
            elif horse["id"] in granted.on(day):
                out[(horse["id"], day)] = GRANT_ON_FORM
            else:
                refused.append((horse["id"], day))
        if refused:
            out.update(await _refusals(db, barn_id, refused))
    today = await barn_today(db, barn_id)
    may_name = {tid: await grounds(db, barn_id, [tid], today, grants=False) for tid in others}
    return {"refusals": out, "may_name": may_name}
