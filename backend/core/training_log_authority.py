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
* (c) founder 3b-1 (15 Nov 2026, "an owner account"): a trainer logs on the horses owned by an owner account made from
  that trainer's invitation to this barn: an accepted ``invites`` row the trainer sent, for the horse_owner role, that
  made a new account (not an existing one accepting it), while that invitation's membership here is active. It ends
  when the horse is no longer that owner's (a transfer), and when the owner holds an individual Horse Owner account
  (``individual_owner``), the nearest the code has to the founder's "made an independent horse owner profile". Like
  (a), it passes on through cover and delegation.
* Founder 3b-2 (15 Nov 2026, "replace"): at a boarding-and-training barn (``barns.runs_boarding_and_training``), the
  facility's per-horse list (``training_log_trainers``, set by the barn's owner or managers) replaces (a) and (c): a
  trainer stands on the horses whose list names them, and passes that on through cover and delegation as above.
  Specialty and clinic grants still count. A refusal there sends the trainer to barn management, who keep the list.
  Nothing sets that mark yet: founder 3b-3 chose a sign-up type of its own, which is not built.

Management (admin, barn manager) keeps logging and names the session's trainer as today. Substituting a session is not
logging one, so it stays unrestricted. Sessions already logged are never touched. With the switch off nothing here runs.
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


LOG_TRAINERS = "training_log_trainers"          # founder 3b-2: per horse, the trainers the facility lets log sessions
BARN_MARK = "runs_boarding_and_training"         # founder 3b-3's sign-up type will set it; nothing does yet
MAX_LISTED = 50


async def boarding_and_training(db, barn_id: Optional[str]) -> bool:
    """Founder 3b-2: does this barn run boarding and training as one business? Only a stored True counts."""
    from core import training_programs as tp
    try:
        barn = await tp._barn_doc(db, barn_id) or {}
    except Exception:
        raise HTTPException(503, {"code": "barn_unavailable",
                                  "message": "The barn's settings can't be read right now. Try again in a moment."}) from None
    return barn.get(BARN_MARK) is True


def _unfenced(trainer_ids: Iterable[str], horse: Dict[str, Any]) -> bool:
    """One of these trainers stands on the horse: the owner hasn't removed them from it (the owner rule, as below)."""
    from core import horse_ledger_grants as hlg
    return any(not hlg.is_removed_custodian({"id": t}, horse) for t in trainer_ids)


async def _listed(db, barn_id: str, trainer_ids: List[str]) -> Set[str]:
    """Founder 3b-2: the horses here whose facility list names one of these trainers."""
    from core import horse_ledger_grants as hlg
    wanted = set(trainer_ids)
    rows = await db[LOG_TRAINERS].find({"barn_id": barn_id, "trainer_user_ids": {"$in": trainer_ids}},
                                       {"_id": 0, "horse_id": 1, "trainer_user_ids": 1}).to_list(None)
    on = {r["horse_id"]: wanted & set(r.get("trainer_user_ids") or []) for r in rows if r.get("horse_id")}
    horses = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(on)}},
                                  {"_id": 0, "id": 1, **hlg.FENCE_FIELDS}).to_list(None)
    return {h["id"] for h in horses if _unfenced(on[h["id"]], h)}


async def _invited_owners_horses(db, barn_id: str, trainer_ids: List[str]) -> Set[str]:
    """Founder 3b-1: the horses here owned by an owner account made from one of these trainers' invitations, while
    that invitation's membership is active and the owner holds no individual Horse Owner account."""
    from core import horse_ledger_grants as hlg
    from core.account_memberships import ACCOUNT_TYPE_INDIVIDUAL_OWNER, MEMBERSHIP_COLLECTION, MEMBERSHIP_STATUS_ACTIVE
    from core.leasee_grants import owner_clause
    invites = await db.invites.find(
        {"barn_id": barn_id, "invited_by_id": {"$in": trainer_ids}, "role": "horse_owner", "status": "accepted",
         "accepted_existing_user": False},
        {"_id": 0, "id": 1, "invited_by_id": 1, "accepted_user_id": 1}).to_list(None)
    invites = [i for i in invites if i.get("id") and i.get("accepted_user_id")]
    if not invites:
        return set()
    owner_ids = sorted({i["accepted_user_id"] for i in invites})
    rows = await db[MEMBERSHIP_COLLECTION].find({"user_id": {"$in": owner_ids}},
                                                {"_id": 0, "user_id": 1, "invite_id": 1, "barn_id": 1,
                                                 "account_type": 1, "membership_status": 1}).to_list(None)
    independent = {r["user_id"] for r in rows if r.get("account_type") == ACCOUNT_TYPE_INDIVIDUAL_OWNER}
    standing = {(r["user_id"], r["invite_id"]) for r in rows if r.get("invite_id") and r.get("barn_id") == barn_id
                and r.get("membership_status") == MEMBERSHIP_STATUS_ACTIVE}
    inviters: Dict[str, Set[str]] = {}   # owner id: the trainers whose invitation made that account
    for i in invites:
        if i["accepted_user_id"] not in independent and (i["accepted_user_id"], i["id"]) in standing:
            inviters.setdefault(i["accepted_user_id"], set()).add(i["invited_by_id"])
    if not inviters:
        return set()
    out: Set[str] = set()
    for horse in await db.horses.find({"barn_id": barn_id, "$or": [owner_clause(o) for o in sorted(inviters)]},
                                      {"_id": 0, "id": 1, **hlg.FENCE_FIELDS}).to_list(None):
        by = set().union(*(t for o, t in inviters.items() if hlg.is_owner_of({"id": o}, horse)))
        if horse.get("id") and _unfenced(by, horse):
            out.add(horse["id"])
    return out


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
    held: List[Tuple[str, str, str, Optional[str]]] = []   # (trainer, horse, first day, last day or None)
    if await boarding_and_training(db, barn_id):
        named = await _listed(db, barn_id, trainer_ids)     # 3b-2: the facility's list replaces (a) and (c)
    else:
        # A trainer the horse's owner removed from it stands on nothing there, whoever logs for them. Judged by the
        # owner rule (is_removed_custodian: the fence never reaches one of the horse's owners).
        for row in await db.horses.find({"barn_id": barn_id, "$or": [{f: {"$in": trainer_ids}} for f in TRAINER_FIELDS]},
                                        {"_id": 0, "id": 1, **hlg.FENCE_FIELDS, **{f: 1 for f in TRAINER_FIELDS}}).to_list(None):
            if row.get("id") and any(row.get(f) in wanted and not hlg.is_removed_custodian({"id": row.get(f)}, row)
                                     for f in TRAINER_FIELDS):
                named.add(row["id"])
        named |= await _invited_owners_horses(db, barn_id, trainer_ids)   # (c), founder 3b-1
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
    if await boarding_and_training(db, barn_id):   # 3b-2: barn management keeps the list, so only they can add anyone
        return {pair: f"{NOT_YOURS} Ask barn management to add you." for pair in pairs}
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


# ---------------------------------------------------------------- founder 3b-2: the facility's per-horse list

LIST_READ_REFUSED = "Only barn management and the horse's owner can see who may log sessions on it."
LIST_WRITE_REFUSED = "Only the barn's owner or managers can choose who logs sessions on a horse."
NOT_MARKED = {"code": "not_boarding_and_training",
              "message": "Only a barn that runs boarding and training as one business chooses who logs sessions on each horse."}
BAD_LIST = f"Choose up to {MAX_LISTED} trainers, as a list of their ids."
NOT_A_TRAINER = "Choose only current trainers at this barn."
REMOVED_TRAINER = "A trainer this horse's owner removed from it can't be chosen."


async def _horse(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    from core import training_programs as tp
    return await tp._horse(db, user, horse_id)


async def _owner_side(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    from core import leasee_grants
    from core import training_programs as tp
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    return tp._is_owner(user, horse) or (person_is_current(user) and await leasee_grants.reads_as_owner(db, user, horse))


async def _view(db, horse: Dict[str, Any], row: Optional[Dict[str, Any]], marked: bool) -> Dict[str, Any]:
    ids = sorted((row or {}).get("trainer_user_ids") or [])
    users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(None) if ids else []
    names = {u["id"]: u.get("full_name") or u.get("name") for u in users}
    return {"horse_id": horse["id"], "applies": marked, "trainer_user_ids": ids,
            "trainers": [{"id": i, "name": names.get(i)} for i in ids],
            "updated_at": (row or {}).get("updated_at"), "updated_by_user_id": (row or {}).get("updated_by_user_id")}


async def log_trainers(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    """The horse's list. ``applies``: the barn runs boarding and training, so the list decides who logs."""
    from core import barn_scope
    horse = await _horse(db, user, horse_id)
    if not (barn_scope.is_barn_management(user) or await _owner_side(db, user, horse)):
        raise HTTPException(403, LIST_READ_REFUSED)
    row = await db[LOG_TRAINERS].find_one({"barn_id": horse["barn_id"], "horse_id": horse["id"]}, {"_id": 0})
    return await _view(db, horse, row, await boarding_and_training(db, horse["barn_id"]))


async def ensure_indexes(db) -> None:
    await db[LOG_TRAINERS].create_index([("barn_id", 1), ("horse_id", 1)], unique=True, name="training_log_trainers_one")


async def set_log_trainers(db, user: Dict[str, Any], horse_id: Any, body: Any) -> Tuple[Dict[str, Any], Optional[List[str]]]:
    """Replace the horse's list. Returns (the view, the list before), the list before None when nothing changed."""
    import uuid
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    from core import barn_scope
    from core import horse_ledger_grants as hlg
    from core.barn_members import members  # call time: harnesses stub core modules
    horse = await _horse(db, user, horse_id)
    if not barn_scope.is_barn_management(user):
        raise HTTPException(403, LIST_WRITE_REFUSED)
    if not await boarding_and_training(db, horse["barn_id"]):
        raise HTTPException(409, NOT_MARKED)
    ids = body.get("trainer_user_ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or len(ids) > MAX_LISTED or not all(isinstance(i, str) and i.strip() for i in ids):
        raise HTTPException(422, BAD_LIST)
    ids = sorted({i.strip() for i in ids})
    if ids and set(await members(db, horse["barn_id"], {"trainer"}, only=ids)) != set(ids):
        raise HTTPException(422, NOT_A_TRAINER)
    if any(hlg.is_removed_custodian({"id": i}, horse) for i in ids):
        raise HTTPException(422, REMOVED_TRAINER)
    key = {"barn_id": horse["barn_id"], "horse_id": horse["id"]}
    await ensure_indexes(db)
    # Written only where it differs, and "before" is what this write replaced (read by the write itself), so two
    # managers at once each audit the list they actually changed, and a write that changes nothing is no write.
    differs = {**key, "trainer_user_ids": {"$ne": ids}}
    update = {"$set": {"trainer_user_ids": ids, "updated_at": datetime.now(timezone.utc).isoformat(),
                       "updated_by_user_id": user.get("id")}}
    replaced = await db[LOG_TRAINERS].find_one_and_update(differs, update, projection={"_id": 0},
                                                          return_document=ReturnDocument.BEFORE)
    if replaced is None and ids:
        if not await db[LOG_TRAINERS].find_one(key, {"_id": 1}):
            try:   # the horse's first list
                await db[LOG_TRAINERS].insert_one({"id": f"tlt_{uuid.uuid4().hex}", **key, **update["$set"]})
                replaced = {"trainer_user_ids": []}
            except DuplicateKeyError:
                pass
        if replaced is None:   # a row stands, perhaps another manager's first list just now: replace it unless equal
            replaced = await db[LOG_TRAINERS].find_one_and_update(differs, update, projection={"_id": 0},
                                                                  return_document=ReturnDocument.BEFORE)
    # The view (and so the audit) is this write's own list, never one another manager wrote after it.
    row = update["$set"] if replaced is not None else await db[LOG_TRAINERS].find_one(key, {"_id": 0})
    before = None if replaced is None else sorted(replaced.get("trainer_user_ids") or [])
    return await _view(db, horse, row, True), before
