"""FF-28-R008 PR 2: block and unblock, from the participant inbox. Dormant.

Behind ``COMMS_FEATURES=contact_blocks``: with the switch off every route answers 404 and reads nothing.

* ``GET /contact-blocks`` lists the blocks you made in your active barn, newest first, and names that barn. Each has
  the blocked person's name, when you blocked them, and whether the block applies now. A barn owner or manager, or a trainer with an
  agreement with you or assigned to your horse, can never be blocked. So a block of someone who has since gained such
  a ground doesn't apply while it lasts (the check runs at send, core/contact_blocks.py).
* ``POST /contact-blocks`` ``{conversation_id, message_id}`` blocks the author of a message you received there, read
  through the inbox's own current-authority rules. It takes no user id, so it can't be used to learn who belongs to a
  barn, and it reaches only someone who has written to you. Someone who can't be blocked now is refused, with words
  saying why. A provider's message (G-096) is answered as a message the thread doesn't hold (``inbox.deny``).
* ``DELETE /contact-blocks/{id}`` removes your own block.
* The thread view (``GET /messages/conversation``, core/participant_inbox.py) offers Block on the messages you
  received, except in a provider's thread, and says whom you've blocked, through ``mark_thread``.

Founder CM-02: "adults may block other barn members, and staff". The inbox's own context (``current_context``) turns
away a minor or a rider with no age on file, as it does for reading, and the account is then held to billing's adult
rule too (``is_minor_account``), which refuses an unknown or non-canonical age the inbox lets through (review 2). Each
change is one transaction that also writes both people's contact gates (core/contact_gates.py). Nothing here audits
or notifies anyone: a block stays between the blocker and the record.

With the switch off the switch is read first, before sign-in and before the body, and a catch-all answers any other
method or path at or under /contact-blocks, so nothing answers but 404. The routes are in the API schema only when the
switch is on at boot.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.routing import Match
from pydantic import BaseModel, Field, ValidationError
from pymongo.errors import PyMongoError

from core import contact_blocks, contact_gates
from core import participant_inbox as inbox

logger = logging.getLogger(__name__)
PRIVATE = inbox.PRIVATE_HEADERS
NOT_ALLOWED = {"code": "CONTACT_BLOCK_NOT_ALLOWED",
               "message": "Barn owners and managers, and trainers who have an agreement with you or are assigned to "
                          "your horse, can't be blocked."}
LISTED = 500   # the most blocks one list shows; ``complete`` says whether there are more
UNCONFIRMED = {"code": "CONTACT_BLOCK_UNCONFIRMED",
               "message": "We couldn't confirm that change. Check your blocked list before trying again."}


class _AnyMethod(APIRoute):
    """Takes every method, so a method no route here takes is answered 404 by the catch-all, after the switch and the
    facility gate, never 405 with the methods named (review 3). FastAPI keeps the class through include_router."""

    def matches(self, scope):
        match, child = super().matches(scope)
        return (Match.FULL if match == Match.PARTIAL else match), child

    async def handle(self, scope, receive, send):
        await self.app(scope, receive, send)


class BlockIn(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=256)
    message_id: str = Field(min_length=1, max_length=256)


def switched_on() -> None:
    """Mounted ahead of the facility gate (server.py), so it runs before sign-in and before the body (review 1)."""
    if not contact_blocks.enabled():
        raise HTTPException(404, "Not Found")


async def adult_here(db, user) -> bool:
    """Billing's adult rule, on the account as stored now: an unknown or non-canonical age the inbox lets through is not
    an adult's (review 2)."""
    from core.billing_access import is_minor_account
    from routes.adulthood import rider_age_missing
    fresh = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    return bool(fresh) and not is_minor_account(fresh) and not rider_age_missing(fresh)


async def _context(db, user) -> Dict[str, Any]:
    """The inbox's own current context (a participant role, current here, not a minor), held to an adult account."""
    context = await inbox.current_context(db, user)
    if context is None:
        inbox.deny()
    if not await adult_here(db, user):
        raise HTTPException(403, "Blocking is available to adult accounts.", headers=PRIVATE)
    return context


async def _body(request: Request) -> BlockIn:
    try:
        return BlockIn.model_validate(await request.json())
    except (ValueError, ValidationError):
        raise HTTPException(422, "Choose a message you received.", headers=PRIVATE) from None


async def _transact(db, work):
    try:
        return await contact_blocks.in_transaction(db, work)
    except (PyMongoError, contact_gates.GateUnavailable):
        raise HTTPException(503, UNCONFIRMED, headers=PRIVATE) from None


async def _view(db, barn_id: str, user_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    blocked = row["blocked_user_id"]
    person = await db.users.find_one({"id": blocked}, {"_id": 0, "full_name": 1}) or {}
    applies = not await contact_blocks.unblockable(db, barn_id=barn_id, sender_id=blocked, recipient_id=user_id)
    return {"id": row["id"], "name": inbox.safe_name(person.get("full_name")), "blocked_at": row.get("created_at"),
            "in_effect": applies}


async def mark_thread(db, user: Dict[str, Any], context: Dict[str, Any], conversation: Dict[str, Any]) -> None:
    """The thread view's Block (``GET /messages/conversation``). With the switch on and an adult's account it offers
    Block (``capabilities.block``), and marks each message whose author this reader has blocked in this barn
    (``author.blocked``). That is the reader's own record, so it tells them nothing new; whether an author can be
    blocked isn't worked out here, and POST answers that in its own words. A provider's thread (G-096) gets neither,
    and POST answers it with ``inbox.deny``. With the switch off nothing is read or changed."""
    if not contact_blocks.enabled():
        return
    received = [m for m in conversation["messages"] if not m["author"]["is_self"]]
    try:
        if not await adult_here(db, user):
            return
        # G-096: Block isn't offered on a provider's message, and POST answers one as it answers a message the thread
        # doesn't offer.
        root = await db.messages.find_one({"id": conversation["conversation_id"], "barn_id": context["barn_id"]},
                                          {"_id": 0, "visibility": 1, "provider_message": 1})
        if root and inbox.provider_sent(root):
            return
        authors: Dict[str, Any] = {}
        blocked: set = set()
        if received:
            barn = context["barn_id"]
            rows = await db.messages.find({"id": {"$in": [m["id"] for m in received]}, "barn_id": barn},
                                          {"_id": 0, "id": 1, "from_user_id": 1}).to_list(len(received) + 1)
            authors = {row["id"]: row.get("from_user_id") for row in rows}
            named = sorted({author for author in authors.values() if isinstance(author, str) and author})
            blocked = {row["blocked_user_id"] for row in await db[contact_blocks.BLOCKS].find(
                {"barn_id": barn, "blocker_user_id": user["id"], "blocked_user_id": {"$in": named}},
                {"_id": 0, "blocked_user_id": 1}).to_list(len(named) + 1)}
    except PyMongoError as exc:
        # The block state is extra on a thread: unread, the thread still reads, with no Block and no mark, so an
        # unknown state never shows as "not blocked" (CodeRabbit on #2075). Every send checks blocks itself.
        logger.warning("contact blocks unreadable for a thread view: %s", type(exc).__name__)
        return
    conversation["capabilities"]["block"] = True
    for message in received:
        if authors.get(message["id"]) in blocked:
            message["author"]["blocked"] = True


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["contact-blocks"], dependencies=[Depends(switched_on)],
                       include_in_schema=contact_blocks.enabled())

    @router.get("/contact-blocks")
    async def my_contact_blocks(user=Depends(get_current_user)):
        context = await _context(db, user)
        rows = await db[contact_blocks.BLOCKS].find(
            {"barn_id": context["barn_id"], "blocker_user_id": user["id"]}, {"_id": 0}
        ).sort([("created_at", -1), ("id", -1)]).to_list(LISTED + 1)
        blocks = [await _view(db, context["barn_id"], user["id"], row) for row in rows[:LISTED]
                  if contact_blocks._id(row.get("id")) and contact_blocks._id(row.get("blocked_user_id"))]
        # The newest LISTED, never cut short without saying so (CodeRabbit on #1905). Blocks are per barn, so it names
        # the barn it lists, in the inbox's own words for it (Identity's answer on #1672, 7733470436).
        return JSONResponse({"blocks": blocks, "complete": len(rows) <= LISTED, "barn": context["label"]},
                            headers=PRIVATE)

    @router.post("/contact-blocks")
    async def block_an_author(request: Request, user=Depends(get_current_user)):
        context = await _context(db, user)
        body = await _body(request)
        barn = context["barn_id"]
        roots = await db.messages.find({"id": body.conversation_id, "barn_id": barn}, {"_id": 0}).to_list(2)
        if len(roots) != 1:
            inbox.deny()
        shown = await inbox.project(db, user, context, roots[0])
        if body.message_id not in {m.get("id") for m in shown.get("messages") or []}:
            inbox.deny()
        if inbox.provider_sent(roots[0]):   # G-096: not offered on a provider's message, as the thread view shows
            inbox.deny()
        found = await db.messages.find({"id": body.message_id, "barn_id": barn},
                                       {"_id": 0, "from_user_id": 1}).to_list(2)
        if len(found) != 1:
            inbox.deny()
        author = found[0].get("from_user_id")
        if author == user["id"]:
            raise HTTPException(422, "You can't block yourself.", headers=PRIVATE)

        async def work(session):
            if await contact_blocks.unblockable(contact_blocks.reads_in(db, session), barn_id=barn,
                                                sender_id=author, recipient_id=user["id"]):
                raise HTTPException(409, NOT_ALLOWED, headers=PRIVATE)
            return await contact_blocks.block(db, barn_id=barn, blocker_user_id=user["id"], blocked_user_id=author,
                                              session=session)
        row = await _transact(db, work)
        try:
            view = await _view(db, barn, user["id"], row)
        except PyMongoError:
            # The block committed, but reading it back failed: the same 503, which says the change isn't confirmed,
            # never that it was undone (CodeRabbit on #1905).
            raise HTTPException(503, UNCONFIRMED, headers=PRIVATE) from None
        return JSONResponse({"block": view}, headers=PRIVATE)

    @router.delete("/contact-blocks/{block_id}")
    async def unblock(block_id: str, user=Depends(get_current_user)):
        context = await _context(db, user)
        done = await _transact(db, lambda session: contact_blocks.unblock(
            db, barn_id=context["barn_id"], blocker_user_id=user["id"], block_id=block_id, session=session))
        if not done:
            raise HTTPException(404, "This block isn't on your list.", headers=PRIVATE)
        return JSONResponse({"unblocked": True}, headers=PRIVATE)

    # Last: any other method or path at or under /contact-blocks is not found (reviews 2 and 3: no 405 naming the
    # methods, no redirect for a trailing slash, nothing claimed beyond the prefix).
    async def no_such_contact_block_route():
        raise HTTPException(404, "Not Found")
    for path in ("/contact-blocks", "/contact-blocks/{rest:path}"):
        router.add_api_route(path, no_such_contact_block_route, methods=["GET"], include_in_schema=False,
                             route_class_override=_AnyMethod)

    return router
