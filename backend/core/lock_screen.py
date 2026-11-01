"""What a locked phone may show (FF-48-R003, AI group, 1 Nov 2026).

A push notification is drawn on the lock screen, where anyone holding the phone can read it. So every push
EquineSync sends carries one of the generic previews below and nothing taken from a record: no horse, rider,
medical, financial or assistant content, no names, amounts or ids. The person unlocks the phone and opens
EquineSync, which signs them in and checks their current authority before it shows anything; the details are
read there, never in the notification. Text messages and email are outside this contract (their own rules
apply); this covers what EquineSync's own push notifications put on a locked phone.

``core.fcm_push.send_message`` calls ``require_generic`` before it contacts Google, so a caller that tries to put
record content in a notification is refused, not sent. EquineSync has no lock-screen widget, Live Activity or
notification content extension; adding one is a change to this contract and to its tests.
"""
from __future__ import annotations

from typing import Mapping, Optional

TITLE = "EquineSync"
# notifications.PUSH_PROOF_BODY, the founder's push proof (FD-2026-09-11-02), is the first of these.
PREVIEWS = frozenset({
    "Urgent barn update. Please open EquineSync for details.",
    "You have a new update. Open EquineSync to see it.",
})
# The data a notification carries for the app to route on: a type from this list and the privacy marker.
DATA_TYPES = frozenset({"founder_push_proof", "update"})
DATA = {"type": DATA_TYPES, "privacy": frozenset({"generic"})}


class NotGeneric(ValueError):
    """A notification would show or carry something other than a generic preview."""


def require_generic(title: str, body: str, data: Optional[Mapping[str, str]] = None) -> None:
    """Refuses any title, body or data that is not one of the generic previews. The message names the field
    only, never its value."""
    if not isinstance(title, str) or title != TITLE:
        raise NotGeneric("title")
    if not isinstance(body, str) or body not in PREVIEWS:
        raise NotGeneric("body")
    for key, value in (data or {}).items():
        if key not in DATA or not isinstance(value, str) or value not in DATA[key]:
            raise NotGeneric("data")
