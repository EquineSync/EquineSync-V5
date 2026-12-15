"""Whether a notification still asks something of its reader (FF-29-R001).

"All / Unread / Action needed use independent read marker and domain action
state." Read is a marker on the notification alone (routes/notification_reads).
Action needed is the state of the record the notification is about, asked of
that record's own domain when the list is read: nothing is stored, a record
handled elsewhere stops needing action at once, and reading a notification
never settles it.

Each resolver answers for one event type, from the records named by the
notifications' ``event_id``, and only for this reader. A type with no resolver
is never shown as needing action (rather than guessed), and a resolver that
cannot read its records answers no. The Action needed view considers the
reader's 200 most recent tracked notifications.

Resolvers work on every notification of their type at once: each reads its
records with one ``$in`` query and at most one more for the horses it checks
ownership against, so a page costs at most two queries per tracked type
however many notifications it holds. (Care's instruction reviews also check
the reader's place in each barn their needs on the page are in: up to two more
per barn, usually one barn.)
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# (db, notifications of one type, reader) -> {notification id: needs action}
BatchResolver = Callable[[Any, List[Dict[str, Any]], Dict[str, Any]], Awaitable[Dict[str, bool]]]


def _event_ids(items: List[Dict[str, Any]]) -> List[str]:
    return sorted({str(n["event_id"]) for n in items if n.get("event_id")})


async def _horses(db, horse_ids) -> Dict[str, Dict[str, Any]]:
    ids = sorted({h for h in horse_ids if h})
    if not ids:
        return {}
    return {h["id"]: h for h in await db.horses.find({"id": {"$in": ids}}, {"_id": 0}).to_list(None)}


async def _document_requested(db, items, user) -> Dict[str, bool]:
    """An owner asked for a horse document: until the request is fulfilled,
    for a reader who still owns the horse (core/horse_documents)."""
    from core import horse_documents as docs
    ids = _event_ids(items)
    rows = {r["id"]: r for r in await db[docs.REQUESTS_COLLECTION].find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "status": 1, "horse_id": 1}).to_list(None)}
    horses = await _horses(db, [r.get("horse_id") for r in rows.values() if r.get("status") == "open"])
    out = {}
    for n in items:
        row = rows.get(n.get("event_id")) or {}
        out[n["id"]] = (row.get("status") == "open"
                        and user.get("id") in docs.owner_user_ids(horses.get(row.get("horse_id")) or {}))
    return out


async def _care_help_requested(db, items, user) -> Dict[str, bool]:
    """Someone asked for help: until someone says they are handling it or it is
    closed, for a reader it was sent to (core/care_help). "Seen" is a separate
    fact there and does not stand in for either: the first recipient's
    acknowledgement leaves it waiting for everyone it was sent to."""
    from core import care_help
    ids = _event_ids(items)
    rows = {r["id"]: r for r in await db[care_help.REQUESTS].find(
        {"_id": {"$in": ids}}, {"_id": 0}).to_list(None)}
    out = {}
    for n in items:
        row = rows.get(n.get("event_id"))
        out[n["id"]] = bool(row) and not row.get("responsibility") and not row.get("closure") and any(
            (r or {}).get("user_id") == user.get("id") for r in row.get("recipients") or [])
    return out


async def _trainer_refund_due(db, items, user) -> Dict[str, bool]:
    """Expired package credits to return as cash: until that entry is no longer
    due, for the package's trainer (core/trainer_package_expiry). An
    account-credit entry cannot be confirmed yet (routes/trainer_billing_packages),
    so it is not claimed as something the trainer can act on."""
    ids = _event_ids(items)
    entries: Dict[str, Dict[str, Any]] = {}
    async for purchase in db.trainer_package_purchases.find(
            {"refund_due.id": {"$in": ids}, "trainer_user_id": user.get("id")}, {"_id": 0, "refund_due": 1}):
        for entry in purchase.get("refund_due") or []:
            if entry.get("id") in ids:
                entries[entry["id"]] = entry
    return {n["id"]: (entries.get(n.get("event_id")) or {}).get("state") == "due"
            and (entries.get(n.get("event_id")) or {}).get("refund_form") == "cash" for n in items}


async def _break_glass_review_overdue(db, items, user) -> Dict[str, bool]:
    """An emergency access needs its review: while the review is pending, for a
    reader who still holds the operator role (core/break_glass)."""
    from core import break_glass
    if user.get("platform_role") != break_glass.OPERATOR_ROLE:
        return {n["id"]: False for n in items}
    ids = _event_ids(items)
    rows = {r["id"]: r for r in await db[break_glass.COLLECTION].find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "review_status": 1}).to_list(None)}
    return {n["id"]: (rows.get(n.get("event_id")) or {}).get("review_status") == break_glass.REVIEW_PENDING
            for n in items}


async def _provider_succession_requested(db, items, user, *, naming: bool = False) -> Dict[str, bool]:
    """A provider is handing over: one notice per horse (all share the
    succession id), so each waits while its own horse's request is pending
    and the reader can still answer it, as decide() requires: any owner, or
    a minor owner's guardian (core/provider_succession; a sale ends the request).
    An adult named on the horse answers from the rows in hand, so this stays two
    reads for them; anyone else costs reads only for the horses on their notices."""
    from core import horse_ledger_grants as hlg
    from core import provider_succession as ps
    from core.leasee_grants import is_owner_of
    ids = _event_ids(items)
    named = sorted({h for n in items for h in n.get("subject_horse_ids") or [] if h})
    everything = any(not n.get("subject_horse_ids") for n in items)   # an older notice names no horse
    # Uncapped: a reader can have more of a handover's horses than notifications. The horses narrow the read because
    # every owner's rows share the handover's id, and this runs on each poll of the bell.
    query = {"succession_id": {"$in": ids}, "status": {"$in": [ps.PENDING, ps.ACCEPTING]},
             **({} if everything else {"horse_id": {"$in": named}})}
    rows = await db[ps.REQUESTS].find(query, {"_id": 0, "note": 0}).to_list(None)
    pending = [r for r in rows if ps.request_status(r) == ps.PENDING]
    horses = await _horses(db, [r.get("horse_id") for r in pending])
    owned = []
    for r in pending:
        horse = horses.get(r.get("horse_id"))
        if not horse or user.get("id") in (r.get("later_by") or []):   # "later" stops asking this reader
            continue
        if naming and not ps.naming_enabled():   # asking for a name only while naming is on (no reads: the page and
            continue                             # the provider's panel close a request with nothing left to hand over)
        asked = {"id": r.get("owner_user_id")}
        if is_owner_of(asked, horse) and is_owner_of(user, horse) and not user.get("minor_status") and not user.get("student_profile_id"):
            if user.get("id") != r.get("successor_user_id"):
                owned.append(r)
        elif await hlg.owns_in_own_right(db, asked, horse) and not await ps.answers_for(db, user, r, horse):
            owned.append(r)
    out = {}
    for n in items:
        mine = [r for r in owned if r.get("succession_id") == n.get("event_id")]
        subject = {h for h in n.get("subject_horse_ids") or [] if h}
        out[n["id"]] = any(not subject or r.get("horse_id") in subject for r in mine)
    return out


async def _delegation_offered(db, items, user) -> Dict[str, bool]:
    """A delegation was offered to the reader: while it waits for their answer, which only they can give (core/delegation,
    FF-04-R004 PR 2), so a guardian's copy never waits. One read."""
    from core import delegation
    waiting = await delegation.awaiting_answer(db, _event_ids(items), user.get("id"))
    return {n["id"]: n.get("event_id") in waiting for n in items}


INSTRUCTION_REVIEW_NEEDED = "care_instruction_review.review_needed"


async def _instruction_review(db, items, user) -> Dict[str, bool]:
    """A care instruction changed (FF-08-R005): the review notice waits while the reader's own need for that change
    is open (core/care_instruction_reviews). One reviewed, one superseded by a newer version (whose own notice then
    waits) and one closed because they no longer work the horse all answer no, and so does a guardian's copy, which
    has nothing for the guardian to do. Management's urgent-change notice is information only and isn't tracked: a
    manager who works the horse is sent their own review notice.

    Care closes some needs only when that barn's list is next read, so a stored ``open`` also has to be one the reader
    can still review: they are current staff of the need's barn (as Care asks people, ``_current_people``), whichever
    barn they are in now, since the bell opens a notice by switching into its barn; the horse is still in that barn,
    in the stay the need was opened in (as ``_close_earlier_stay`` closes them); and its owner hasn't removed the
    reader from it. A need whose worker has merely come off the horse's work still waits until Care's next read of
    the horse closes it, which opening the review page does. Only while Care's reviews are on: with them off there is
    no page to review on. Reads: the needs, their horses, and the reader's place in each barn they are in; Care's
    records are only read."""
    from core import care_instruction_reviews as cir
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    if not cir.enabled():
        return {n["id"]: False for n in items}
    uid = user.get("id")
    rows = await db[cir.REVIEWS].find(
        {"change_id": {"$in": _event_ids(items)}, "worker_id": uid, "status": cir.OPEN},
        {"_id": 0, "change_id": 1, "horse_id": 1, "barn_id": 1, "opened_at": 1}).to_list(None)
    horses = await _horses(db, [r.get("horse_id") for r in rows])
    staff_in = set()
    for barn_id in sorted({r.get("barn_id") for r in rows if isinstance(r.get("barn_id"), str) and r.get("barn_id")}):
        if await cir._current_people(db, barn_id, [uid], STAFF_ASSIGNMENT_TARGET_ROLES):
            staff_in.add(barn_id)

    def reviewable(row) -> bool:
        horse, barn_id = horses.get(row.get("horse_id")), row.get("barn_id")
        if barn_id not in staff_in or not horse or horse.get("barn_id") != barn_id or uid in cir._removed(horse):
            return False
        arrived, opened = horse.get("moved_at"), row.get("opened_at")
        return not (isinstance(arrived, str) and arrived and isinstance(opened, str) and opened < arrived)
    open_changes = {r["change_id"] for r in rows if reviewable(r)}
    return {n["id"]: not n.get("guardian_copy_for") and n.get("event_id") in open_changes for n in items}


RESOLVERS: Dict[str, BatchResolver] = {
    "document.requested": _document_requested,
    "care.help_requested": _care_help_requested,
    "trainer_package.expiry_refund_due": _trainer_refund_due,
    "break_glass_review_overdue": _break_glass_review_overdue,
    "provider_succession.requested": _provider_succession_requested,
    "provider_succession.name_requested": lambda db, items, user: _provider_succession_requested(db, items, user, naming=True),
    "delegation.offered": _delegation_offered,
}
TRACKED = frozenset(RESOLVERS)   # always tracked; tracked() adds the switched ones that are on

# Tracked only while their switch is on, read each time the list is read: off, these notices carry no
# ``action_needed`` and never appear in Action needed, as before.
SWITCHED_RESOLVERS: Dict[str, BatchResolver] = {
    INSTRUCTION_REVIEW_NEEDED: _instruction_review,   # FF-29-R012 PR 1
}


def resolvers() -> Dict[str, BatchResolver]:
    from core import comms_features
    out = dict(RESOLVERS)
    if comms_features.enabled(comms_features.INSTRUCTION_REVIEW_ACTIONS):
        out.update(SWITCHED_RESOLVERS)
    return out


def tracked() -> frozenset:
    return frozenset(resolvers())


async def annotate(db, items: List[Dict[str, Any]], user: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each tracked notification gains ``action_needed``; others are unchanged.
    One batch per tracked type; a type whose records cannot be read answers no."""
    active = resolvers()
    by_type: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for n in items:
        if n.get("event_type") in active and n.get("id"):
            by_type[n["event_type"]].append(n)
    # A tracked notification with no id cannot be answered for: it says no.
    answers: Dict[str, bool] = {}
    for event_type, group in by_type.items():
        try:
            answers.update(await active[event_type](db, group, user or {}))
        except Exception:
            logger.exception("action state unreadable for %d %s notifications", len(group), event_type)
            answers.update({n["id"]: False for n in group})
    return [{**n, "action_needed": bool(n.get("id") and answers.get(n["id"]))} if n.get("event_type") in active else n
            for n in items]


async def action_needed(db, notification: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Optional[bool]:
    """True or False for a tracked type; None when its domain is not tracked."""
    if notification.get("event_type") not in resolvers():
        return None
    [annotated] = await annotate(db, [notification], user)
    return annotated.get("action_needed")
