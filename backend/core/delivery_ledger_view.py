"""FF-29-R004 / FF-29-R011 (B30): barn management reads its own barn's notification delivery ledger.

While COMMS_FEATURES names ``dispatch_ledger``, the dispatcher (``notifications._dispatch_event``) keeps each channel's
outcome on its own: an in-app row per event and recipient (``notifications``; ``read_at`` once it is read; a
guardian's copy says ``guardian_copy_for``), an email delivery record per event and recipient
(``notifications.DELIVERY_COLLECTION``), and there too a record for a minor's in-app notice that no guardian could
receive (channel ``inbox``, held). Nothing read them, so an email whose outcome is not known, a minor no guardian could
receive a notice for, or an event whose automatic attempts stopped was seen by no one. This read gives the barn's
management those outcomes for its own barn's recent task events (lead, 9 Dec 2026, B30 ruling B):

- Barn management only: ``barn:manage``, the capability on the barn's own email and SMS clock (``PUT /barn``).
- Their barn (``tenancy.resolve_barn_id``), matched as the dispatcher reads an event's barn
  (``task_event_scope.event_barn``).
- Task events only (``task.*``). Every other event the dispatcher carries (a message, a grant, a safeguarding report,
  a provider's own notices) has its own audience; that it exists is not barn management's to read.
- FD-27: no event about a horse whose owner removed the reader (``horse_scope.fence_clause``).
- Counts only: no recipient is named, and no address or message text is returned. An event's words are the generic
  ones (``task_event_scope.generic_title``: its category and its horses), never the task's own title or payload.
- "accepted" is the email service taking the email (notifications._email_outcome reads the mailer's answer). Nothing
  records that an email reached an inbox, so nothing here says delivered, except (FF-29-R011,
  ``email_delivery_evidence`` with ``dispatch_ledger``): an accepted email is also counted under ``evidence`` by what
  the email service's own signed event later said of it (core/notification_email_evidence): ``delivered``,
  ``bounced``, ``conflicting`` (both), or ``none``. Its ``states`` stay as they were, so an accepted email with no
  evidence still reads accepted, a bounce stays a bounce whatever the event's in-app notice shows, and the in-app
  lines (created, read, held) never say anything about email.
- Phone notifications PR 1 (core/phone_notifications): an event whose notices were pushed also has ``push``, its push
  states counted the same way (and a not-sent push's reason). An event with none has no ``push`` field. "accepted" is
  the phone notification service taking it, never delivered or read.

Read-only: it writes nothing. Its indexes are made with the dispatcher's (notifications.ensure_indexes): task events by
barn, newest first, and the rows by event id.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

LIMIT_DEFAULT = 25
LIMIT_MAX = 100
TASK_EVENTS = r"^task\."
NO_BARN = "default"   # task_event_scope.event_barn: the engine's "default" tenant is no barn
EMAIL = "email"
INBOX = "inbox"
PUSH = "push"
HELD = "held"
NOT_SENT = "not_sent"
SENDING = "sending"
UNKNOWN = "outcome_unknown"
FINISHED = ("done", "stopped")
EVENT_FIELDS = {"_id": 0, "id": 1, "event_type": 1, "category": 1, "subject_horse_ids": 1, "occurred_at": 1,
                "recipient_count": 1, "dispatched_at": 1, "dispatched_channels": 1, "dispatch_attempts": 1,
                "hold_until": 1, "dispatch_claim": 1}
DELIVERY_FIELDS = {"_id": 0, "event_id": 1, "channel": 1, "state": 1, "reason": 1, "closed_reason": 1}


def size_of(limit: Any) -> int:
    """The page size asked for, kept between 1 and LIMIT_MAX."""
    try:
        size = int(limit)
    except (TypeError, ValueError):
        size = LIMIT_DEFAULT
    return max(1, min(size, LIMIT_MAX))


def barn_clause(barn_id: str) -> Dict[str, Any]:
    """The events of one barn: their barn id, or, with none, their tenant (never the engine's "default" one)."""
    clauses: List[Dict[str, Any]] = [{"barn_id": barn_id}]
    if barn_id and barn_id != NO_BARN:
        clauses.append({"barn_id": {"$in": [None, ""]}, "tenant_id": barn_id})
    return {"$or": clauses}


def dispatch_state(event: Dict[str, Any], max_attempts: int, now_iso: Optional[str] = None) -> Dict[str, Any]:
    """Where the event's dispatch stands (notifications.dispatch_claimed and _dispatch_event):

    - ``stopped``: an error stopped every attempt up to the cap; nothing is tried again automatically;
    - ``done``: dispatched;
    - ``waiting_quiet_hours``: held until quiet hours end (notifications._due_filter skips it until then, whatever
      attempts went before: the barn's quiet-hours hold does not reset them);
    - ``retrying``: an error stopped an attempt, and the next pass tries again;
    - ``waiting``: not dispatched yet, due on the next pass.
    """
    attempts = int(event.get("dispatch_attempts") or 0)
    if event.get("dispatched_at"):
        if "error" in (event.get("dispatched_channels") or []):
            return {"state": "stopped", "attempts": attempts, "max_attempts": max_attempts, "at": event["dispatched_at"]}
        return {"state": "done", "at": event["dispatched_at"]}
    hold = event.get("hold_until")
    # Compared as the dispatcher compares it (_due_filter: ISO text against now in UTC).
    if hold and str(hold) > (now_iso or datetime.now(timezone.utc).isoformat()):
        return {"state": "waiting_quiet_hours", "until": hold}
    if attempts:
        return {"state": "retrying", "attempts": attempts, "max_attempts": max_attempts}
    return {"state": "waiting"}


def _horse_ids(values: Any) -> List[str]:
    out: List[str] = []
    for value in values if isinstance(values, (list, tuple)) else []:
        if isinstance(value, str) and value and value not in out:
            out.append(value)
    return out


async def barn_ledger(db, user: Dict[str, Any], *, limit: Any, max_attempts: int, delivery_collection: str,
                      guardian_manager: bool, barn_id: Optional[str] = None) -> Dict[str, Any]:
    """The reader's barn's most recent task events, newest first, each with its channels' outcomes as counts.

    ``guardian_manager``: the reader may add or verify a minor's guardian (routes/student_guardians), so the screen
    can say whose step that is. ``more``: older events exist past this page."""
    from core import horse_scope, task_event_scope   # call time: harnesses stub core modules
    from core.tenancy import resolve_barn_id
    barn = barn_id or resolve_barn_id(user)
    size = size_of(limit)
    clauses: List[Dict[str, Any]] = [barn_clause(barn), {"event_type": {"$regex": TASK_EVENTS}}]
    fence = await horse_scope.fence_clause(db, user, "subject_horse_ids", barn)
    if fence:
        clauses.append(fence)
    rows = await db.task_events.find({"$and": clauses}, EVENT_FIELDS) \
        .sort("occurred_at", -1).limit(size + 1).to_list(size + 1)
    more = len(rows) > size
    events = [row for row in rows[:size] if row.get("id")]
    ids = [row["id"] for row in events]

    now_iso = datetime.now(timezone.utc).isoformat()
    dispatch = {row["id"]: dispatch_state(row, max_attempts, now_iso) for row in events}
    # A pass holds the event's claim while it works (notifications.dispatch_claimed: ISO text against now).
    in_flight = {row["id"]: str((row.get("dispatch_claim") or {}).get("until") or "") > now_iso for row in events}
    # created: every in-app row the event made; guardian_copies: those that are a guardian's copy for a minor;
    # held: a minor's notice no guardian could receive, so it reached no one.
    in_app: Dict[str, Dict[str, int]] = {event_id: {"created": 0, "read": 0, "guardian_copies": 0, "held": 0}
                                         for event_id in ids}
    # Per email state, and why: a held row's reason (core/minor_communication HELD_*), a not-sent row's closed_reason
    # (notifications: "dispatch_failed" when the tries stopped while it waited, "no_longer_a_recipient").
    from core import notification_email_evidence as evidence   # call time: harnesses stub core modules
    evidenced = evidence.enabled()
    email: Dict[str, Dict[str, Dict[str, int]]] = {
        event_id: {"states": {}, "held": {}, "not_sent": {},
                   **({"evidence": {evidence.DELIVERED: 0, evidence.BOUNCED: 0, evidence.CONFLICTING: 0, "none": 0}}
                      if evidenced else {})}
        for event_id in ids}
    # Per push state, and a not-sent push's reason; only for the events that have one.
    push: Dict[str, Dict[str, Dict[str, int]]] = {}
    if ids:
        # Every row these events made: bounded by the page's events and the people each was for.
        for row in await db.notifications.find({"event_id": {"$in": ids}},
                                               {"_id": 0, "event_id": 1, "read_at": 1, "guardian_copy_for": 1}).to_list(None):
            counts = in_app.get(row.get("event_id"))
            if counts is None:
                continue
            counts["created"] += 1
            if row.get("read_at"):
                counts["read"] += 1
            if row.get("guardian_copy_for"):
                counts["guardian_copies"] += 1
        for row in await db[delivery_collection].find({"event_id": {"$in": ids},
                                                       "channel": {"$in": [EMAIL, INBOX, PUSH]}},
                                                      {**DELIVERY_FIELDS, **({evidence.FIELD[k]: 1 for k in evidence.FIELD}
                                                                             if evidenced else {})}).to_list(None):
            if row.get("channel") == PUSH:
                if row.get("event_id") in email:
                    counts = push.setdefault(row["event_id"], {"states": {}, "not_sent": {}})
                    state = row.get("state") or "unrecorded"
                    counts["states"][state] = counts["states"].get(state, 0) + 1
                    if state == NOT_SENT:
                        reason = row.get("reason") or "unrecorded"
                        counts["not_sent"][reason] = counts["not_sent"].get(reason, 0) + 1
                continue
            if row.get("channel") == INBOX:
                if row.get("state") == HELD and row.get("event_id") in in_app:
                    in_app[row["event_id"]]["held"] += 1
                continue
            outcome = email.get(row.get("event_id"))
            if outcome is None:
                continue
            state = row.get("state") or "unrecorded"
            if state == SENDING and (dispatch[row["event_id"]]["state"] in FINISHED or not in_flight[row["event_id"]]):
                # A pass took it and lost its write. No pass is working on the event now, and the next one marks it
                # outcome_unknown without sending it (notifications._ledgered_email), so its outcome is not known.
                state = UNKNOWN
            outcome["states"][state] = outcome["states"].get(state, 0) + 1
            if evidenced and state == "accepted":
                said = evidence.evidence_of(row) or "none"
                outcome["evidence"][said] += 1
            why = {HELD: ("held", "reason"), NOT_SENT: ("not_sent", "closed_reason")}.get(state)
            if why:
                reason = row.get(why[1]) or "unrecorded"
                outcome[why[0]][reason] = outcome[why[0]].get(reason, 0) + 1

    # The page's horse names in one read, as task_event_scope.for_reader fills its memo.
    page_horses = sorted({h for row in events for h in _horse_ids(row.get("subject_horse_ids"))})
    names = await db.horses.find({"id": {"$in": page_horses}}, {"_id": 0, "id": 1, "name": 1}).to_list(None) \
        if page_horses else []
    memo: Dict[Any, Any] = {task_event_scope.NAMES: {row["id"]: row.get("name") for row in names if row.get("id")}}
    items = []
    for row in events:
        items.append({
            "id": row["id"],
            "event_type": row.get("event_type"),
            "category": row.get("category"),
            "title": await task_event_scope.generic_title(db, row.get("category"),
                                                          _horse_ids(row.get("subject_horse_ids")), memo),
            "occurred_at": row.get("occurred_at"),
            "recipient_count": row.get("recipient_count"),
            "dispatch": dispatch[row["id"]],
            "in_app": in_app[row["id"]],
            "email": email[row["id"]],
            **({"push": push[row["id"]]} if row["id"] in push else {}),
        })
    return {"events": items, "more": more, "limit": size, "guardian_manager": bool(guardian_manager)}
