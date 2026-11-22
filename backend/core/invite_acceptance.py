"""FF-04-R001 (#1616): an invitation is accepted only while it is still pending, and a revoke never loses to an
acceptance in flight.

Accept claims the invitation first, with one compare-and-set from ``pending`` to ``accepting`` on the same link it
read, before it checks expiry and before the account, the membership or any grant is written; every check and grant
after that uses the invitation as claimed. Everything accept writes happens under the claim, and its last write,
``accepted``, matches only that claim. Revoke and resend match only ``pending``, so while an acceptance holds the claim
they refuse; a revoke that lands first makes the claim fail, and the failed claim answers exactly as a revoked
invitation does (#1616). An invitation never ends revoked or expired with access granted: it is accepted; or revoked
or expired with zero grants; or, if an acceptance granted part of its access and then failed, it stays ``accepting``
until the invitee finishes it or the invitation expires, and is then marked accepted, incomplete (``expire``).

Before its first write that grants access, accept records on the claim itself that it is granting
(``accept_claim.granted``). That record, not the request, decides how an unfinished claim ends:

* **Nothing granted yet** (a wrong password, an age refusal): the claim is given back and the invitation is
  ``pending`` again, so the barn can still withdraw it. A claim whose process stopped before granting lapses after
  ``CLAIM_SECONDS``, and is then the barn's again too (``release_lapsed``).
* **Granting began** (the account, or the membership and grants, are partly written): the claim is never given back.
  It lapses at once, the barn can't withdraw an invitation that already granted part of its access, the invitee's link
  still opens until the invitation expires, and their retry takes the claim over and finishes it. Each grant step is
  idempotent, and an account this invitation made is finished as made by it, not as an account that already existed.
  Each ``granting()`` call (before a new account, and before the membership) renews the claim, so a retry can't take it
  over while an earlier attempt is still writing.
* **Past expiry** the link finishes nothing: a retry would re-run the grant steps, and could bring back a membership
  the barn has since ended. ``expire`` settles the claim on what exists: if the invitation wrote an account or a
  membership it is ``accepted`` with ``accepted_incomplete``; otherwise ``expired``.

The settling write on the way out is shielded from cancellation, so a client that goes away or a shutdown doesn't
leave a claim held.

The claim itself (``accept_claim``) is never shown to the sender or the invitee (``invitation_operations``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, NoReturn, Optional
from uuid import uuid4

import anyio
from fastapi import HTTPException
from pymongo import ReturnDocument

logger = logging.getLogger(__name__)

PENDING = "pending"
ACCEPTING = "accepting"
CLAIM_FIELD = "accept_claim"
CLAIM_SECONDS = 300   # an acceptance takes well under a second; this only bounds a claim left by a stopped process

# The answer to an accept that can't go ahead: revoked, already accepted, being accepted, or its claim lost. One
# answer for all of them, as #1616 asks (a failed claim answers as a revoked invitation does), worded so it is true for
# each: someone who already joined signs in; anyone else asks for a new invitation.
NO_LONGER_VALID = {"code": "invitation_no_longer_valid",
                   "message": "This invitation can't be used now. If you've already joined, sign in. "
                              "If not, try again in a few minutes, or ask the person who invited you to send a new one."}
# The barn's revoke or resend of an invitation an acceptance holds right now: it finishes, is given back or lapses
# (an acceptance takes under a second; only a stopped process holds it for up to CLAIM_SECONDS).
BEING_ACCEPTED = ("This invitation is being accepted, so it can't be changed now. "
                  "Refresh in a few minutes to see whether they joined.")
# ...or of one whose acceptance granted part of its access and then failed: only the invitee can finish it.
PARTLY_ACCEPTED = ("This invitation was partly accepted, so it can't be withdrawn or sent again. It's marked "
                   "accepted when the person finishes from their invitation link, or when it expires.")
# The invitation page, for a link an acceptance holds right now (not closed: it finishes or opens again shortly).
BEING_ACCEPTED_HERE = "This invitation is being accepted right now. Try again in a few minutes."
# A retry of an acceptance that made the account, with a password other than the one set then.
FINISH_WITH_FIRST_PASSWORD = ("You set a password for this account when you first accepted. Enter that password, "
                              "or reset it from the sign-in page, then accept again.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)   # BSON dates come back naive, in UTC


def _lapsed_filter(now: datetime) -> Dict[str, Any]:
    """An ``accepting`` row whose claim has lapsed (a claim with no end counts as lapsed, as in ``claim_lapsed``)."""
    return {"status": ACCEPTING, "$or": [{f"{CLAIM_FIELD}.until": {"$lte": now}},
                                         {f"{CLAIM_FIELD}.until": {"$exists": False}}]}


def claim_lapsed(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """An ``accepting`` invitation whose claim has lapsed: the invitee's retry may take it over."""
    if row.get("status") != ACCEPTING:
        return False
    until = _as_utc((row.get(CLAIM_FIELD) or {}).get("until"))
    return until is None or until <= (now or _now())


def granted(row: Dict[str, Any]) -> bool:
    """An ``accepting`` invitation whose acceptance has begun granting access."""
    return row.get("status") == ACCEPTING and (row.get(CLAIM_FIELD) or {}).get("granted") is True


def open_for_acceptance(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    return row.get("status") == PENDING or claim_lapsed(row, now)


def closed_answer(status: Optional[str]) -> HTTPException:
    """What the invitation page says about a link it can't open now: one an acceptance holds opens again shortly."""
    if status == ACCEPTING:
        return HTTPException(409, BEING_ACCEPTED_HERE)
    return HTTPException(410, f"This invitation is {status}")


async def wrote_access(db, invite_id: str) -> bool:
    """Whether accepting this invitation wrote any access: an account it made, an account it moved into its barn,
    or a membership from it. Every grant step comes after one of these."""
    from core.account_memberships import MEMBERSHIP_COLLECTION
    if await db.users.find_one({"$or": [{"via_invite_id": invite_id}, {"joined_via_invite_id": invite_id}]},
                               {"_id": 0, "id": 1}):
        return True
    return bool(await db[MEMBERSHIP_COLLECTION].find_one({"invite_id": invite_id}, {"_id": 0, "id": 1}))


async def expire(db, invite_id: str, claim_id: Optional[str] = None) -> Optional[str]:
    """Settle an invitation whose expiry has passed, and return its status after: ``expired`` while pending, or held
    by a claim (this request's, or a lapsed one) that wrote no access; ``accepted`` (``accepted_incomplete``) when
    the claim's acceptance wrote some. Never a revoked or accepted one, and never a claim another live request holds."""
    now = _now()
    row = await db.invites.find_one({"id": invite_id}, {"_id": 0, "status": 1, CLAIM_FIELD: 1})
    if not row:
        return None
    if row.get("status") == PENDING:
        await db.invites.update_one({"id": invite_id, "status": PENDING}, {"$set": {"status": "expired"}})
        return "expired"
    held_id = (row.get(CLAIM_FIELD) or {}).get("id")
    if row.get("status") != ACCEPTING or not (held_id == claim_id or claim_lapsed(row, now)):
        return row.get("status")
    if granted(row) and await wrote_access(db, invite_id):
        outcome = {"$set": {"status": "accepted", "accepted_incomplete": True, "accepted_at": now.isoformat()}}
    else:
        outcome = {"$set": {"status": "expired"}}
    result = await db.invites.update_one({"id": invite_id, "status": ACCEPTING, f"{CLAIM_FIELD}.id": held_id},
                                         {**outcome, "$unset": {CLAIM_FIELD: ""}})
    return outcome["$set"]["status"] if result.matched_count == 1 else None


async def release_lapsed(db, scope: Dict[str, Any]) -> None:
    """Give the barn back every invitation in ``scope`` whose claim lapsed before it granted anything: it is pending
    again. A claim that began granting is left for the invitee's retry until the invitation expires."""
    now = _now()
    await db.invites.update_many(
        {"$and": [scope, _lapsed_filter(now), {f"{CLAIM_FIELD}.granted": {"$ne": True}}]},
        {"$set": {"status": PENDING}, "$unset": {CLAIM_FIELD: ""}})
    # ...and settle every lapsed partly granted one whose invitation has expired (``expire``), so none waits forever.
    expired = await db.invites.find(
        {"$and": [scope, _lapsed_filter(now), {f"{CLAIM_FIELD}.granted": True}, {"expires_at": {"$lt": now.isoformat()}}]},
        {"_id": 0, "id": 1}).to_list(100)
    for row in expired:
        await expire(db, row["id"])


async def refuse_change(db, scope: Dict[str, Any], otherwise: HTTPException) -> NoReturn:
    """The barn's revoke or resend can't change the invitation: say that an acceptance holds it, or else answer as
    that route always has (``otherwise``)."""
    row = await db.invites.find_one(scope, {"_id": 0, "status": 1, CLAIM_FIELD: 1})
    if row and row.get("status") == ACCEPTING:
        raise HTTPException(409, PARTLY_ACCEPTED if granted(row) and claim_lapsed(row) else BEING_ACCEPTED)
    raise otherwise


class Acceptance:
    """One accept request's claim on one invitation. Use as ``async with``: on the way out it gives the claim back,
    lapses it for a retry or leaves it, as the module docstring says."""

    def __init__(self, db) -> None:
        self.db = db
        self.invite_id: Optional[str] = None
        self.claim_id: Optional[str] = None
        self._granting = False
        self._finished = False

    async def claim(self, invite: Dict[str, Any]) -> Dict[str, Any]:
        """Claim ``invite`` for this request, on the link that was checked, or answer as a revoked invitation does.
        Returns the invitation as claimed, which is what accept grants. Taking over a lapsed claim keeps its
        ``granted`` record, so a retry knows what the earlier attempt wrote."""
        now, claim_id = _now(), uuid4().hex
        row = await self.db.invites.find_one_and_update(
            {"id": invite["id"], "token_hash": invite.get("token_hash"),
             "$or": [{"status": PENDING}, _lapsed_filter(now)]},
            {"$set": {"status": ACCEPTING, f"{CLAIM_FIELD}.id": claim_id, f"{CLAIM_FIELD}.at": now,
                      f"{CLAIM_FIELD}.until": now + timedelta(seconds=CLAIM_SECONDS)}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER,
        )
        if row is None:
            raise HTTPException(410, NO_LONGER_VALID)
        self.invite_id, self.claim_id = invite["id"], claim_id
        self._granting = (row.get(CLAIM_FIELD) or {}).get("granted") is True
        return row

    async def granting(self) -> None:
        """Called just before each write that grants access (a new account, then the membership). Records it on the
        claim first and renews the claim; if the claim is no longer this request's, nothing more is written."""
        self._granting = True   # from here an unfinished claim is never given back, even if this record is unconfirmed
        result = await self.db.invites.update_one(self.held(), {"$set": {
            f"{CLAIM_FIELD}.granted": True, f"{CLAIM_FIELD}.until": _now() + timedelta(seconds=CLAIM_SECONDS)}})
        if result.matched_count != 1:
            raise HTTPException(410, NO_LONGER_VALID)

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
            with anyio.CancelScope(shield=True):   # a cancelled request still settles its claim
                if self._granting:   # part of the access is written: leave the claim for the invitee's retry, lapsed
                    await self.db.invites.update_one(self.held(), {"$set": {f"{CLAIM_FIELD}.until": _now()}})
                else:                # nothing granted, by this request or the one it took over: pending again
                    await self.db.invites.update_one(self.held(), {"$set": {"status": PENDING},
                                                                   "$unset": {CLAIM_FIELD: ""}})
        except Exception:   # never hide the failure that brought us here; an unsettled claim lapses anyway
            logger.exception("invite_acceptance: could not settle the claim on invitation %s", self.invite_id)
        return False
