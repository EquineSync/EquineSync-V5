"""FF-27 D5: share a directory listing in a message. Behind ``PROVIDER_FEATURES=directory_shares``, which also needs
``directory`` (core/provider_directory).

The founder's rule (24 Dec 2026): passing a provider on is the listing plus a message, with no credit; ruled by the lead
the same day as an ordinary message through ``compose_message`` that carries only ``shared_listing_id`` and the
sender's own words. So:

* **At send** the id must name a listing the directory shows now (``provider_directory.shown_listing``, the rule
  search uses); anything else is refused with one sentence and nothing is stored. The check runs under the send
  command, inside ``compose_message``, so a send already stored is answered from what is stored, however the listing
  stands later. Every gate a message passes (the guardian and minor rules, contact blocks) runs as for any message.
* **When read** the listing is looked up again: a reader sees the card the directory shows now, or one sentence once it
  has left the directory. The stored id is never in a response (``minor_communication``'s private fields).
* **Sent once.** A share needs a request id, so a retry can't send it twice. The staff send (``POST /messages``) and a
  provider's plain send (``POST /service-provider/messages``) refuse a share without one; the owner's box always
  carries one, and the provider's screen sends through its keyed editor command.
* **Nothing is copied.** The message stores the id only. Its notice keeps its title and subject, messages are never
  emailed, and no audit row holds the listing (a provider's send keeps its existing ``provider.message.sent`` row,
  which names the horse, the recipient and the capability only), so the listing's words go nowhere but the card.
* **Old app copies** never send the field, and an empty one is dropped before the request-id fingerprint, so their sends
  and retries are unchanged. A copy that doesn't know the card shows the message alone.

There is no code, credit, reward or count anywhere here, and nothing is called a referral (core/provider_referrals is
a separate thing and is not touched).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_directory as pd
from core import provider_features

FEATURE = "directory_shares"
FIELD = "shared_listing_id"
CARD = "shared_listing"
UNAVAILABLE = "Sharing a directory listing isn't available."
NOT_SHOWN = "That listing isn't in the directory now, so it can't be shared."
HIDDEN = "This listing is no longer in the directory."
# A share without a request id: refused by the staff send and by a provider's plain send, which carries none.
NEEDS_REQUEST_ID = "A shared listing needs a request id so it is sent only once. Nothing was sent."
_LISTING_ID = re.compile(r"^pls_[a-f0-9]{24}$")   # provider_directory: f"pls_{uuid4().hex[:24]}"


def enabled(env=None) -> bool:
    return pd.enabled(env) and provider_features.enabled(FEATURE, env)


def require_request_id(payload: Dict[str, Any]) -> None:
    """The staff send (routes/operations.create_message), after ``take``: a share is sent under a request id, so a
    retried send stores it once. A call, so the route's branches stay as test_build_next_5d_minor_parent_evidence
    reads them."""
    if payload.get(FIELD) and not payload.get("request_id"):
        raise HTTPException(422, NEEDS_REQUEST_ID)


def take(payload: Dict[str, Any]) -> None:
    """Before the send command: an empty field (absent, null or blank) leaves the payload as it was before this
    switch, so request-id fingerprints don't change. A named one is kept only while sharing is on and only if it can
    be a listing id; whether the directory shows it is checked under the command (``require_shown``)."""
    value = payload.pop(FIELD, None)
    if value is None or (isinstance(value, str) and not value.strip()):
        return
    if not enabled():
        raise HTTPException(422, UNAVAILABLE)
    if not isinstance(value, str) or not _LISTING_ID.match(value.strip()):
        raise HTTPException(422, NOT_SHOWN)
    payload[FIELD] = value.strip()


async def may_share(db, user: Dict[str, Any]) -> bool:
    """Whether the directory offers Share: sharing is on and this person can start a message, as barn staff from
    Messages, as an adult owner from their new-conversation box (core/owner_conversations), or as a provider whose plan
    includes messaging, from their dashboard. Whoever they then write to is checked as for any message."""
    if not enabled():
        return False
    from core import barn_scope  # call time: harnesses stub core modules
    if barn_scope.is_barn_staff(user):
        return True
    from core.provider_access import is_provider_user
    if is_provider_user(user):
        from core import provider_entitlements as entitlements
        from core.provider_messaging import CAPABILITY
        return entitlements.capability_granted(await entitlements.resolve_provider_entitlements(db, user), CAPABILITY)
    from core import owner_conversations
    if user.get("role") != owner_conversations.OWNER_ROLE:
        return False
    try:
        await owner_conversations.owner_context(db, user)   # the switch, a current barn, positive adult evidence
    except HTTPException:
        return False
    return True


async def require_shown(db, doc: Dict[str, Any]) -> None:
    """``compose_message``, before any gate: a share names a listing the directory shows now, or nothing is stored."""
    value = doc.get(FIELD)
    if value is None:
        return
    if not enabled():
        raise HTTPException(422, UNAVAILABLE)
    if not await pd.shown_listing(db, value):
        raise HTTPException(422, NOT_SHOWN)


async def card(db, value: Any) -> Dict[str, Any]:
    """The listing as the directory shows it now (its id, category and public fields), or one sentence."""
    listing = await pd.shown_listing(db, value) if enabled() else None
    if listing:
        return {"state": "shown", **pd.public_view(listing)}
    return {"state": "hidden", "message": HIDDEN}


async def annotate(db, rows: List[Dict[str, Any]], projected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each message read that shares a listing gets its card; one lookup per listing, however often it was shared."""
    cards: Dict[str, Dict[str, Any]] = {}
    for row, out in zip(rows, projected):
        value = row.get(FIELD)
        if isinstance(value, str):
            if value not in cards:
                cards[value] = await card(db, value)
            out[CARD] = dict(cards[value])
    return projected


async def card_for(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One message read through a fixed shape (the participant inbox, a staff member's ordinary conversation)."""
    value = row.get(FIELD)
    return await card(db, value) if isinstance(value, str) else None
