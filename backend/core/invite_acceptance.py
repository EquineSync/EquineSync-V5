"""FF-04-R001 (#1616): an invitation is accepted only while it is still pending, and a revoke never loses to an
acceptance in flight.

Accept claims the invitation first, with one compare-and-set from ``pending`` to ``accepting`` on the same link it
read, before it checks expiry and before the account, the membership or any grant is written; every check and grant
after that uses the invitation as claimed. Everything accept writes happens under the claim, and its last write,
``accepted``, matches only that claim. Revoke and resend match only ``pending``, so while an acceptance holds the claim
they refuse; a revoke that lands first makes the claim fail, and the failed claim answers exactly as a revoked
invitation does (#1616).

An acceptance that doesn't finish is settled at once, on what it wrote (``settle``):

* **Nothing that grants access** (a wrong password, an age refusal, a failure before the first grant write): the claim
  is given back and the invitation is ``pending`` again, so the barn can still revoke or resend it.
* **Nothing visible yet, but a grant write was sent and may still land** (it raised without the database refusing
  it, or the request was cancelled or stopped at its bound while it was on its way): the claim is not given back. It
  is left to lapse, ``CLAIM_SECONDS`` after its last renewal, so that write has that long to land or fail before
  anyone reads what it wrote; it is then settled as here. A write still on its way after that is not fenced (only a
  transaction around the acceptance would fence it). A grant write the database refused (a write error on that one
  document), or one never sent, is nothing that grants access, as above.
* **Some access** (an account this invitation made, an account it moved into its barn, or a membership from it): the
  invitation is ``accepted``, marked ``accepted_incomplete``, with the account it was accepted for, and audited. The
  person signs in to that account. The link opens nothing more, so it can never bring back access the barn has since
  removed. Whatever the acceptance didn't get to (the membership row itself, a lease, a ledger grant, a provider
  request for this address) is not done; ``accepted_incomplete`` is what says so.

So an invitation never ends revoked, pending or expired with access granted: it is accepted (completely or not), or
it is pending, revoked or expired with zero grants. A claim left by a process that stopped lapses after
``CLAIM_SECONDS`` and is settled the same way by the next request that meets it: the invitee's, or the barn's list,
editor, revoke or resend (``release_lapsed``). A request never outlives its claim: accept runs under a
``REQUEST_SECONDS`` bound, and the settle on its way out under ``SETTLE_SECONDS``, together no longer than the claim;
each ``granting()`` call renews the claim, so no other request
can settle a claim while its holder may still write; a settle by anyone else matches the claim only as it read it
lapsed, so a renewal meanwhile keeps it its holder's. The settle on the way out is shielded from cancellation.

The claim itself (``accept_claim``) is never shown to the sender or the invitee (``invitation_operations``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, NoReturn, Optional
from uuid import uuid4

import anyio
from bson.errors import InvalidDocument
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import WriteError

logger = logging.getLogger(__name__)

PENDING = "pending"
ACCEPTING = "accepting"
CLAIM_FIELD = "accept_claim"
# Founder, 24 Dec 2026: a parent or guardian declined a minor's waiting accept (core.guardian_first_joins).
DECLINED = "declined"
DECLINED_WORDS = "This invitation didn't go ahead. The barn can send a new one."
CLAIM_SECONDS = 300   # an acceptance takes well under a second; this only bounds a claim left by a stopped process
REQUEST_SECONDS = 240   # accept is stopped before its claim could lapse, and then settles its own claim
SETTLE_SECONDS = CLAIM_SECONDS - REQUEST_SECONDS   # that settle's own bound: request and settle fit inside the claim

# The answer to an accept that can't go ahead: revoked, already accepted, being accepted, or its claim lost. One
# answer for all of them, as #1616 asks (a failed claim answers as a revoked invitation does). Someone who already
# joined, or whose other attempt is joining them, signs in; anyone else asks for a new invitation.
NO_LONGER_VALID = {"code": "invitation_no_longer_valid",
                   "message": "This invitation can't be used now. If you've already joined, sign in. "
                              "If not, ask the person who invited you to send a new one."}
# The barn's revoke or resend of an invitation an acceptance holds right now: it is accepted or given back within
# CLAIM_SECONDS at most (under a second unless a process stopped).
BEING_ACCEPTED = ("This invitation is being accepted, so it can't be changed now. "
                  "Refresh in a few minutes to see whether they joined.")
# The invitation page, for a link an acceptance holds right now.
BEING_ACCEPTED_HERE = "This invitation is being accepted right now. Try again in a few minutes."


def _refused(exc: Optional[BaseException]) -> bool:
    """An error that says the write did not and will not land: the database refused that one document (a write error
    it doesn't label retryable), or the document never left this process (invalid or too large). Anything else, a
    server error included, can follow a write that was applied: a retried write, a write concern error, a mongos that
    lost the shard's reply."""
    if isinstance(exc, InvalidDocument):
        return True
    # Current servers never label a single-document write error retryable; the label check is kept as a guard.
    return isinstance(exc, WriteError) and not exc.has_error_label("RetryableWriteError")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)   # BSON dates come back naive, in UTC


def claim_lapsed(row: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """An ``accepting`` invitation whose claim has lapsed: whoever meets it next settles it."""
    if row.get("status") != ACCEPTING:
        return False
    until = _as_utc((row.get(CLAIM_FIELD) or {}).get("until"))
    return until is None or until <= (now or _now())


def closed_answer(status: Optional[str]) -> HTTPException:
    """What the invitation page says about a link it can't open now: one an acceptance holds opens again shortly."""
    if status == ACCEPTING:
        return HTTPException(409, BEING_ACCEPTED_HERE)
    if status == DECLINED:   # a parent or guardian declined it (core.guardian_first_joins): no who or why
        return HTTPException(410, DECLINED_WORDS)
    return HTTPException(410, f"This invitation is {status}")


async def wrote_access(db, invite_id: str) -> bool:
    """Whether accepting this invitation wrote any access: an account it made, an account it moved into its barn,
    or a membership from it. Every grant step comes after one of these."""
    from core.account_memberships import MEMBERSHIP_COLLECTION
    if await db.users.find_one({"$or": [{"via_invite_id": invite_id}, {"joined_via_invite_id": invite_id}]},
                               {"_id": 0, "id": 1}):
        return True
    return bool(await db[MEMBERSHIP_COLLECTION].find_one({"invite_id": invite_id}, {"_id": 0, "id": 1}))


_ANY = object()


async def settle(db, invite_id: str, claim_id: Optional[str], *, seen_until: Any = _ANY,
                 give_back: bool = True) -> Optional[str]:
    """Settle the unfinished acceptance holding ``claim_id`` on what it wrote, as the module docstring says. Returns
    the invitation's status after (``accepted``, ``pending``, or ``accepting`` if it was left to lapse), or ``None``
    if that claim no longer holds it.

    ``seen_until``: the claim's deadline as a settle by anyone but its holder read it lapsed; only that claim, not
    one its holder renewed meanwhile, is settled. ``give_back=False``: a grant write may have been sent, so a claim
    with no access visible yet is left to lapse rather than given back."""
    held = {"id": invite_id, "status": ACCEPTING, f"{CLAIM_FIELD}.id": claim_id}
    if seen_until is not _ANY:
        held[f"{CLAIM_FIELD}.until"] = seen_until   # None matches a claim with no deadline, as claim_lapsed reads it
    row = await db.invites.find_one(held, {"_id": 0})
    if row is None:
        return None
    claim = row.get(CLAIM_FIELD) or {}
    if claim.get("granted") is True and await wrote_access(db, invite_id):
        fields = {"status": "accepted", "accepted_incomplete": True, "accepted_at": _now().isoformat(),
                  "accepted_user_id": claim.get("user_id")}
        if (await db.invites.update_one(held, {"$set": fields, "$unset": {CLAIM_FIELD: ""}})).matched_count != 1:
            return None
        from core import audit
        await audit.record(action="invite.accepted", user={"id": claim.get("user_id")}, barn_id=row.get("barn_id"),
                           actor_role=row.get("role"), resource_type="invite", resource_id=invite_id,
                           metadata={"role": row.get("role"), "incomplete": True})
        return "accepted"
    if not give_back:
        return ACCEPTING
    result = await db.invites.update_one(held, {"$set": {"status": PENDING}, "$unset": {CLAIM_FIELD: ""}})
    return PENDING if result.matched_count == 1 else None


async def settle_lapsed(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """If ``row`` is held by a lapsed claim, settle it; return the invitation as it now stands on the same link, or
    ``None`` if a resend replaced the link meanwhile (the old link is then no link at all)."""
    if not claim_lapsed(row):
        return row
    claim = row.get(CLAIM_FIELD) or {}
    await settle(db, row["id"], claim.get("id"), seen_until=claim.get("until"))
    return await db.invites.find_one({"id": row["id"], "token_hash": row.get("token_hash")}, {"_id": 0})


async def release_lapsed(db, scope: Dict[str, Any], batch: int = 100) -> None:
    """Settle every invitation in ``scope`` held by a lapsed claim (a process that stopped), so none waits: in
    batches, each row tried once, however many the barn's list or editor will show."""
    now, tried = _now(), []
    while True:
        rows = await db.invites.find(
            {"$and": [scope, {"status": ACCEPTING}, {"id": {"$nin": tried}},
                      {"$or": [{f"{CLAIM_FIELD}.until": {"$lte": now}}, {f"{CLAIM_FIELD}.until": None}]}]},
            {"_id": 0}).to_list(batch)
        for row in rows:
            tried.append(row.get("id"))
            try:
                await settle_lapsed(db, row)
            except Exception:   # one row that can't be settled now never stops the barn's list, revoke or resend
                logger.exception("invite_acceptance: could not settle the lapsed claim on invitation %s", row.get("id"))
        if len(rows) < batch:
            return


async def expire(db, invite_id: str, seen_expires_at: str, claim_id: Optional[str] = None) -> Optional[str]:
    """Mark an invitation whose deadline (``seen_expires_at``, as the caller read it) has passed ``expired``: while
    pending with that same deadline (a resend since gave it a new one), or held by the caller's own claim before
    anything was granted. Returns its status after. Never a revoked or accepted one."""
    if (await db.invites.update_one({"id": invite_id, "status": PENDING, "expires_at": seen_expires_at},
                                    {"$set": {"status": "expired"}})).matched_count:
        return "expired"
    if claim_id is not None and (await db.invites.update_one(
            {"id": invite_id, "status": ACCEPTING, f"{CLAIM_FIELD}.id": claim_id},
            {"$set": {"status": "expired"}, "$unset": {CLAIM_FIELD: ""}})).matched_count:
        return "expired"
    row = await db.invites.find_one({"id": invite_id}, {"_id": 0, "status": 1})
    return row.get("status") if row else None


async def refuse_change(db, scope: Dict[str, Any], otherwise: HTTPException) -> NoReturn:
    """The barn's revoke or resend can't change the invitation: say that an acceptance holds it, or else answer as
    that route always has (``otherwise``)."""
    row = await db.invites.find_one(scope, {"_id": 0, "status": 1})
    if row and row.get("status") == ACCEPTING:
        raise HTTPException(409, BEING_ACCEPTED)
    raise otherwise


class Acceptance:
    """One accept request's claim on one invitation. Use as ``async with``: on the way out an unfinished claim is
    settled (given back, or accepted incomplete), as the module docstring says."""

    def __init__(self, db) -> None:
        self.db = db
        self.invite_id: Optional[str] = None
        self.claim_id: Optional[str] = None
        self._deadline: Optional[datetime] = None
        self._seen_expires_at: Optional[str] = None
        self._granting = False
        self._sent = False   # a grant write was sent: granting() returned, and the write follows it at once
        self._finished = False

    async def claim(self, invite: Dict[str, Any]) -> Dict[str, Any]:
        """Claim the pending ``invite`` for this request, on the link that was read, or answer as a revoked
        invitation does. Returns the invitation as claimed, which is what accept checks and grants."""
        now, claim_id = _now(), uuid4().hex
        # Known before the write is sent, so a write that lands without its acknowledgement is still given back.
        self.invite_id, self.claim_id = invite["id"], claim_id
        row = await self.db.invites.find_one_and_update(
            {"id": invite["id"], "token_hash": invite.get("token_hash"), "status": PENDING},
            {"$set": {"status": ACCEPTING,
                      CLAIM_FIELD: {"id": claim_id, "at": now, "until": now + timedelta(seconds=CLAIM_SECONDS)}}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER,
        )
        if row is None:
            self.claim_id = None   # nothing was claimed, so there is nothing to give back
            raise HTTPException(410, NO_LONGER_VALID)
        self._seen_expires_at = row.get("expires_at")
        try:
            deadline = datetime.fromisoformat(row["expires_at"])
            self._deadline = deadline if deadline.tzinfo else deadline.replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            self._deadline = None
        return row

    async def granting(self, user_id: str) -> None:
        """Called just before each write that grants access (a new account, then the membership), for the account
        being accepted. Records it on the claim and renews the claim; if the claim is no longer this request's,
        nothing more is written. Before the first of them the deadline is judged again: an invitation that expired
        while it was being checked is expired, with nothing granted; once granting has begun, the acceptance completes."""
        if not self._granting and self._deadline is not None and _now() > self._deadline:
            await expire(self.db, self.invite_id, self._seen_expires_at, self.claim_id)
            raise HTTPException(410, "Invitation expired")
        self._granting = True   # from here an unfinished claim is settled on what exists, even if this is unconfirmed
        result = await self.db.invites.update_one(self.held(), {"$set": {
            f"{CLAIM_FIELD}.granted": True, f"{CLAIM_FIELD}.user_id": user_id,
            f"{CLAIM_FIELD}.until": _now() + timedelta(seconds=CLAIM_SECONDS)}})
        if result.matched_count != 1:
            raise HTTPException(410, NO_LONGER_VALID)
        self._sent = True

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
        if exc_type is None and self._granting:
            logger.warning("invite_acceptance: invitation %s left after granting without its last write", self.invite_id)
        try:
            # A cancelled request still settles its claim (the shield), within its own bound: a database that stops
            # answering can't hold the request past its claim, which then lapses and is settled by the next request.
            with anyio.CancelScope(shield=True), anyio.fail_after(SETTLE_SECONDS):
                # What was written decides: accepted (incomplete) if granting was recorded and left access behind;
                # left to lapse if a grant write was sent and may still land; otherwise pending again (a refusal, a
                # claim whose write landed without its acknowledgement, or a grant write never sent or refused).
                may_land = self._sent and not _refused(exc)
                await settle(self.db, self.invite_id, self.claim_id, give_back=not may_land)
        except Exception:   # never hide the failure that brought us here; an unsettled claim lapses and is settled
            logger.exception("invite_acceptance: could not settle the claim on invitation %s", self.invite_id)
        return False
