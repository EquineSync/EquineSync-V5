"""Phone notifications PR 1, behind ``COMMS_FEATURES=phone_notifications`` (off unless set).

The lead (#1701, 8021174451, answers 8021908937 on the design 8021564125): safety, welfare and emergency notices
always reach the phone, at any hour, and can't be turned off; same-day changes reach it too, wait until the reader's
quiet hours end, and can be turned off by category. Everything else stays in the app and email.

How it works:

- **The trigger is a committed in-app notice row** (``notifications``). A pass reads rows of the classes below and
  pushes to that row's reader, and only them: a guardian's copy is a row of its own, so its guardian gets their own
  push, and a row C47 held was never written, so nobody is pushed for it. It adds a channel, never a reader. It
  doesn't hook the writers (some write inside the caller's transaction).
- **The class is read from the row** each time (``classify``), never stored: its ``event_type``, and where that isn't
  enough a flag the writer puts on the row while this switch is on (``flags``): ``urgent`` (an urgent Need Help
  request, core/care_help; a care instruction review notice for an urgent change), ``location_status``
  (core/facility_locations) and ``moved_later_today`` (a provider's visit moved later on the day it was set for, that
  day being today: core/provider_visits.moved_later_today).
- **No backlog.** A row is pushed only if it was written after the switch was first seen on (recorded once, in
  ``STATE_COLLECTION``, so a restart doesn't reopen the backlog) and is less than ``FIRST_PICKUP`` old when a pass
  first picks it up. A same-day push deferred for quiet hours still goes when they end, however long after the row
  that is (the lead's pin): the 30 minutes are for the first pickup only.
- **Quiet hours** hold same-day pushes only: the reader's own window, else the barn's, read as their email reads them
  (core/recipient_quiet_hours ``effective`` and ``hold_until``; their own window only while that feature is on, as
  for their email). A safety push goes on the next pass, at any hour: the pass runs in a loop of its own beside the
  email drain (notifications._phone_loop), at most ``PASS_INTERVAL_MAX_SECONDS`` apart.
- **An account that isn't active gets no push** (``principal_is_current``, read at send time), and a utility
  failure's push goes only to a reader who holds a lead role in its barn (``facility_maintenance.LEAD_ROLES``; the
  lead's answer 3): a facility contact who isn't a lead keeps the in-app notice and gets ``not_sent``/``not_a_lead``.
- **The lock screen doesn't change** (core/lock_screen, FF-48-R003): every push is the fixed title and its class's
  preview, with data ``{"type": "update", "privacy": "generic"}``. No id, name or word of the notice.
- **Devices**: every enabled FCM registration of the reader (``push_device_tokens``). One FCM answers as no longer
  registered (``UNREGISTERED``) or invalid (``INVALID_ARGUMENT``: the message is fixed, so the token is what it
  refused) is disabled with ``disabled_reason`` ``push_service_unregistered`` or ``push_service_invalid`` and the
  time. Matching tokens to sign-out-everywhere and suspension is PR 2. The service-account token is fetched once per
  push, in a worker thread (google-auth's refresh is a blocking request), and sent as each device's bearer.
- **Outcomes are kept apart (FF-29-R011).** One ``notifications.DELIVERY_COLLECTION`` row per notice, reader and
  channel ``push``, keyed as every delivery is (``notifications._delivery_key``), taken compare-and-set before
  anything is sent, so a retry or two passes at once never push twice. ``accepted`` is FCM taking it, for
  ``device_count`` devices, never "delivered" or "read". Anything that fails before a send is tried gives the push
  back for the next pass (a first pickup taken again while under 30 minutes old; a released push waiting again as it
  was). Once a send is tried, a push is tried once: ``failed`` only when FCM refused it or no connection was made,
  ``outcome_unknown`` when an error came after the request may have reached FCM, or when a pass stopped between
  taking a push and recording what FCM said (once its lease ends); neither is sent again. Each row is decided at its
  own time in the pass (its start plus how long the pass has run). Nothing here changes an in-app notice or an email
  record.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

import httpx
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core import comms_features

logger = logging.getLogger(__name__)

FEATURE = comms_features.PHONE_NOTIFICATIONS
CHANNEL = "push"
STATE_COLLECTION = "phone_notification_state"
SWITCH_ROW = "switch"

# The notification dispatcher (notifications.start_dispatcher) runs this pass in a loop of its own, beside the email
# drain, waiting NOTIFY_POLL_SECONDS (10 by default) between passes, and never more than this.
PASS_INTERVAL_MAX_SECONDS = 60
FIRST_PICKUP = timedelta(minutes=30)
LEASE = timedelta(minutes=5)   # a pass takes moments; past this, one that took a push and never said is gone

SAFETY = "safety"
SAME_DAY = "same_day"
# The safety class, in the order the screen lists it. Never stored: it can't be turned off.
SAFETY_EVENTS = ("incident_escalated", "missed_care", "urgent_help", "urgent_instruction_change", "utility_failure")
SAME_DAY_EVENTS = ("missed_medication", "facility_closure", "visit_moved_later")
SAFETY_REFUSAL = "Safety, welfare and emergency notices always reach your phone."
UNKNOWN_CHOICE = ("Choose missed_medication, facility_closure or visit_moved_later under same_day, "
                  "each true or false.")

INCIDENT_ESCALATED = "incident.escalated"
CARE_MISSED = "care.missed"
HELP_REQUESTED = "care.help_requested"
URGENT_CHANGE = "care_instruction_review.urgent_change"
REVIEW_NEEDED = "care_instruction_review.review_needed"
UTILITY_FAILURE = "facility_maintenance.utility_failure"
TASK_SKIPPED = "task.skipped"
LOCATION_STATUS = "facility_location.status_changed"
VISIT_MOVED = ("provider_booking_request.visit_moved", "provider_visit.group_rescheduled")
CLOSED = ("unavailable", "quarantined")
EVENT_TYPES = sorted({INCIDENT_ESCALATED, CARE_MISSED, HELP_REQUESTED, URGENT_CHANGE, REVIEW_NEEDED, UTILITY_FAILURE,
                      TASK_SKIPPED, LOCATION_STATUS, *VISIT_MOVED})

# core/lock_screen: the fixed title, the two previews, and the routing data.
TITLE = "EquineSync"
SAFETY_PREVIEW = "Urgent barn update. Please open EquineSync for details."
SAME_DAY_PREVIEW = "You have a new update. Open EquineSync to see it."
DATA = {"type": "update", "privacy": "generic"}

SENDING = "sending"
ACCEPTED = "accepted"
FAILED = "failed"
NOT_CONFIGURED = "not_configured"
NO_DEVICE = "no_device"
DEFERRED = "deferred"
TURNED_OFF = "turned_off"
NOT_SENT = "not_sent"
UNKNOWN = "outcome_unknown"
ACCOUNT_NOT_ACTIVE = "account_not_active"
NOTICE_GONE = "notice_gone"
NOT_A_LEAD = "not_a_lead"   # a utility failure's push goes to the barn's leads only (the lead's answer 3)
UNREGISTERED = "push_service_unregistered"
INVALID = "push_service_invalid"
_DROP = {"UNREGISTERED": UNREGISTERED, "INVALID_ARGUMENT": INVALID}


class SafetyLocked(ValueError):
    """A save tried to turn off part of the safety class, which always reaches the phone."""


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return comms_features.enabled(FEATURE, env)


def flags(**values: Any) -> Dict[str, Any]:
    """The fields a notice writer adds for this sender while the switch is on (with it off, the row is as before)."""
    return {name: value for name, value in values.items() if value} if enabled() else {}


def pass_interval_seconds(poll_seconds: float) -> float:
    """How long the dispatcher waits between passes while the switch is on: never more than a minute."""
    return min(poll_seconds, PASS_INTERVAL_MAX_SECONDS)


def classify(row: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """(class, event) for a notice row that reaches the phone, else None."""
    event_type = row.get("event_type")
    if event_type == INCIDENT_ESCALATED:
        return SAFETY, "incident_escalated"
    if event_type == CARE_MISSED:
        return SAFETY, "missed_care"
    if event_type == HELP_REQUESTED and row.get("urgent") is True:
        return SAFETY, "urgent_help"
    if event_type == URGENT_CHANGE or (event_type == REVIEW_NEEDED and row.get("urgent") is True):
        return SAFETY, "urgent_instruction_change"
    if event_type == UTILITY_FAILURE:
        return SAFETY, "utility_failure"
    if event_type == TASK_SKIPPED and row.get("category") == "medication":
        return SAME_DAY, "missed_medication"
    if event_type == LOCATION_STATUS and row.get("location_status") in CLOSED:
        return SAME_DAY, "facility_closure"
    if event_type in VISIT_MOVED and row.get("moved_later_today") is True:
        return SAME_DAY, "visit_moved_later"
    return None


# ---------------------------------------------------------------------------- the reader's choice

def choice(prefs: Optional[Mapping[str, Any]]) -> Dict[str, Dict[str, bool]]:
    """Each same-day change on unless the reader turned it off."""
    stored = (((prefs or {}).get("phone") or {}).get(SAME_DAY) or {})
    return {SAME_DAY: {event: stored.get(event) is not False for event in SAME_DAY_EVENTS}}


def view(prefs: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    return {**choice(prefs), SAFETY: list(SAFETY_EVENTS)}


_SAFETY_KEYS = {SAFETY, *SAFETY_EVENTS}


def parse_update(body: Any) -> Dict[str, bool]:
    """The same-day changes a save sets, each true or false. Any mention of the safety class or one of its events
    raises SafetyLocked; anything else that isn't one of the same-day keys with a boolean raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError(UNKNOWN_CHOICE)
    same_day = body.get(SAME_DAY)
    if _SAFETY_KEYS & set(body) or (isinstance(same_day, dict) and _SAFETY_KEYS & set(same_day)):
        raise SafetyLocked(SAFETY_REFUSAL)
    if set(body) != {SAME_DAY} or not isinstance(same_day, dict) or not same_day:
        raise ValueError(UNKNOWN_CHOICE)
    if any(event not in SAME_DAY_EVENTS or not isinstance(value, bool) for event, value in same_day.items()):
        raise ValueError(UNKNOWN_CHOICE)
    return dict(same_day)


# ---------------------------------------------------------------------------- the pass

def _now() -> datetime:
    return datetime.now(timezone.utc)


# Each row is decided at its own time: the pass's start plus how long the pass has run (a stand-in clock in tests).
_monotonic = time.monotonic


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def delivery_key(notice_id: str, user_id: str) -> str:
    from notifications import _delivery_key   # call time: notifications imports this module's callers
    return _delivery_key(notice_id, user_id, CHANNEL)


def _deliveries(db):
    from notifications import DELIVERY_COLLECTION
    return db[DELIVERY_COLLECTION]


async def send_pass(db, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass: first pickups of new notice rows, then deferred pushes whose quiet hours have ended. Returns how many
    of each outcome it recorded. With the switch off it reads and writes nothing. One row's failure never stops the
    others: a push that failed before anything was sent is given back for the next pass (``_give_back``)."""
    if not enabled():
        return {}
    now = (now or _now()).astimezone(timezone.utc)
    started = _monotonic()

    def at() -> datetime:   # this row's own time
        return now + timedelta(seconds=max(0.0, _monotonic() - started))
    first_on = await _first_seen_on(db, now)
    await _close_stale(db, now)
    counts: Dict[str, int] = {}
    work = [(_first_pickup, row) for row in await _first_pickups(db, now, first_on)]
    work += [(_release, delivery_id) for delivery_id in await _due(db, now)]
    for step, item in work:
        try:
            state = await step(db, item, at())
        except Exception as exc:   # an error after a send was tried: the push stays as recorded (unknown after its lease)
            logger.warning("phone notification pass: one push stopped (%s); the rest of the pass goes on",
                           type(exc).__name__)
            state = None
        if state:
            counts[state] = counts.get(state, 0) + 1
    return counts


async def _first_seen_on(db, now: datetime) -> datetime:
    """When this switch was first seen on: written by the first pass that saw it, and kept."""
    try:
        await db[STATE_COLLECTION].update_one({"_id": SWITCH_ROW}, {"$setOnInsert": {"first_seen_on_at": _iso(now)}},
                                              upsert=True)
    except DuplicateKeyError:   # another pass wrote it first
        pass
    row = await db[STATE_COLLECTION].find_one({"_id": SWITCH_ROW}) or {}
    return _parse(row.get("first_seen_on_at")) or now


async def _close_stale(db, now: datetime) -> None:
    """A push a pass took and never recorded (it stopped mid-send) may have reached the phone: it is not sent again."""
    await _deliveries(db).update_many(
        {"channel": CHANNEL, "state": SENDING, "lease_until": {"$lte": _iso(now)}},
        {"$set": {"state": UNKNOWN, "updated_at": _iso(now)}, "$unset": {"lease_until": ""}})


async def _first_pickups(db, now: datetime, first_on: datetime) -> List[Dict[str, Any]]:
    """Rows of these classes written since the switch was first seen on and less than FIRST_PICKUP old, that no pass
    has taken yet. Read by event type and creation time (notifications.ensure_indexes); rows store ISO text, so the
    read is a second wider and each row's time is then compared exactly."""
    since = max(first_on, now - FIRST_PICKUP)
    rows = await db.notifications.find(
        {"event_type": {"$in": EVENT_TYPES}, "created_at": {"$gte": _iso(since - timedelta(seconds=1))}},
        {"_id": 0}).sort("created_at", 1).to_list(None)
    fresh = []
    for row in rows:
        created = _parse(row.get("created_at"))
        if (created is None or created < first_on or created <= now - FIRST_PICKUP or not row.get("id")
                or not row.get("user_id") or classify(row) is None):
            continue
        fresh.append(row)
    if not fresh:
        return []
    keyed = {delivery_key(str(row["id"]), str(row["user_id"])): row for row in fresh}
    taken = {d["_id"] for d in await _deliveries(db).find({"_id": {"$in": list(keyed)}}, {"_id": 1}).to_list(None)}
    return [row for k, row in keyed.items() if k not in taken]


async def _first_pickup(db, row: Dict[str, Any], now: datetime) -> Optional[str]:
    cls, event = classify(row)
    notice_id, user_id = str(row["id"]), str(row["user_id"])
    token = uuid.uuid4().hex
    record = {"_id": delivery_key(notice_id, user_id), "notice_id": notice_id, "user_id": user_id, "channel": CHANNEL,
              "event_id": row.get("event_id"), "event_type": row.get("event_type"), "class": cls, "event": event,
              "state": SENDING, "attempt_token": token, "attempts": 1, "lease_until": _iso(now + LEASE),
              "notice_created_at": row.get("created_at"), "created_at": _iso(now), "updated_at": _iso(now)}
    try:
        await _deliveries(db).insert_one(record)
    except DuplicateKeyError:
        return None   # another pass took it
    return await _decide(db, record, row, now, first_pickup=True)


async def _due(db, now: datetime) -> List[str]:
    rows = await _deliveries(db).find({"channel": CHANNEL, "state": DEFERRED, "until": {"$lte": _iso(now)}},
                                      {"_id": 1}).to_list(None)
    return [r["_id"] for r in rows]


async def _release(db, delivery_id: str, now: datetime) -> Optional[str]:
    """A deferred push whose quiet hours have ended, taken compare-and-set, then decided again as at its first
    pickup (the reader may have turned it off, or their account ended, while it waited)."""
    record = await _deliveries(db).find_one_and_update(
        {"_id": delivery_id, "channel": CHANNEL, "state": DEFERRED, "until": {"$lte": _iso(now)}},
        {"$set": {"state": SENDING, "attempt_token": uuid.uuid4().hex, "lease_until": _iso(now + LEASE),
                  "updated_at": _iso(now)}, "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER)
    if record is None:
        return None   # another pass took it
    return await _decide(db, record, None, now, first_pickup=False)


async def _decide(db, record: Dict[str, Any], row: Optional[Dict[str, Any]], now: datetime, *,
                  first_pickup: bool) -> Optional[str]:
    """Decide this push and send it. Anything that fails before a send is tried gives the push back, so the next pass
    tries again: a first pickup's row is removed (while it is under FIRST_PICKUP old, the next pass takes it again), a
    released push waits again as it was. Once a send has been tried, the outcome is recorded as it stands."""
    try:
        plan = await _plan(db, record, row, now)
    except Exception as exc:
        logger.warning("phone notification push for notice %s, reader %s not tried (%s); given back for the next pass",
                       record.get("notice_id"), record.get("user_id"), type(exc).__name__)
        await _give_back(db, record, now, first_pickup=first_pickup)
        return None
    if isinstance(plan, str):
        return plan   # settled without a send
    return await _send(db, record, now, **plan)


async def _give_back(db, record: Dict[str, Any], now: datetime, *, first_pickup: bool) -> None:
    held = {"_id": record["_id"], "attempt_token": record["attempt_token"], "state": SENDING}
    try:
        if first_pickup:
            await _deliveries(db).delete_one(held)
        else:
            await _deliveries(db).update_one(held, {"$set": {
                "state": DEFERRED, "until": record.get("until"), "window": record.get("window"),
                "reason": record.get("reason"), "updated_at": _iso(now)}, "$unset": {"lease_until": ""}})
    except Exception as exc:   # its lease ends and the next pass reads it as not known: never sent twice
        logger.warning("phone notification push for notice %s, reader %s could not be given back (%s)",
                       record.get("notice_id"), record.get("user_id"), type(exc).__name__)


async def _plan(db, record: Dict[str, Any], row: Optional[Dict[str, Any]], now: datetime) -> Any:
    """Everything before a send: the outcome when the push is settled without one (a state), or what to send
    ({"cls", "devices", "bearer"}). Nothing here contacts FCM."""
    from core import fcm_push
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    if row is None:   # a released push: its notice, as it is now
        row = await db.notifications.find_one({"id": record["notice_id"], "user_id": record["user_id"]}, {"_id": 0})
        if row is None:
            return await _settle(db, record, NOT_SENT, now, reason=NOTICE_GONE)
    cls, event = classify(row) or (record["class"], record["event"])   # read from the row, as at its first pickup
    user = await db.users.find_one({"id": record["user_id"]}, {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1,
                                                                "role": 1})
    if not principal_is_current(user):
        return await _settle(db, record, NOT_SENT, now, reason=ACCOUNT_NOT_ACTIVE)
    if event == "utility_failure" and not await _is_lead(db, row, user):
        return await _settle(db, record, NOT_SENT, now, reason=NOT_A_LEAD)
    if cls == SAME_DAY:
        from notifications import _get_user_prefs
        prefs = await _get_user_prefs(db, record["user_id"])
        if not choice(prefs)[SAME_DAY].get(event, True):
            return await _settle(db, record, TURNED_OFF, now)
        from core import recipient_quiet_hours as rqh
        from core.barn_clock import barn_settings
        settings = rqh.effective(prefs if rqh.enabled() else {}, await barn_settings(db, await _barn_of(db, row, user)))
        until = rqh.hold_until(settings, now)
        if until is not None:
            return await _settle(db, record, DEFERRED, now, until=_iso(until), reason="quiet_hours",
                                 window=rqh.window_record(settings, until))
    if not fcm_push.fcm_configured():
        return await _settle(db, record, NOT_CONFIGURED, now)
    devices = [d for d in await db.push_device_tokens.find(
        {"user_id": record["user_id"], "enabled": True, "provider": fcm_push.PROVIDER},
        {"_id": 1, "push_token": 1}).to_list(None) if d.get("push_token")]
    if not devices:
        return await _settle(db, record, NO_DEVICE, now)
    from core.lock_screen import require_generic
    require_generic(TITLE, SAFETY_PREVIEW if cls == SAFETY else SAME_DAY_PREVIEW, DATA)
    # One token for every device of this push, fetched off the event loop: google-auth's refresh is a blocking request.
    bearer = await asyncio.to_thread(fcm_push.access_token)
    return {"cls": cls, "devices": devices, "bearer": bearer}


async def _is_lead(db, row: Mapping[str, Any], user: Mapping[str, Any]) -> bool:
    """The reader holds a lead role in the notice's barn (their home barn's role, or a second barn's membership)."""
    from core import facility_maintenance as fm
    if row.get("barn_id"):
        person = await fm.barn_principal(db, row["barn_id"], user.get("id"))
        return bool(person) and person.get("role") in fm.LEAD_ROLES
    return user.get("role") in fm.LEAD_ROLES


# What FCM can be said not to have received: the connection never opened. Anything else that stops a send may come
# after Google took it, so its outcome is not known.
_NOTHING_SENT = (httpx.ConnectError, httpx.ConnectTimeout)


async def _send(db, record: Dict[str, Any], now: datetime, *, cls: str, devices: List[Dict[str, Any]],
                bearer: str) -> str:
    from core import fcm_push
    body = SAFETY_PREVIEW if cls == SAFETY else SAME_DAY_PREVIEW
    accepted, failed, unknown, errors = 0, 0, 0, {}
    for device in devices:
        try:
            answer = await fcm_push.send_message(device["push_token"], title=TITLE, body=body, data=dict(DATA),
                                                 bearer=bearer)
        except _NOTHING_SENT as exc:
            logger.warning("phone notification push: no connection to FCM for one device (%s)", type(exc).__name__)
            answer = {"provider_ok": False, "error": "connect_error"}
        except Exception as exc:
            logger.warning("phone notification push: no answer for one device (%s)", type(exc).__name__)
            unknown += 1
            errors["no_answer"] = errors.get("no_answer", 0) + 1
            continue
        if answer.get("provider_ok"):
            accepted += 1
            continue
        failed += 1
        code = str(answer.get("fcm_error_code") or answer.get("fcm_error_status") or answer.get("error")
                   or f"http_{answer.get('http_status')}")
        errors[code] = errors.get(code, 0) + 1
        reason = _DROP.get(answer.get("fcm_error_code"))
        if reason:
            await db.push_device_tokens.update_one({"_id": device["_id"], "enabled": True}, {"$set": {
                "enabled": False, "disabled_at": _iso(now), "disabled_reason": reason, "updated_at": _iso(now)}})
    counts = {"devices_failed": failed, "devices_unknown": unknown, **({"device_errors": errors} if errors else {})}
    if accepted:
        return await _settle(db, record, ACCEPTED, now, device_count=accepted, **counts)
    return await _settle(db, record, UNKNOWN if unknown else FAILED, now, **counts)


async def _barn_of(db, row: Mapping[str, Any], user: Mapping[str, Any]) -> Optional[str]:
    """The barn whose quiet hours apply, as for the reader's email: the notice's barn; for a task notice (which names
    none), its task event's; else the reader's own barn."""
    if row.get("barn_id"):
        return row["barn_id"]
    if str(row.get("event_type") or "").startswith("task.") and row.get("event_id"):
        from core.task_event_scope import event_barn
        event = await db.task_events.find_one({"id": row["event_id"]}, {"_id": 0, "barn_id": 1, "tenant_id": 1})
        if event and event_barn(event):
            return event_barn(event)
    from core.tenancy import resolve_barn_id
    return resolve_barn_id(user)


async def _settle(db, record: Dict[str, Any], state: str, now: datetime, **fields: Any) -> str:
    """Record the outcome on the push this pass holds (its attempt token), and nothing else. A push that waited keeps
    when it was due (``until``, ``window``); the quiet-hours reason goes once it is no longer waiting."""
    unset = {"lease_until": ""}
    if "reason" not in fields:
        unset["reason"] = ""
    await _deliveries(db).update_one(
        {"_id": record["_id"], "attempt_token": record["attempt_token"], "state": SENDING},
        {"$set": {"state": state, "updated_at": _iso(now), **fields}, "$unset": unset})
    return state
