"""POST /api/assistant/chat: one question to the in-app AI assistant (FD-2026-12-18-01, step 1b).

Behind ``AI_FEATURES=assistant_chat``. With it off a POST whose body is valid JSON answers 404 before sign-in is
read, and nothing from ``core/assistant`` (or the SDK) is imported: this module imports it inside the handlers.

In order, before anything is sent:

1. ``switch_on``, then the facility guard (``PRODUCT_FACILITY_DEPS``, given where server.py mounts the router). The
   route is not one of the reads a read-only barn may still POST (``core.tenancy.ALLOWED_WHILE_READ_ONLY``): every
   question spends against one shared monthly provider limit, so whoever the guard holds to a read-only barn (for
   nonpayment, or after a free period that ended unpaid) gets its usual refusal, before any count or call.
2. Who may ask (``core.assistant.access``): 403 with the assistant's own notice, ``access.NOT_AVAILABLE``.
3. ``payer``: the barn must be one that may spend a question. Refused: an account whose stored barn is none and who
   holds no active membership in the barn (never the sign-in's "primary" default alone), a barn with no record, a barn
   read-only or restricted for nonpayment, and a sign-up barn that never paid or whose free period ended unpaid,
   whatever the role. An account in its own private workspace pays as a barn does, by the payment gate's own answer
   for that person (step 1d). A barn read that fails raises, before anything is reserved.
4. The body's shape: the question (at most ``MAX_QUESTION_CHARS``) and earlier turns as plain text only, roles user
   or assistant, at most ``MAX_EARLIER_TURNS`` and ``MAX_EARLIER_CHARS`` in all, starting with the person's own turn.
   Anything else is a 422. The client never sends tool calls or tool results, so it cannot write a record into the
   conversation.
5. A key (``core.assistant.provider``): 503 without one.
6. The person's permission for their questions to go to the AI provider (``core.assistant.permission``), given once
   for the account: 403 with its own code, ``permission.NEEDED_CODE``, before the names are read or a question counted.
   It is read again before each request to the provider, with the same answer once it is withdrawn.
7. The young riders' names for the person's barn, then one question reserved against the person's and the barn's day
   (``core.assistant.counters``): 429 when either is full, with the reset time.

The person is the one ``get_current_user`` resolved, with the barn their X-Active-Barn named; the tool requests carry
the same headers (core/assistant/runner), so they read the same barn. The answer, its sources and what was withheld
come back; the text is never logged.

Step 1d adds, behind the same switch:

- ``GET /api/assistant/chat/availability``: the same guard, ``asker`` and ``payer`` and the same key check, refused with
  the same answers, then what the person may still ask today, read and never reserved, and where their permission
  stands, with the notice to show when it is still to be given;
- ``POST`` and ``DELETE /api/assistant/chat/permission``: giving and withdrawing that permission (step 1d-2);
- ``POST /api/assistant/chat/reports``: Report This Answer, the reporter's copy of the conversation and the answer
  (``Report``, core/assistant/reports), behind the same guard, ``asker`` and ``payer``;
- ``GET /api/admin/assistant/reports`` (``build_staff_router``): those reports, for platform staff on a privileged
  session, each read audited.
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core import ai_features

MAX_QUESTION_CHARS = 2000
MAX_EARLIER_TURNS = 10
MAX_EARLIER_CHARS = 16000
# Step 1d: a reported answer (core/assistant/reports). The conversation the screen held before the answer, which is the
# earlier turns and the question the answer replied to; one turn, or the answer, at most as long as the earlier turns
# may be together; the conversation and the answer together at most what a question's body and its answer can be.
REPORT_MAX_TURNS = MAX_EARLIER_TURNS + 1
REPORT_MAX_TURN_CHARS = MAX_EARLIER_CHARS
REPORT_MAX_CHARS = MAX_EARLIER_CHARS + MAX_QUESTION_CHARS + REPORT_MAX_TURN_CHARS
REPORT_MAX_NOTE_CHARS = 1000
STAFF_PAGE_DEFAULT = 50
# A page's ids all go in its audit row, and core/audit keeps 50 items of a list (_MAX_LIST): a longer page would show
# reports its row does not name.
STAFF_PAGE_MAX = 50
NOT_SET_UP = "The AI assistant isn't set up yet."
# A barn that never paid (core/paywall_gate's barn rule), to someone in it who is not its management: the sentence the
# app's free-period banner shows anyone who cannot choose the plan themselves (components/AppShell.jsx).
UNPAID_BARN = "Ask the account owner to choose a plan."
# Its own code, in the header the free period's refusal uses (core/paywall_gate.REFUSAL_CODE_HEADER), so a screen can
# tell a barn that never paid from one whose free period ended.
UNPAID_BARN_CODE = "unpaid_barn"
# Step 1d: a private workspace the payment gate refuses. The person is the one who chooses the plan, so the words say so
# and the code is its own: the screen offers the plan page for it, and no link for UNPAID_BARN.
UNPAID_WORKSPACE = "Choose a plan to use the AI assistant."
UNPAID_WORKSPACE_CODE = "unpaid_workspace"


async def _may_spend(db, barn_id) -> None:
    """The barn's record, read for the payer: none, NOT_AVAILABLE; read-only for nonpayment
    (FINANCE_FEATURES=nonpayment_read_only) or restricted at day 60, the guard's read-only words. A failed read
    raises."""
    from core.assistant.access import NOT_AVAILABLE
    from core.dunning import read_only_enabled
    from core.tenancy import READ_ONLY_DETAIL
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "dunning_read_only": 1, "dunning_restricted": 1})
    # with this projection a barn holding neither flag reads as {}: tested against None, not for truth
    if barn is None:
        raise HTTPException(403, NOT_AVAILABLE)
    if barn.get("dunning_restricted") or (read_only_enabled() and barn.get("dunning_read_only")):
        raise HTTPException(403, READ_ONLY_DETAIL)


async def _holds_membership(db, user, barn_id) -> bool:
    """An active facility membership in the barn, read as core/active_barn reads one for X-Active-Barn (its own
    filter: active, a facility, a current role, not the users-row mirror), with no barn excluded as home (the
    ``barn_id`` of None). A failed read raises."""
    from core.active_barn import other_memberships
    held = await other_memberships(db, {**user, "barn_id": None}, strict=True)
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


class Allowed(BaseModel):
    """The notice the person allowed, by the version their screen showed."""
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=40)


class ReportedTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=REPORT_MAX_TURN_CHARS)


class Report(BaseModel):
    """An answer the person reports, with the conversation before it as their screen holds it (the reporter's copy)."""
    model_config = ConfigDict(extra="forbid")
    conversation: List[ReportedTurn] = Field(min_length=1, max_length=REPORT_MAX_TURNS)
    answer: str = Field(min_length=1, max_length=REPORT_MAX_TURN_CHARS)
    note: Optional[str] = Field(default=None, max_length=REPORT_MAX_NOTE_CHARS)

    @model_validator(mode="after")
    def _a_reported_answer(self):
        if not self.answer.strip() or any(not turn.text.strip() for turn in self.conversation):
            raise ValueError("A turn is empty.")
        if self.conversation[0].role != "user" or self.conversation[-1].role != "user":
            raise ValueError("The conversation must start with a question and end with the question answered.")
        if sum(len(turn.text) for turn in self.conversation) + len(self.answer) > REPORT_MAX_CHARS:
            raise ValueError("The report is too long.")
        self.note = (self.note or "").strip() or None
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

        An account in its own private workspace (core/barn_joining.in_private_workspace, the field sign-up sets; the
        active-barn step sets it to "barn" for a request it moves into a barn, so this is the workspace at home) pays
        as a barn does (step 1d), in this order: the barn is the workspace sign-up gave it, or NOT_AVAILABLE; the
        payment gate's own answer for this person (core/paywall_gate.refusal, which reads the workspace and exempts
        whoever the gate does not cover: a role whose switch is off, an account that is not a self-serve sign-up, a
        limited trial, platform staff, and everyone while PAYWALL_GATE_DISABLED is on), first, so an unpaid owner
        gets the plan's words and not NOT_AVAILABLE: the free period's own refusal, or UNPAID_WORKSPACE with its own
        code; then no barn record (sign-up writes none; a checkout or a granted plan does): NOT_AVAILABLE; then the
        same nonpayment states as a barn, read from that record. The facility guard asks the same gate first, so an
        unpaid workspace it covers is answered there, 402 (a POST from one whose free period ended: its 403); this
        answer stands behind it.
        """
        from core import paywall_gate
        from core.assistant.access import NOT_AVAILABLE
        from core.barn_joining import in_private_workspace, private_workspace_id
        barn_id = user.get("barn_id")
        if in_private_workspace(user):
            if not barn_id or barn_id != private_workspace_id(user):
                raise HTTPException(403, NOT_AVAILABLE)
            refused = await paywall_gate.refusal(db, user)
            if refused == paywall_gate.FREE_PERIOD_READ_ONLY:
                raise paywall_gate.free_period_read_only_refusal()
            if refused:
                raise HTTPException(403, UNPAID_WORKSPACE,
                                    headers={paywall_gate.REFUSAL_CODE_HEADER: UNPAID_WORKSPACE_CODE})
            await _may_spend(db, barn_id)
            return user
        if not barn_id:
            raise HTTPException(403, NOT_AVAILABLE)
        if not ("home_barn_id" in user and barn_id != user["home_barn_id"]):   # not moved by the active-barn step
            stored = await db.users.find_one({"id": user["id"]}, {"_id": 0, "barn_id": 1})
            if (stored or {}).get("barn_id") != barn_id and not await _holds_membership(db, user, barn_id):
                raise HTTPException(403, NOT_AVAILABLE)
        await _may_spend(db, barn_id)
        refused = await paywall_gate.barn_refusal(db, barn_id, reader=user)
        if refused == paywall_gate.FREE_PERIOD_READ_ONLY:
            raise paywall_gate.free_period_read_only_refusal()
        if refused:
            raise HTTPException(403, UNPAID_BARN, headers={paywall_gate.REFUSAL_CODE_HEADER: UNPAID_BARN_CODE})
        return user

    @router.get("/chat/availability")
    async def availability(response: Response, user=Depends(payer)):
        """Whether the person may ask now, for the caller only: refused as the chat route refuses before a question is
        read (the switch's 404, the guard's answers, NOT_AVAILABLE, the payment refusals with their codes, the
        read-only words, NOT_SET_UP), and otherwise ``may_ask`` with what is left of today
        (core/assistant/counters.remaining), read and never reserved. ``may_ask`` is False only when the person's or
        the barn's day is used up. ``permission`` is apart from it: until it is given, the screen shows its notice and
        the chat route refuses."""
        from core.assistant import counters, permission, provider
        response.headers["Cache-Control"] = "no-store, private"
        if not provider.configured():
            raise HTTPException(503, NOT_SET_UP)
        left = await counters.remaining(db, user_id=user["id"], barn_id=user["barn_id"])   # payer's barn
        return {"may_ask": left.questions_left > 0, "questions_left_today": left.questions_left,
                "resets_at": left.resets_at, "permission": permission.status(user)}

    @router.post("/chat/permission")
    async def allow(body: Allowed, request: Request, user=Depends(payer)):
        """Permission given, once for the account (core/assistant/permission): whoever may ask in this barn may give it.
        A screen that showed another version of the notice shows the current one first (409). The audit row comes
        first, and is required: if it can't be stored the answer is 503 and nothing is allowed. An account whose
        permission changed in between (a withdrawal on another device) is asked again (409), and a second row, kept if
        the audit log takes it, says that this answer was not recorded."""
        from core import audit
        from core.assistant import permission
        if body.version != permission.VERSION:
            raise HTTPException(409, {"code": "notice_changed", "message": permission.CHANGED})
        if permission.given(user):   # given already, perhaps on another device: the first answer's time stands
            return permission.status(user)
        held = permission.record(permission.now_iso())
        await audit.record_required(action="assistant.permission_given", user=user, request=request,
                                    resource_type="user", resource_id=user["id"], status_code=200,
                                    metadata={"version": permission.VERSION}, _db=db)
        if not await permission.allow(db, user, held):
            await audit.record(action="assistant.permission_given", user=user, request=request, resource_type="user",
                               resource_id=user["id"], outcome="failure", status_code=409,
                               metadata={"version": permission.VERSION, "reason": "permission_changed"}, _db=db)
            raise HTTPException(409, {"code": "permission_changed", "message": permission.CHANGED_ELSEWHERE})
        return permission.status({**user, permission.FIELD: held})

    @router.delete("/chat/permission")
    async def withdraw(request: Request, user=Depends(get_current_user)):
        """Permission withdrawn, for the account: the next question is refused, in every barn and on every device. It
        needs neither ``asker`` nor ``payer``, so a person who may no longer ask can still withdraw. The facility guard
        applies as it does to a question: while it refuses someone, nothing of theirs is sent either. The withdrawal is
        written before its audit row, which can't stop it. A question being answered stops before its next request to
        the provider."""
        from core import audit
        from core.assistant import permission
        if await permission.withdraw(db, user["id"], permission.now_iso()):
            await audit.record(action="assistant.permission_withdrawn", user=user, request=request, resource_type="user",
                               resource_id=user["id"], outcome="success", status_code=200, _db=db)
        return permission.status(None)

    @router.post("/chat")
    async def chat(body: Question, request: Request, response: Response, user=Depends(payer)):
        from core import paywall_gate
        from core.ai_minor_names import barn_minor_names, redactor
        from core.assistant import chat as conversation, counters, permission, provider

        response.headers["Cache-Control"] = "no-store, private"
        if not provider.configured():
            raise HTTPException(503, NOT_SET_UP)
        needed = HTTPException(403, permission.NEEDED,
                               headers={paywall_gate.REFUSAL_CODE_HEADER: permission.NEEDED_CODE})
        if not permission.given(user):
            raise needed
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
                                            spent=spent,
                                            may_send=lambda: permission.still_given(db, user["id"]))
        except BaseException as error:
            await _settle(counters, db, reservation, spent)
            if isinstance(error, conversation.NoPermission):   # withdrawn while it was being answered
                raise needed from None
            if isinstance(error, conversation.ProviderFailed):
                raise HTTPException(503, error.message) from None
            raise
        await _settle(counters, db, reservation, spent, refusal=answer.refusal)
        return {"answer": answer.text, "sources": answer.sources, "withheld": answer.withheld,
                "usage": {"questions_left_today": reservation.questions_left, "resets_at": reservation.resets_at}}

    @router.post("/chat/reports", status_code=201)
    async def report(body: Report, response: Response, user=Depends(payer)):
        """Report This Answer (step 1d): the reporter's copy of the conversation and the answer, stored for platform
        staff to read (core/assistant/reports). Whoever may ask in this barn may report; nothing is sent to the
        provider and nothing is counted against the day's questions. At most reports.REPORTS_PER_DAY a person a day:
        429 with the reset time."""
        from core.assistant import reports
        response.headers["Cache-Control"] = "no-store, private"
        try:
            row = await reports.store(db, user, conversation=[turn.model_dump() for turn in body.conversation],
                                      answer=body.answer, note=body.note)
        except reports.TooMany as full:
            raise HTTPException(429, {"code": "report_limit", "message": reports.REPORT_LIMIT,
                                      "resets_at": full.resets_at}) from None
        return {"id": row["id"], "created_at": row["created_at"]}

    return router


def build_staff_router(*, db, get_current_user):
    """GET /api/admin/assistant/reports: the reported answers, newest first, for platform staff (step 1d).

    Behind the same switch as the chat (server.py mounts it with SWITCH), then sign-in, then
    core/permissions.require_platform_role for core/assistant/reports.STAFF_ROLES, which also requires a privileged
    session. Each read is audited, with the ids it shows, before anything is shown: an audit write that fails answers
    503 and shows nothing. This is a platform read, so its row is filed with the platform, as core/audit_route does.
    ``before`` and ``before_id`` are the ``next`` of the page before.
    """
    router = APIRouter(prefix="/admin/assistant", tags=["assistant"])

    @router.get("/reports")
    async def staff_reports(request: Request, response: Response, user=Depends(get_current_user),
                            limit: int = Query(STAFF_PAGE_DEFAULT, ge=1, le=STAFF_PAGE_MAX),
                            before: Optional[str] = Query(None, max_length=64),
                            before_id: Optional[str] = Query(None, max_length=64)):
        from core import audit
        from core.assistant import reports
        from core.permissions import require_platform_role
        require_platform_role(user, *reports.STAFF_ROLES)
        response.headers["Cache-Control"] = "no-store, private"
        query = {}
        if before:
            query = {"$or": [{"created_at": {"$lt": before}}, {"created_at": before, "id": {"$lt": before_id or ""}}]}
        rows = await db[reports.COLLECTION].find(query, {"_id": 0}).sort([("created_at", -1), ("id", -1)]) \
            .to_list(limit + 1)
        shown = [reports.staff_view(row) for row in rows[:limit]]
        await audit.record_required(action="assistant.answer_reports.read", user=user, request=request,
                                    barn_id=audit.PLATFORM_AUDIT_BARN_ID,
                                    resource_type="assistant_answer_reports", resource_id=reports.COLLECTION,
                                    metadata={"count": len(shown), "report_ids": [row["id"] for row in shown]})
        last = shown[-1] if len(rows) > limit else None
        return {"reports": shown, "retention_days": reports.RETENTION_DAYS,
                "next": {"before": last["created_at"], "before_id": last["id"]} if last else None}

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
