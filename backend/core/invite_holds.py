"""C47's silent hold for invitations (founder 29; lead rulings, 15 Nov 2026). Behind ``COMMS_FEATURES=minor_sender_policy``.

An invitation's accept link acts as the invitee, so none is mailed to a minor's address, at any age. The sender must
not be able to tell which addresses those are, so while the policy is on, for every address:

- create and resend answer before any mail is sent (the mail, its send record and the guardian notice run after the
  response), so the status, body and timing are the same;
- a known minor's account (``minor_communication.resolve_minor_recipients``: any minor, under 13 included, or a student
  of unknown age) gets no accept mail. Its send is recorded as ``held_for_guardian``, and its guardians get a link-free
  notice that the barn should invite the rider through them;
- what a sender sees of a send collapses to one true word: a held invite, a sent one and an unknown result all read
  ``saved`` ("Invitation saved"), never "sent". A send that really happened and failed still reads as failed ("Not
  delivered"). A held invite has no send, so it never reads as failed, and neither does an adult's that reached its
  inbox; the difference only appears when a real send fails, which says nothing about age.

Known limit: a sender who already knows an address cannot receive mail would see "saved" where a failure was expected,
for a held one. Full delivery results stay on the row for support and the audit log. With the policy off, nothing here
changes anything.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import uuid
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)

SAVED = "saved"
HELD = "held_for_guardian"
FAILED = frozenset({"error", "failed"})
# The provider refused the send (mailer answers "sandbox" for a rejected send from an unverified domain). That send
# really happened and failed, so while the policy is on its word stays in every environment, like a failure's: a held
# invite never reaches the provider, so it never reads "sandbox" either.
REFUSED = frozenset({"sandbox"})
# Never handed to the provider. Outside APP_ENV=production its word stays, for whoever is testing locally. Under
# APP_ENV=production, which staging runs too, it reads "saved": mail to a reserved test domain
# (mailer.reserved_test_domain) answers dev_logged there, and an adult's showing it while a held minor's reads "saved"
# would tell the two apart.
NOT_SENT_OUTSIDE_PRODUCTION = frozenset({"dev_logged"})

# What a sender reads of each send. A real send also records the provider's message id, which a held one has none of,
# so anything beyond these would tell the two apart (review of this change, 15 Nov 2026).
PUBLIC_SEND_FIELDS = ("status", "resend")   # not "at" either: a real send is stamped after the provider answers
# Every send entry opened while the policy is on carries this, held or not (``open_send``), so turning the policy off
# later never sets those rows apart from each other (review of #1516).
MARKER = "hold_policy"
# The entry written before the answer, for every address, and settled by the task after it: when a row's send appears,
# and how many it has, are then the same whether the address is held, mailed or unknown (second review of #1516).
QUEUED = "queued"
SEND_ID = "send_id"

_PENDING: Set["asyncio.Task[Any]"] = set()
# Sends a request asked to start, held until its whole response has been sent (``SendsAfterResponse``). Outside a
# request with that middleware (a test's own app, a job), a send starts when asked.
_HELD_FOR_RESPONSE: "contextvars.ContextVar[Optional[list]]" = contextvars.ContextVar("invite_sends_after_response",
                                                                                     default=None)


def in_effect() -> bool:
    from core.minor_sender_policy import in_effect as policy_in_effect  # call time: harnesses stub core modules
    return policy_in_effect()


async def is_minor_address(db: Any, email: str) -> bool:
    """Whether the address belongs to an account C47 treats as a minor. A failed check holds the invitation."""
    try:
        user = await db.users.find_one({"email": str(email or "").strip().lower()}, {"_id": 0, "id": 1})
        uid = str((user or {}).get("id") or "")
        if not uid:
            return False
        from core.minor_communication import resolve_minor_recipients
        return bool(await resolve_minor_recipients(db, barn_id="primary", user_ids=[uid]))
    except Exception:  # noqa: BLE001 - fail closed: the invitation is kept and not mailed
        logger.exception("invite hold: the address could not be classified; holding the invitation")
        return True


async def open_send(collection: Any, flt: Dict[str, Any], *, at: str, resend: bool = False) -> str:
    """Before the answer: push this address's send entry, marked and queued. The task after the answer settles it."""
    send_id = uuid.uuid4().hex
    entry = {SEND_ID: send_id, "at": at, "status": QUEUED, MARKER: True, **({"resend": True} if resend else {})}
    await collection.update_one(flt, {"$push": {"sends": entry}})
    return send_id


async def write_send(collection: Any, flt: Dict[str, Any], send_id: Optional[str], entry: Dict[str, Any],
                     also_set: Optional[Dict[str, Any]] = None) -> None:
    """Record a send's result: settle the entry opened before the answer, or, with the policy off, push a new one."""
    if send_id is None:
        update: Dict[str, Any] = {"$push": {"sends": entry}}
        if also_set:
            update["$set"] = dict(also_set)
        await collection.update_one(flt, update)
        return
    sets = {f"sends.$[s].{k}": v for k, v in entry.items()}
    sets.update(also_set or {})
    await collection.update_one(flt, {"$set": sets}, array_filters=[{f"s.{SEND_ID}": send_id}])


def public_invite(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a sender reads of an invitation while the policy is on: each send's status collapsed, and no hold marker."""
    if row is None:
        return row
    def marked(s: Dict[str, Any]) -> bool:
        return bool(s.get(MARKER)) or s.get("status") == HELD
    raw_sends = [s for s in (row.get("sends") or []) if isinstance(s, dict)]
    on = in_effect()
    if not on and not row.get(HELD) and not any(marked(s) for s in raw_sends):
        return row   # the policy off and no send written under it: today's row, unchanged
    out = {k: v for k, v in row.items() if k != HELD}
    from core.config import is_production  # call time: harnesses stub core modules
    shows_not_sent = on and not is_production()

    def collapse(s: Dict[str, Any]) -> Dict[str, Any]:
        status = s.get("status")
        kept = (status in FAILED or (on and status in REFUSED)
                or (shows_not_sent and status in NOT_SENT_OUTSIDE_PRODUCTION))
        word = status if kept else SAVED
        return {"status": word, **({"resend": True} if s.get("resend") else {})}
    out["sends"] = [collapse(s) if (on or marked(s)) else s for s in raw_sends]
    return out


class RenderFailedUnderPolicy(RuntimeError):
    """A send opened under the policy whose template failed to render (the mailer answers "error" with reason
    "render_failed"; nothing reached the provider). It is raised so ``classify_and_send`` settles it as any send that
    raised: "unknown", which reads "saved", with its claim still spent, as before the mailer answered render failures
    (FF-29-R007 review). Settled as a failure it would read "Not delivered" with its claim given back for every address
    the policy does not hold, while a held minor's reads "saved" and stays counted: a broken template would show the
    sender which addresses are a minor's. A provider's refusal happened at the provider and still reads as failed."""


def raise_if_render_failed(mail: Any, send_id: Optional[str], invite_id: Optional[str] = None) -> None:
    """Call with the mailer's answer before anything is settled. ``send_id`` is the entry ``open_send`` wrote: a send
    under the policy. None (the policy off) changes nothing: the failure is recorded and its claim given back.
    Under the policy it logs one error line for operators (the Care and Safety owner's condition on Q1): the
    invitation's and the send's ids and the reason, never an address, a name or the template's text, so a broken
    template doesn't fail silently. ``classify_and_send`` then settles it without a second line."""
    if send_id is not None and isinstance(mail, dict) and mail.get("reason") == "render_failed":
        logger.error("invite hold: a template failed to render under the minor sender policy, settled as unknown; "
                     "invite_id=%s send_id=%s reason=render_failed", invite_id, send_id)
        raise RenderFailedUnderPolicy("invite hold: the template failed to render; nothing reached the provider")


async def classify_and_send(db: Any, email: str, hold: Any, send: Any, record_unknown: Any) -> None:
    """After the response: decide the hold, then send or hold, settling the entry ``open_send`` wrote. Nothing about the
    address is read before the answer, so an adult's answer and a minor's take the same time. A send that raises is
    recorded as unknown (it may have gone)."""
    if await is_minor_address(db, email):
        await hold()
        return
    try:
        await send()
    except RenderFailedUnderPolicy:
        await record_unknown()   # logged once already, with its ids (raise_if_render_failed): no traceback line too
    except Exception:
        await record_unknown()
        raise


def without_settlement(row: Dict[str, Any]) -> Dict[str, Any]:
    """A stored row as a compare-and-set predicate, less what a send settling after the answer writes (the send
    entries and the hold flag), so that settlement is never taken for an edit of the invitation (CodeRabbit, #1516)."""
    return {k: v for k, v in row.items() if k not in ("sends", HELD, "_id")}


def after_response(coro: Any) -> None:
    """Start the send once the response has been sent. Inside a request (``SendsAfterResponse``) it waits for the last
    body chunk, so nothing the send does, the age check included, can change when any response finishes, an editor
    command's included (CodeRabbit on #1516). The handler calls this last as well. ``None``: nothing to send."""
    if coro is None:
        return
    held = _HELD_FOR_RESPONSE.get()
    if held is not None:
        held.append(coro)
        return
    _start(coro)


def _start(coro: Any) -> None:
    """The task is kept until it ends, a failure is logged, and shutdown drains it (core/lifespan). It runs with no
    request's list in its context: anything it asks to send starts when asked, never into a list already released
    (review of #1537)."""
    context = contextvars.copy_context()
    context.run(_HELD_FOR_RESPONSE.set, None)
    task = asyncio.get_running_loop().create_task(coro, context=context)
    _PENDING.add(task)

    def _done(t: "asyncio.Task[Any]") -> None:
        _PENDING.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.error("invite hold: the send after the response failed", exc_info=t.exception())

    task.add_done_callback(_done)


async def drain() -> None:
    """Wait for the sends started after their responses (tests)."""
    while _PENDING:
        await asyncio.gather(*list(_PENDING), return_exceptions=True)


class SendsAfterResponse:
    """Pure ASGI: holds the invitation sends a request starts until its response's last body chunk has gone out, then
    starts them. A request that ends without one (an error, a disconnect) starts them when it ends, so a queued entry
    never stays unsettled. Installed just inside ``ClientIpMiddleware``, which passes the body through unchanged."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or _HELD_FOR_RESPONSE.get() is not None:
            await self.app(scope, receive, send)   # not HTTP, or an outer holder already waits for this response
            return
        held: list = []
        token = _HELD_FOR_RESPONSE.set(held)

        def release() -> None:
            while held:
                _start(held.pop(0))

        async def send_then_release(message):
            await send(message)
            if message.get("type") == "http.response.body" and not message.get("more_body", False):
                release()
        try:
            await self.app(scope, receive, send_then_release)
        finally:
            _HELD_FOR_RESPONSE.reset(token)
            release()


def hold_outside_error_handler(app) -> None:
    """Wrap the app's whole built stack in ``SendsAfterResponse``, Starlette's ``ServerErrorMiddleware`` included, so the
    500 that middleware writes for an unhandled error is the last chunk a send waits for too (CodeRabbit on #1516; lead
    ruling, 15 Nov 2026). The in-stack ``SendsAfterResponse`` then steps aside for it. Starlette builds the stack on the
    first request, from ``build_middleware_stack``."""
    build = app.build_middleware_stack
    app.build_middleware_stack = lambda: SendsAfterResponse(build())
