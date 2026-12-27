"""G-096 (decided 25 Dec 2026), behind ``COMMS_FEATURES=provider_replies``: an owner, or a guardian for a minor owner,
replies in the inbox to a message a service provider sent them about their horse. The reply stays in that conversation,
under the rules the provider's own send has, and only where the provider will read it.

core/participant_replies.authority holds every message about a horse or from a provider. With the switch on, this opens
one kind: a provider's own message (core/participant_inbox.provider_sent) about a horse, sent to this reader alone. The
reply goes back to that provider and no one else.

The reader keeps every check a reply has today: a current adult in a current membership of this barn, past the minor
rules. A message naming a minor, or anyone of unknown age, the provider included, stays held. So does one that copied
a guardian (a provider writing to a minor with C47 off): replies aren't opened to minors. A contact block between the
reader and the provider, either way round, holds the reply (decided 27 Dec 2026), where the block applies.

The provider has no membership here. Instead, for the reply to be stored, the provider must:

* still hold Premium messaging, which their messages list needs, so the reply is never stored where they can't read it;
* still be able to write to this reader about this horse now (core/provider_messaging.recipients_for_horse): a current
  grant for the horse in this barn, and the reader still an owner of it, or a guardian the provider writes to in a minor
  owner's place (C47: a provider never messages a minor). The provider may write to the horse's trainer and the barn's
  staff too, but a reply here is only an owner's or such a guardian's.

The rows this relies on are fenced in the reply's transaction with the others it relies on: the grant rows, the horse's
row (its owners) and the provider's Premium plan rows, and for a guardian the rows their standing rests on
(in_a_minors_place below): the minor's age records, their student profile and the guardian's links to it. A change to
any of them while the reply is stored makes it try again, and be held if it no longer may. Each of these rows is a
PutBack, put back as it was in the same transaction (core/participant_replies.send): the fence's write is what
conflicts, and nothing is left on the row. A share of the horse's ledger shows the grant rows, so it reads the same before and after a reply, its reviewed
version included. A protected report naming the guardian is a new row, which no row's fence can catch: the reply writes
the fence such a report writes for its student when it is filed (a ReportFence), so a report filed while the reply is
stored makes it try again, and be held. In the send's own check the provider's standing is read from the database itself
and the rows to fence, with a guardian's standing, through the reply's snapshot. Whether the provider may message minors
is read from the database itself too: a change there only widens who the provider may write to. The open view, which
the send runs too, reads all of it through the store it is given.

A reply to a provider carries no files. A provider opens a message's files only in their own barn, so a file on such a
reply would never reach them; files to providers are a later feature. Anything held answers the reply route's own
sentence.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException

from core import comms_features

ASSIGNMENTS = "horse_provider_assignments"
# Where a provider's grant for a horse is kept (core/provider_access.provider_grants): a barn's provider assignment, or
# an owner's ledger grant (FD-27, core/horse_ledger_grants.COLLECTION). The reply puts these rows back after fencing.
GRANTS = frozenset({ASSIGNMENTS, "horse_access_grants"})
# The plan rows a provider's Premium is read from as well as their account (core/provider_entitlements).
PLANS = "subscriptions"
# The fence a protected report naming a guardian writes for its student (core/safeguarding.advance_admission_fence).
REPORT_FENCES = "student_guardian_admission_fences"


class PutBack(tuple):
    """(collection, row): a row the reply fences for the provider's side, then puts back as it was in the same
    transaction (core/participant_replies.send). None of these rows changes for a reply."""


class ReportFence(tuple):
    """(REPORT_FENCES, {"barn_id", "student_profile_id"}): written by the reply as a protected report naming a guardian
    of this student writes it when it is filed (core/safeguarding.advance_admission_fence)."""


def put_back(row: Dict[str, Any]) -> Dict[str, Any]:
    """The update that puts a fenced row back as the reply's snapshot read it."""
    from core.participant_replies import SERIAL
    return {"$set": {SERIAL: row[SERIAL]}} if SERIAL in row else {"$unset": {SERIAL: ""}}


def enabled() -> bool:
    return comms_features.enabled(comms_features.PROVIDER_REPLIES)


async def blocked(db, barn_id: Any, provider_id: str, reader_id: str, *, session=None) -> bool:
    """A contact block between the reader and the provider, either way round (decided 27 Dec 2026), where the block
    applies: core/contact_blocks.blocked_among decides that, as it does for every send. A provider can't make a block
    today (the block route needs a participant role); that way round is held too, should one ever be able to."""
    from core import contact_blocks
    if await contact_blocks.blocked_among(db, barn_id=barn_id, sender_id=provider_id, recipient_ids=[reader_id],
                                          session=session):
        return True   # the reader blocked the provider
    return bool(await contact_blocks.blocked_among(db, barn_id=barn_id, sender_id=reader_id,
                                                   recipient_ids=[provider_id], session=session))


def provider_of(user: Dict[str, Any], root: Dict[str, Any], people: Set[str]) -> Optional[str]:
    """The provider who sent this message, when it is one this reader may answer: with the switch on, the provider's own
    message about a horse, to this reader and no one else (no guardian copied either). None for anything else, which
    stays held."""
    from core import participant_inbox as inbox   # call time: harnesses stub other core modules
    if not enabled() or not inbox.provider_sent(root):
        return None
    provider, horse = root.get("provider_user_id"), root.get("horse_id")
    if not (isinstance(provider, str) and provider and root.get("from_user_id") == provider and isinstance(horse, str) and horse):
        return None
    if root.get("to_user_id") != user.get("id") or people != {provider, user.get("id")}:
        return None
    return provider


async def standing(live, db, user: Dict[str, Any], context: Dict[str, Any], root: Dict[str, Any],
                   provider: Dict[str, Any]) -> Tuple[List[Tuple[str, Dict[str, Any]]], List[Any]]:
    """The provider's side of a reply to their message: the rows it relies on, to fence, and what was read. ``live`` is
    the database itself in the send's own check; ``db`` the reply's store, through which each row to fence is read."""
    from core import horse_ledger_grants as hlg
    from core import provider_messaging as pm
    from core.participant_replies import held
    from core.provider_access import is_provider_user, provider_grants
    from core.provider_care_reminders import owner_user_ids
    from core.provider_entitlements import PROVIDER_PREMIUM_PLAN, capability_granted, resolve_provider_entitlements
    if not is_provider_user(provider):
        held()
    entitlements = await resolve_provider_entitlements(live, provider)
    if not capability_granted(entitlements, pm.CAPABILITY):
        held()
    horse_id = root["horse_id"]
    try:
        scope = await pm.recipients_for_horse(live, provider, horse_id)
    except HTTPException as refused:
        if refused.status_code >= 500:
            raise
        held()
    if scope["horse"].get("barn_id") != context["barn_id"] or user["id"] not in scope["recipient_ids"]:
        held()
    # The horse's row, read for its owners, is fenced with the grants.
    horses = await db.horses.find({"id": horse_id}).to_list(2)
    if len(horses) != 1 or not horses[0].get("_id") or horses[0].get("barn_id") != context["barn_id"]:
        held()
    fenced: List[Tuple[str, Dict[str, Any]]] = [PutBack(("horses", horses[0]))]
    owners = owner_user_ids(horses[0])
    if user["id"] not in owners:
        fenced.extend(await in_a_minors_place(live, db, user, context, provider, owners))
    # A block between the reader and the provider holds the reply, so Reply isn't offered. A block made while the reply
    # is stored writes the reader's contact gate, which the send writes too (core/contact_blocks), so the send tries
    # again, and is held here.
    if await blocked(live, context["barn_id"], provider["id"], user["id"]):
        held()
    # A grant with no barn of its own reaches the horse wherever it is (core/provider_access.grant_horse_filter); the
    # horse's barn was checked just above.
    grants = [grant for grant in await provider_grants(live, provider)
              if grant.get("horse_id") == horse_id and (not grant.get("barn_id") or grant.get("barn_id") == context["barn_id"])]
    if not grants:
        held()
    rows: List[Tuple[str, Dict[str, Any]]] = []
    for grant in sorted(grants, key=lambda grant: str(grant.get("id"))):
        identity = grant.get("id")
        collection = hlg.COLLECTION if grant.get("source") == "fd27_grant" else ASSIGNMENTS
        found = await db[collection].find({"id": identity}).to_list(2) if isinstance(identity, str) and identity else []
        if len(found) != 1 or not found[0].get("_id"):
            held()
        rows.append(PutBack((collection, found[0])))
    token = [provider["id"], entitlements.get("plan_code"), [[collection, row["id"]] for collection, row in rows]]
    # Premium is read from the provider's plan rows as well as their account, which the reply fences as a person's.
    plans = await db[PLANS].find({"owner_user_id": provider["id"], "plan_tier_code": PROVIDER_PREMIUM_PLAN}).to_list(51)
    if len(plans) > 50 or any(not plan.get("_id") for plan in plans):
        held()
    return fenced + rows + [PutBack((PLANS, plan)) for plan in plans], token


async def in_a_minors_place(live, db, user: Dict[str, Any], context: Dict[str, Any], provider: Dict[str, Any],
                            owners: List[str]) -> List[Tuple[str, Dict[str, Any]]]:
    """A guardian's standing to reply in a minor owner's place, and what it rests on, to fence. ``db`` is the store the
    reply reads through (its snapshot in the send), so the standing is read where its rows are fenced.

    core/provider_messaging.recipients_for_horse offers a guardian in a minor owner's place only to a provider who may
    not message minors (C47), so a guardian is no one's stand-in here while the provider may message the minor. For each
    minor owner the reader stands in for (core/minor_communication.resolve_minor_recipients, which also leaves out a
    guardian a protected report withholds): the age records the resolver found (fence_recipient_age_sources), the minor's
    student profile and the reader's links to it, each a PutBack, and the student's ReportFence. The reader's links are
    judged together, as core/care_item_instructions.guardian_stands_for_minor judges them: none may block
    (care_item_instructions._link_blocks: suspended, disputed, restricted or in a status not known there; a revoked,
    expired or pending row never blocks), and one must stand for messaging, as the inbox's own reads of a minor's
    conversation ask (core/participant_inbox): active, unexpired, undisputed, restricting nothing and granting
    communication (core/minor_safety.guardian_link_stands)."""
    from core import minor_sender_policy
    from core.care_item_instructions import _link_blocks
    from core.minor_communication import fence_recipient_age_sources, resolve_minor_recipients
    from core.minor_safety import (AUTHORITY_SCOPE_COMMUNICATION, GUARDIAN_LINK_COLLECTION, STUDENT_PROFILE_COLLECTION,
                                   guardian_link_stands)
    from core.participant_replies import held
    if not owners or await minor_sender_policy.may_message_minors(live, context["barn_id"], provider):
        held()
    rows: List[Tuple[str, Dict[str, Any]]] = []
    for owner in sorted(set(owners)):
        sources: List[Tuple[str, Dict[str, Any]]] = []

        async def found(_store, collection, row, sources=sources):
            if not row.get("_id"):
                held()
            sources.append(PutBack((collection, row)))
        with fence_recipient_age_sources(db, found):
            items = await resolve_minor_recipients(db, barn_id=context["barn_id"], user_ids=[owner])
        profiles = sorted({str(item.get("student_profile_id") or "") for item in items
                           if user["id"] in (item.get("guardian_user_ids") or [])} - {""})
        if not profiles:
            continue   # an adult owner, or a minor the reader doesn't stand in for
        rows.extend(sources)
        for profile in profiles:
            students = await db[STUDENT_PROFILE_COLLECTION].find({"id": profile}).to_list(2)
            if len(students) != 1 or not students[0].get("_id") or not students[0].get("barn_id"):
                held()
            rows.append(PutBack((STUDENT_PROFILE_COLLECTION, students[0])))
            links = await db[GUARDIAN_LINK_COLLECTION].find({"student_profile_id": profile,
                                                             "guardian_user_id": user["id"]}).to_list(101)
            if not links or len(links) > 100 or any(not link.get("_id") for link in links):
                held()
            if any(_link_blocks(link) for link in links):
                held()
            if not any(guardian_link_stands(link, student=students[0], required_scope=AUTHORITY_SCOPE_COMMUNICATION)
                       for link in links):
                held()
            rows.extend(PutBack((GUARDIAN_LINK_COLLECTION, link)) for link in links)
            rows.append(ReportFence((REPORT_FENCES, {"barn_id": students[0]["barn_id"], "student_profile_id": profile})))
    if not rows:
        held()
    return rows

