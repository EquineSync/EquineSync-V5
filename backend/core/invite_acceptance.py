"""FF-04-R001 (#1616): an invitation is accepted only while it is still pending, and a revoke never loses to an
acceptance in flight.

Accept claims the invitation first, with one compare-and-set from ``pending`` to ``accepting`` on the same link it
checked, before the account, the membership or any grant is written. Everything accept writes after that happens under
the claim, and its last write, ``accepted``, matches only that claim. Revoke and resend match only ``pending``, so while
an acceptance holds the claim they refuse; a revoke that lands first makes the claim fail, and the failed claim answers
exactly as a revoked invitation does. The outcome is whole: accepted, or revoked with zero grants.

How a claim ends when accept does not finish:

* Refused before anything that grants access is written (a wrong password, an age refusal): the claim is given back
  and the invitation is ``pending`` again, so the barn can still withdraw it.
* Failed after that (the account, or the membership and grants, are partly written): the claim stays, lapsed at once.
  The barn can't withdraw an invitation that already granted part of its access, the invitee's link still opens, and
  their retry takes the claim over and finishes it (each grant step is idempotent).
* The process stopped with a claim held: the claim lapses after ``CLAIM_SECONDS`` and the invitee's retry takes it
  over in the same way.

The claim itself (``accept_claim``) is never shown to the sender or the invitee (``invitation_operations``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from fastapi import HTTPException

logger = logging.getLogger(__name__)

PENDING = "pending"
ACCEPTING = "accepting"
CLAIM_FIELD = "accept_claim"
CLAIM_SECONDS = 120   # an acceptance takes well under a second; this only bounds a claim left by a stopped process

# The answer to an accept that can't go ahead: revoked, already accepted, being accepted, or its claim lost. One
# answer for all of them, so the invitee is told what to do and nothing about who else holds the link.
NO_LONGER_VALID = {"code": "invitation_no_longer_valid",
                   "message": "This invitation is no longer valid. Ask the person who invited you to send a new one."}
# The answer to the barn's revoke or resend of an invitation an acceptance holds.
BEING_ACCEPTED = ("This invitation is being accepted, so it can't be changed now. "
                  "Refresh in a minute to see whether they joined.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)   # BSON dates come back naive, in UTC


def claim_lapsed(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """An ``accepting`` invitation whose claim has lapsed: the invitee's retry may take it over."""
    if row.get("status") != ACCEPTING:
        return False
    until = _as_utc((row.get(CLAIM_FIELD) or {}).get("until"))
    return until is None or until <= (now or _now())


def open_for_acceptance(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    return row.get("status") == PENDING or claim_lapsed(row, now)


def closed_answer(status: Optional[str]) -> str:
    """What the invitation page says about a link it can't open."""
    return "This invitation is being accepted." if status == ACCEPTING else f"This invitation is {status}"


async def refuse_change(db, scope: Dict[str, Any], missing: str) -> None:
    """The barn's revoke or resend found no pending invitation: say so, or that an acceptance holds it."""
    row = await db.invites.find_one(scope, {"_id": 0, "status": 1})
    if row and row.get("status") == ACCEPTING:
        raise HTTPException(409, BEING_ACCEPTED)
    raise HTTPException(404, missing)


class Acceptance:
    """One accept request's claim on one invitation. Use as ``async with``: on the way out it gives the claim back,
    lapses it for a retry, or leaves it, as the module docstring says."""

    def __init__(self, db) -> None:
        self.db = db
        self.invite_id: Optional[str] = None
        self.claim_id: Optional[str] = None
        self._granting = False
        self._finished = False

    async def claim(self, invite: Dict[str, Any]) -> None:
        """Claim ``invite`` for this request, on the link that was checked, or answer as a revoked invitation does."""
        now, claim_id = _now(), uuid4().hex
        result = await self.db.invites.update_one(
            {"id": invite["id"], "token_hash": invite.get("token_hash"),
             "$or": [{"status": PENDING},
                     {"status": ACCEPTING, f"{CLAIM_FIELD}.until": {"$lte": now}}]},
            {"$set": {"status": ACCEPTING,
                      CLAIM_FIELD: {"id": claim_id, "at": now, "until": now + timedelta(seconds=CLAIM_SECONDS)}}},
        )
        if result.matched_count != 1:
            raise HTTPException(410, NO_LONGER_VALID)
        self.invite_id, self.claim_id = invite["id"], claim_id

    def granting(self) -> None:
        """Called just before the first write that grants access (a new account, or the membership)."""
        self._granting = True

    def held(self) -> Dict[str, Any]:
        """Matches the invitation only while this request still holds its claim."""
        return {"id": self.invite_id, "status": ACCEPTING, f"{CLAIM_FIELD}.id": self.claim_id}

    def finish(self, result) -> None:
        """The last write, made with ``held()``: if it matched nothing, the claim was lost and nothing was marked."""
        if result.matched_count != 1:
            raise HTTPException(410, NO_LONGER_VALID)
        self._finished = True

    async def __aenter__(self) -> "Acceptance":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if self.claim_id is None or self._finished:
            return False
        try:
            if self._granting:   # part of the access is written: leave the claim for the invitee's retry, lapsed now
                await self.db.invites.update_one(self.held(), {"$set": {f"{CLAIM_FIELD}.until": _now()}})
            else:                # nothing granted: the invitation is pending again
                await self.db.invites.update_one(self.held(), {"$set": {"status": PENDING},
                                                               "$unset": {CLAIM_FIELD: ""}})
        except Exception:   # never hide the failure that brought us here; a lapsing claim is retried anyway
            logger.exception("invite_acceptance: could not settle the claim on invitation %s", self.invite_id)
        return False
