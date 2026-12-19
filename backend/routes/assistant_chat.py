"""POST /api/assistant/chat: one question to the in-app AI assistant (FD-2026-12-18-01, step 1b).

Behind ``AI_FEATURES=assistant_chat``. With it off a POST whose body is valid JSON answers 404 before sign-in is
read, and nothing from ``core/assistant`` (or the SDK) is imported: this module imports it inside the handlers.

In order, before anything is sent:

1. ``switch_on``, then the facility guard (``PRODUCT_FACILITY_DEPS``, given where server.py mounts the router). The
   route is not one of the reads a read-only barn may still POST (``core.tenancy.ALLOWED_WHILE_READ_ONLY``): every
   question spends against one shared monthly provider limit, so whoever the guard holds to a read-only barn (for
   nonpayment, or after a free period that ended unpaid) gets its usual refusal, before any count or call.
2. Who may ask (``core.assistant.access``): 403 with the AI Assistant page's notice.
3. ``payer``: a horse owner, whom the guard lets past a barn's nonpayment states, is refused in one too.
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
        """The facility guard lets a horse owner past their barn's nonpayment states, so their records stay theirs to
        read and export (core/tenancy). A question spends against the barn's day and the one shared provider limit,
        so in a barn read-only for nonpayment (with FINANCE_FEATURES=nonpayment_read_only) or restricted at day 60,
        a horse owner is refused here, with the guard's read-only words. In those two states the guard has already
        refused every other role that may ask (platform staff, whom it lets past, may not ask). The payment gate's
        barn rule (core/paywall_gate: a sign-up barn that never paid, or whose free period ended unpaid) reads only
        the barn's management accounts, and this does not widen it."""
        from core.dunning import read_only_enabled
        from core.tenancy import READ_ONLY_DETAIL, resolve_barn_id
        barn_id = user.get("barn_id") or resolve_barn_id(user)
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "dunning_read_only": 1,
                                                         "dunning_restricted": 1}) if barn_id else None
        if barn and (barn.get("dunning_restricted") or (read_only_enabled() and barn.get("dunning_read_only"))):
            raise HTTPException(403, READ_ONLY_DETAIL)
        return user

    @router.post("/chat")
    async def chat(body: Question, request: Request, response: Response, user=Depends(payer)):
        from core.ai_minor_names import barn_minor_names, redactor
        from core.assistant import chat as conversation, counters, provider
        from core.tenancy import resolve_barn_id

        response.headers["Cache-Control"] = "no-store, private"
        if not provider.configured():
            raise HTTPException(503, NOT_SET_UP)
        clean = redactor(await barn_minor_names(db, user))
        try:
            reservation = await counters.reserve(db, user_id=user["id"], barn_id=resolve_barn_id(user))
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
    """Nothing came back: both reservations are given back. Something did: its tokens and cost are added. A failure
    here is logged by type and does not replace the answer or the error being raised."""
    import logging
    try:
        if spent.responses == 0:
            await counters.release(db, reservation)
        else:
            await counters.record(db, reservation, spent, refusal=refusal)
    except Exception as error:   # noqa: BLE001 - the question's own outcome stands
        logging.getLogger("equinesync.assistant").warning("assistant: the daily count was not settled (%s)",
                                                          type(error).__name__)
