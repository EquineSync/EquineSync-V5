"""FF-28-R008 PR 3 (#1701 item 14), switched behind COMMS_FEATURES=current_contact_replies: a reply from someone who isn't
barn staff goes out only while the addressee and everyone named has a current tie to the sender (the lead's ruling, #1701
comment 7666995650). ``core.provider_messaging.may_write_back`` reads it after today's two conditions hold.

A tie is any one of these, read now:

1. **Barn staff of this barn**, management included, by their role here as the horse-care resolver reads it
   (``core.message_recipients.members``). A member answering the barn's own staff is answering the barn.
2. **A horse both stand on now.** The sender stands on a horse they own (``core.owner_conversations.own_horses``) or, for
   a provider, on a horse of one of their current grants in this barn. The other person stands on it as an owner (a
   co-owner too) or as a provider holding a current grant for it. A removed custodian stands on nothing for that horse,
   on either side. Its trainer and its assigned care staff are barn staff here, read as such by the resolver, so tie 1
   already holds for them.
3. **A guardian link**, as the minor rules resolve it now (``core.minor_communication.resolve_minor_recipients``): the
   sender's own current guardian, or a minor the sender currently guards. A guardian those rules add for a minor on the
   message counts alongside that minor, once the minor is tied, unless the guardian is recorded as a known minor.

This reads who holds the relation, not what a fresh compose would offer: nothing here drops someone routed through a
guardian. The minor rules and the block check run where they always have, in the send itself. A read that fails is
never taken for "no tie": whatever it raises (bar a 4xx refusal, which none of these reads gives), it answers as the
route's own "couldn't be stored just now" (503, ``MESSAGE_NOT_SENT``), as compose_message does before its commit, and
the send command is declined as not stored, so the draft can be sent again. The failure is logged as compose_message
logs one: a database error by class, code and labels, a fault as an error with where it was raised, never its text.

Nothing here says why someone isn't tied. The route answers the same refusal it gives for anyone else no one may write to.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

from core import comms_features

logger = logging.getLogger(__name__)


def enabled() -> bool:
    return comms_features.enabled(comms_features.CURRENT_CONTACT_REPLIES)


async def untied(db, sender: Dict[str, Any], others: Iterable[Optional[str]], barn_id: Optional[str]) -> Set[str]:
    """Which of these people have no current tie to the sender in this barn. Empty means the reply may go out."""
    from fastapi import HTTPException
    from core.provider_messaging import MESSAGE_NOT_SENT
    try:
        return await _untied(db, sender, others, barn_id)
    except HTTPException as error:
        if error.status_code < 500:
            raise                             # a refusal stays one (none of these reads gives one today)
        failure = error                       # a read that couldn't be made (provider access's own 503)
    except Exception as error:                # noqa: BLE001 - as compose_message before its commit: nothing stored
        failure = error
    _log_not_stored(sender, failure)
    raise HTTPException(503, dict(MESSAGE_NOT_SENT)) from None


def _log_not_stored(sender: Dict[str, Any], failure: BaseException) -> None:
    """As compose_message logs a failure before its commit, never its text (a database error's can carry key values and
    host names): the database's own error, or provider access's 503 when its read failed, by class, code and labels as
    a warning; bson refusing a value as a warning with where it was raised; anything else, a fault, as an error with
    where it was raised, so it doesn't pass for the database's."""
    from bson.errors import BSONError
    from fastapi import HTTPException
    from pymongo.errors import PyMongoError
    from core.provider_messaging import _LOGGED_LABELS, _raised_at
    if isinstance(failure, BSONError):   # bson refusing a value, as compose_message logs it: a warning, with where
        logger.warning("reply tie read for sender %s not stored: %s raised at %s", sender.get("id"),
                       type(failure).__name__, _raised_at(failure))
    elif isinstance(failure, (PyMongoError, HTTPException)):
        labels = [label for label in _LOGGED_LABELS if getattr(failure, "has_error_label", lambda _l: False)(label)]
        code = failure.status_code if isinstance(failure, HTTPException) else getattr(failure, "code", None)
        logger.warning("reply tie read for sender %s not stored: %s code=%s labels=%s", sender.get("id"),
                       type(failure).__name__, code, labels)
    else:
        logger.error("reply tie read for sender %s not stored: %s raised at %s", sender.get("id"),
                     type(failure).__name__, _raised_at(failure))


async def _untied(db, sender: Dict[str, Any], others: Iterable[Optional[str]], barn_id: Optional[str]) -> Set[str]:
    me = str(sender.get("id") or "")
    named = {str(uid).strip() for uid in others if str(uid or "").strip()} - {me}
    left = set(named)
    if not left or not barn_id:
        return left
    left -= await _staff_here(db, left, barn_id)
    if not left:
        return left
    # Read over everyone named, staff included: a minor tied as barn staff brings their guardian too.
    minors = await _minors(db, me, named, barn_id)
    left -= _guardian_links(me, minors)
    if left:
        left -= await _on_a_shared_horse(db, sender, left, barn_id)
    # A tied minor's guardian, as the minor rules add them, comes along with them. Only a tied minor brings anyone, and
    # never someone recorded as a known minor (odd guardian data: a minor as their own guardian, or another named
    # minor's); a guardian whose own age isn't on file is still one the rules add, and counts.
    brought = {guardian for uid, row in minors.items() if uid != me and uid not in left
               for guardian in row.get("guardian_user_ids") or []}
    left -= {guardian for guardian in brought if not await _a_known_minor(db, guardian, minors, barn_id)}
    return left


async def _a_known_minor(db, uid: str, minors: Dict[str, Dict[str, Any]], barn_id: str) -> bool:
    """Whether this person is recorded as a minor. The minor rules fold some recorded minors into "unknown" (an account
    saying unknown beside a 13-17 profile, a birthdate that can't be read), so for those each record is read on its own,
    as core.leasee_grants does for "a known minor is no guardian". One the rules read as an adult isn't listed at all."""
    from core import leasee_grants
    from core.minor_safety import MINOR_STATUS_MINOR_13_TO_17, MINOR_STATUS_UNDER_13
    row = minors.get(uid)
    if row is None:
        return False
    if row.get("minor_status") in (MINOR_STATUS_UNDER_13, MINOR_STATUS_MINOR_13_TO_17):
        return True
    return await leasee_grants._known_minor(db, uid, barn_id)


async def _staff_here(db, people: Set[str], barn_id: str) -> Set[str]:
    from core import barn_scope, message_recipients
    found = await message_recipients.members(db, barn_id, named_ids=sorted(people), care_roles=[])
    return {uid for uid, person in found.items() if uid in people and barn_scope.is_barn_staff(person)}


async def _minors(db, me: str, people: Set[str], barn_id: str) -> Dict[str, Dict[str, Any]]:
    from core import minor_communication
    resolved = await minor_communication.resolve_minor_recipients(db, barn_id=barn_id, user_ids=[me, *sorted(people)])
    return {str(row["user_id"]): row for row in resolved if row.get("user_id")}


def _guardian_links(me: str, minors: Dict[str, Dict[str, Any]]) -> Set[str]:
    mine = set((minors.get(me) or {}).get("guardian_user_ids") or [])          # the sender's own current guardians
    guarded = {uid for uid, row in minors.items() if uid != me and me in (row.get("guardian_user_ids") or [])}
    return mine | guarded


async def _on_a_shared_horse(db, sender: Dict[str, Any], people: Set[str], barn_id: str) -> Set[str]:
    from core.horse_documents import owner_user_ids
    horses = await _senders_horses(db, sender, barn_id)
    if not horses:
        return set()
    # An owner is never a removed custodian (core.horse_ledger_grants.is_removed_custodian): taking someone off a horse
    # takes them off its owners, so the owners named on it now are the ones who stand on it.
    tied = {uid for horse in horses for uid in owner_user_ids(horse) if uid in people}
    rest = people - tied
    if rest:
        tied |= await _providers_on(db, rest, {horse["id"]: horse for horse in horses}, barn_id)
    return tied


async def _senders_horses(db, sender: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    """The horses this barn's sender stands on now, never one they were removed from. Each read keeps its bound."""
    from core import owner_conversations
    from core.horse_ledger_grants import is_removed_custodian
    from core.horse_scope import NOT_MERGED
    from core.provider_access import is_provider_user, provider_grants
    # own_horses reads the sender's own barn, which is the barn the route passes (both resolve_barn_id(sender)). Past
    # its bound of 200 a horse can be missed, which can only refuse (never send) a reply.
    owned, _more = await owner_conversations.own_horses(db, sender)
    horses = {horse["id"]: horse for horse in owned if horse.get("id")}
    if is_provider_user(sender):
        granted = sorted({grant["horse_id"] for grant in await provider_grants(db, sender)
                          if grant.get("barn_id") == barn_id and grant.get("horse_id")} - set(horses))[:200]
        if granted:
            for horse in await db.horses.find({"id": {"$in": granted}, "barn_id": barn_id, **NOT_MERGED,
                                               "archived_at": {"$in": [None, ""]}, "deleted_at": {"$in": [None, ""]}},
                                              {"_id": 0}).to_list(len(granted)):
                horses[horse["id"]] = horse
    return [horse for horse in horses.values() if not is_removed_custodian(sender, horse)]


async def _providers_on(db, people: Set[str], horses: Dict[str, Dict[str, Any]], barn_id: str) -> Set[str]:
    """Providers among these people holding a current grant, in this barn, for one of these horses, and not removed from
    it. One users read for them all; one grant read per provider named (bounded by the message's own cap)."""
    from core.horse_ledger_grants import is_removed_custodian
    from core.provider_access import is_provider_user, provider_grants
    rows = await db.users.find({"id": {"$in": sorted(people)}}, {"_id": 0, "password_hash": 0}).to_list(len(people))
    tied = set()
    for row in rows:
        if not is_provider_user(row):
            continue
        for grant in await provider_grants(db, row):
            horse = horses.get(grant.get("horse_id"))
            if horse and grant.get("barn_id") == barn_id and not is_removed_custodian(row, horse):
                tied.add(str(row["id"]))
                break
    return tied
