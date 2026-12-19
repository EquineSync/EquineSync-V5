"""POST /api/assistant/chat: one question to the in-app AI assistant (FD-2026-12-18-01, step 1b).

Behind ``AI_FEATURES=assistant_chat``. With it off a POST whose body is valid JSON answers 404 before sign-in is
read, and nothing from ``core/assistant`` (or the SDK) is imported: this module imports it inside the handlers.

In order, before anything is sent:

1. ``switch_on``, then the facility guard (``PRODUCT_FACILITY_DEPS``, given where server.py mounts the router). The
   route is not one of the reads a read-only barn may still POST (``core.tenancy.ALLOWED_WHILE_READ_ONLY``): every
   question spends against one shared monthly provider limit, so whoever the guard holds to a read-only barn (for
   nonpayment, or after a free period that ended unpaid) gets its usual refusal, before any count or call.
2. Who may ask (``core.assistant.access``): 403 with the assistant's own notice, ``access.NOT_AVAILABLE``.
3. ``payer``: the barn must be one that may spend a question. Refused: an account in its own private workspace, an
   account whose stored barn is none and who holds no active membership in the barn (never the sign-in's "primary"
   default alone), a barn with no record, a barn read-only or restricted for nonpayment, and a sign-up barn that never paid or whose
   free period ended unpaid, whatever the role. A barn read that fails raises, before anything is reserved.
4. The body's shape: the question (at most ``MAX_QUESTION_CHARS``) and earlier turns as plain text only, roles user
   or assistant, at most ``MAX_EARLIER_TURNS`` and ``MAX_EARLIER_CHARS`` in all, starting with the person's own turn.
   Anything else is a 422. The client never sends tool calls or tool results, so it cannot write a record into the
   conversation.
5. A key (``core.assistant.provider``): 503 without one.
6. The young riders' names for the person's barn, then one question reserved against the person's and the barn's day
   (``core.assistant.counters``): 429 when either is full, with the reset time.

The person is the one ``get_current_user`` resolved, with the barn their X-Active-Barn named; the tool requests carry
the same headers (core/assistant/runner), so they read the same barn. The answer, its sources and what was withheld
come back; the text is never logged.
"""
from __future__ import annotations

from typing import List, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core import ai_features

MAX_QUESTION_CHARS = 2000
MAX_EARLIER_TURNS = 10
MAX_EARLIER_CHARS = 16000
NOT_SET_UP = "The AI assistant isn't set up yet."
# A barn that never paid (core/paywall_gate's barn rule), to someone in it who is not its management: the sentence the
# app's free-period banner shows anyone who cannot choose the plan themselves (components/AppShell.jsx).
UNPAID_BARN = "Ask the account owner to choose a plan."
# Its own code, in the header the free period's refusal uses (core/paywall_gate.REFUSAL_CODE_HEADER), so a screen can
# tell a barn that never paid from one whose free period ended.
UNPAID_BARN_CODE = "unpaid_barn"


async def _holds_membership(db, user, barn_id) -> bool:
    """An active facility membership in the barn, read as core/active_barn reads one for X-Active-Barn (its own
    filter: active, a facility, a current role, not the users-row mirror), with no barn excluded as home (the
    ``barn_id`` of None). A failed read raises."""
    from core.active_barn import _other_memberships
    held = await _other_memberships(db, {**user, "barn_id": None}, strict=True)
    return any(m["barn_id"] == barn_id for m in held)
# The numbers are core.assistant.counters.PERSON_DAILY and BARN_DAILY (a test holds them equal); that module is not
# imported here, so with the switch off nothing from core/assistant is.
DAILY_LIMIT = {
    "person": "You've asked today's 30 questions. You can ask again after the daily reset.",
    "barn": "This barn has asked today's 300 questions. You can ask again after the daily reset.",
}


def switch_on() -> None:
    if not ai_features.enabled(ai_features.ASSISTANT_CHAT):
        raise HTTPException(404, "Not Found")


SWITCH = Depends(switch_on)


class EarlierTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=MAX_EARLIER_CHARS)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    earlier: List[EarlierTurn] = Field(default_factory=list, max_length=MAX_EARLIER_TURNS)

    @model_validator(mode="after")
    def _a_conversation(self):
        if not self.question.strip():
            raise ValueError("Ask a question.")
        if any(not turn.text.strip() for turn in self.earlier):
            raise ValueError("An earlier turn is empty.")
        if sum(len(turn.text) for turn in self.earlier) > MAX_EARLIER_CHARS:
            raise ValueError("The earlier turns are too long.")
        if self.earlier and self.earlier[0].role != "user":
            raise ValueError("The conversation must start with a question.")
        return self


def build_router(*, db, get_current_user):
    router = APIRouter(prefix="/assistant", tags=["assistant"])

    async def asker(user=Depends(get_current_user)):
        from core.assistant.access import require_may_ask
        require_may_ask(user)
        return user

    async def payer(user=Depends(asker)):
        """A question spends the barn's day and the one shared provider limit, so the barn must be one that may spend.
        Refused, in this order:

        - an account in its own private workspace (core/barn_joining.in_private_workspace, the field sign-up sets):
          NOT_AVAILABLE before any barn is read, whether or not billing has since written a barn record for it.
          Whether a private workspace may ask is decided with the chat screen (step 1d).
        - no barn the account holds: NOT_AVAILABLE. The barn is the one the request is in after the active-barn step
          (core/active_barn: the home barn, or one the person holds an active membership in). At home it must be the
          barn_id the account has stored, or one it holds an active facility membership in, never resolve_barn_id's
          "primary" default alone, which core/auth.get_current_user puts on a legacy standalone owner (a stored barn_id
          of null, kept by the start-up backfill): a barn they are not a member of must not pay for their questions.
          One later invited into that barn holds a membership there (core/account_memberships, an invite on an
          account that is not in a private workspace leaves its barn_id as it was), and asks. A request the
          active-barn step did not move is always checked. And no barn record: unlike the facility guard, which lets a
          ghost barn past so its records stay reachable. A barn read that fails is not answered here: it raises to the app's own
          server-error handling, before anything is reserved, so nothing is counted or sent.
        - nonpayment (the guard's dunning states): in a barn read-only for it (FINANCE_FEATURES=nonpayment_read_only)
          or restricted at day 60, the guard's read-only words. The guard has refused every other role that may ask
          already; it lets a horse owner past, so their records stay theirs to read and export.
        - the payment gate's barn rule (core/paywall_gate.barn_refusal, the gate's own code, read for the barn whoever
          asks; the gate itself reads only its management, at barn_rule_may_apply): a sign-up barn that never paid,
          or whose free period ended unpaid. The free period's own refusal, or UNPAID_BARN with its own refusal code
          for a barn that never paid, whose management the gate answers 402 (which the app takes to billing, a page
          its members cannot use).
        """
        from core import paywall_gate
        from core.assistant.access import NOT_AVAILABLE
        from core.barn_joining import in_private_workspace
        from core.dunning import read_only_enabled
        from core.tenancy import READ_ONLY_DETAIL
        if in_private_workspace(user):
            raise HTTPException(403, NOT_AVAILABLE)
        barn_id = user.get("barn_id")
        if not barn_id:
            raise HTTPException(403, NOT_AVAILABLE)
        if not ("home_barn_id" in user and barn_id != user["home_barn_id"]):   # not moved by the active-barn step
            stored = await db.users.find_one({"id": user["id"]}, {"_id": 0, "barn_id": 1})
            if (stored or {}).get("barn_id") != barn_id and not await _holds_membership(db, user, barn_id):
                raise HTTPException(403, NOT_AVAILABLE)
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "dunning_read_only": 1, "dunning_restricted": 1})
        # with this projection a barn holding neither flag reads as {}: tested against None, not for truth
        if barn is None:
            raise HTTPException(403, NOT_AVAILABLE)
        if barn.get("dunning_restricted") or (read_only_enabled() and barn.get("dunning_read_only")):
            raise HTTPException(403, READ_ONLY_DETAIL)
        refused = await paywall_gate.barn_refusal(db, barn_id, reader=user)
        if refused == paywall_gate.FREE_PERIOD_READ_ONLY:
            raise paywall_gate.free_period_read_only_refusal()
        if refused:
            raise HTTPException(403, UNPAID_BARN, headers={paywall_gate.REFUSAL_CODE_HEADER: UNPAID_BARN_CODE})
        return user

    @router.post("/chat")
    async def chat(body: Question, request: Request, response: Response, user=Depends(payer)):
        from core.ai_minor_names import barn_minor_names, redactor
        from core.assistant import chat as conversation, counters, provider

        response.headers["Cache-Control"] = "no-store, private"
        if not provider.configured():
            raise HTTPException(503, NOT_SET_UP)
        clean = redactor(await barn_minor_names(db, user))
        try:
            reservation = await counters.reserve(db, user_id=user["id"], barn_id=user["barn_id"])   # payer's barn
        except counters.DailyLimit as full:
            raise HTTPException(429, {"code": "daily_limit", "whose": full.whose, "message": DAILY_LIMIT[full.whose],
                                      "resets_at": full.resets_at}) from None
        spent = counters.Spent()
        try:
            answer = await conversation.ask(request.app, db, user, request.scope, question=body.question,
                                            earlier=[turn.model_dump() for turn in body.earlier], clean=clean,
                                            spent=spent)
        except BaseException as error:
            await _settle(counters, db, reservation, spent)
            if isinstance(error, conversation.ProviderFailed):
                raise HTTPException(503, error.message) from None
            raise
        await _settle(counters, db, reservation, spent, refusal=answer.refusal)
        return {"answer": answer.text, "sources": answer.sources, "withheld": answer.withheld,
                "usage": {"questions_left_today": reservation.questions_left, "resets_at": reservation.resets_at}}

    return router


async def _settle(counters, db, reservation, spent, *, refusal=None) -> None:
    """Nothing can have been billed (core/assistant/counters, ``Spent.nothing_billed``): both reservations are given
    back. Otherwise the question counts and what is known of its cost is added, with a ceiling for a request whose
    usage is unknown. A failure here is logged by type and does not replace the answer or the error being raised."""
    import logging
    try:
        if spent.nothing_billed:
            await counters.release(db, reservation)
        else:
            await counters.record(db, reservation, spent, refusal=refusal)
    except Exception as error:   # noqa: BLE001 - the question's own outcome stands
        logging.getLogger("equinesync.assistant").warning("assistant: the daily count was not settled (%s)",
                                                          type(error).__name__)
