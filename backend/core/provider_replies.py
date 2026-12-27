"""G-096 (decided 25 Dec 2026), behind ``COMMS_FEATURES=provider_replies``: an owner, or a guardian for a minor owner,
replies in the inbox to a message a service provider sent them about their horse. The reply stays in that conversation,
under the rules the provider's own send has, and only where the provider will read it.

core/participant_replies.authority holds every message about a horse or from a provider. With the switch on, this opens
one kind: a provider's own message (core/participant_inbox.provider_sent) about a horse, sent to this reader alone. The
reply goes back to that provider and no one else.

The reader keeps every check a reply has today: a current adult in a current membership of this barn, past the minor
rules and the contact blocks. A message naming a minor, or anyone of unknown age, the provider included, stays held. So
does one that copied a guardian (a provider writing to a minor with C47 off): replies aren't opened to minors.

The provider has no membership here. Instead, for the reply to be stored, the provider must:

* still hold Premium messaging, which their messages list needs, so the reply is never stored where they can't read it;
* still be able to write to this reader about this horse now (core/provider_messaging.recipients_for_horse): a current
  grant for the horse in this barn, and the reader still an owner of it, or a guardian in a minor owner's place.

The grant rows are fenced in the reply's transaction with the other rows it relies on, so a grant ended while the reply
is stored makes it try again and be held. Each grant row is then put back as it was in the same transaction
(core/participant_replies.send): the fence's write is what conflicts, and nothing is left on the row. A share of the
horse's ledger shows these rows, so it reads the same before and after a reply, its reviewed version included. These
reads go to the database itself, not the reply's snapshot: they span more than the snapshot's store reads.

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


def enabled() -> bool:
    return comms_features.enabled(comms_features.PROVIDER_REPLIES)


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
    """The provider's side of a reply to their message: the grant rows it relies on, to fence, and what was read. ``live``
    is the database itself; ``db`` the reply's store, through which each grant row is read for its fence."""
    from core import horse_ledger_grants as hlg
    from core import provider_messaging as pm
    from core.participant_replies import held
    from core.provider_access import is_provider_user, provider_grants
    from core.provider_entitlements import capability_granted, resolve_provider_entitlements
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
        rows.append((collection, found[0]))
    token = [provider["id"], entitlements.get("plan_code"), [[collection, row["id"]] for collection, row in rows]]
    return rows, token
