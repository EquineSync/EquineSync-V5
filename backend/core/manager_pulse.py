"""FF-29-R005 PR 1 (#1701 item 12), switched behind COMMS_FEATURES=manager_pulse: barn management's pulse of the
barn's current exceptions, one source at a time, each with when it was read and where it lives.

Each item keeps four things apart (FF-29-AC005), each read from the record that holds it:

* ``notice``: whether the reader read their own notice about it (``notifications.read_at``), or ``none`` when they
  were sent none. Care alerts and owner requests send no inbox notice (``not_sent``). One ``care.missed`` notice tells
  a reader about every miss of its sweep it covers, though it names only the first (core/care_lifecycle
  .sweep_missed_care): a miss is matched to it by that id, or by the sweep's moment and barn, which the notice and each
  miss share, when the notice covers the miss's horses (``subject_horse_ids``: a reader fenced off a horse was told
  nothing about it). For barn management, who are told every unfenced miss of a sweep, that match is exact.
* ``acknowledged``: who acknowledged it and when, and for a miss the action taken and why (core/care_lifecycle).
* ``responded``: owner requests only, as staff answer them (``in_progress``, or a staff note). No responded-at is
  stored, so the request's ``updated_at`` stands in.
* ``work``: the work itself, ``open`` until it ends. A miss's task keeps its own status (``completed``,
  ``skipped`` or ``cancelled`` once it ends, ``missing`` if its task is gone, which leaves no work open): reading the
  notice or acknowledging the miss never ends it. A miss stays
  until it is acknowledged and its task has ended; an acknowledged miss whose task stays open shows for
  ACKNOWLEDGED_DAYS after it was acknowledged, with the action taken and why.

It only reads. backend/routes/pulse.py and Care's files are unchanged, and Need help is reported as it is, never
switched on. FD-27: a horse whose owner removed the reader is left out of every source. Owner requests are listed only
for those who can open them (GET /horse-ledger/{id}/owner-service-requests: admin and barn manager).

A horse no longer in this barn (the lead, #1701 comments 7667143793 and 7692089324): one that moved to another barn
(core/horse_moves) or whose row is gone leaves its rows here, under this barn's barn_id. Its open care alerts and owner
requests can't be opened or settled from this barn (each reads the horse within the reader's barn), so they are left out
and counted (``not_in_barn``). Its misses stay, as Today lists them and this barn can acknowledge them. Which horses are
here, and their names, are read once per pulse, within this barn: one that isn't is named NOT_HERE. Nothing is written.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List

from core import comms_features

LIMIT = 200
ACKNOWLEDGED_DAYS = 7
ACKNOWLEDGED_READ = 2000   # acknowledged misses read per pulse, within ACKNOWLEDGED_DAYS
ENDED_TASK_STATUSES = frozenset({"completed", "skipped", "cancelled"})   # routes/pulse.py COMPLETED_TASK_STATUSES
REQUEST_READERS = frozenset({"admin", "barn_manager"})   # routes/horse_ledger.py owner-service-requests
ALERT_TYPES = {"feed": "Feed", "hay": "Hay", "hay_net": "Hay net", "water": "Water", "bedding": "Bedding",
               "general": "General"}   # frontend/src/pages/CareLedgerTab.jsx ALERT_TYPE_LABELS
REQUEST_TYPES = {"question": "Question", "care_follow_up": "Care follow-up",
                 "appointment_request": "Appointment request", "other": "Other request"}
NOT_HERE = "A horse no longer in this barn"


def enabled() -> bool:
    return comms_features.enabled(comms_features.MANAGER_PULSE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _source(key: str, label: str, link, items: List[Dict[str, Any]], more: bool, state: str = "listed"):
    # Stamped when this source's read is finished, so each says how current it is.
    return {"key": key, "label": label, "as_of": _now(), "link": link, "state": state, "items": items, "more": more}


def _words(code: Any, labels: Dict[str, str], fallback: str) -> str:
    code = str(code or "").strip()
    return labels.get(code) or (code.replace("_", " ").capitalize() if code else fallback)


async def _names(db, collection: str, ids: Iterable[Any], field: str) -> Dict[str, str]:
    wanted = sorted({str(i) for i in ids if i})
    if not wanted:
        return {}
    rows = await db[collection].find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, field: 1}).to_list(len(wanted))
    return {r["id"]: r.get(field) for r in rows if r.get(field)}


async def _horses_here(db, barn_id: str) -> Dict[str, Any]:
    """The horses in this barn now, by id, with their names: read once per pulse, never another barn's."""
    rows = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1}).to_list(None)
    return {r["id"]: r.get("name") for r in rows if r.get("id")}


def _named(here: Dict[str, Any], horse_id: Any, fallback: Any) -> Any:
    """A horse's name within this barn; NOT_HERE for one that isn't in it now. A row naming no horse keeps
    ``fallback``: it isn't a horse no longer here (the lead, #1985 comment 7694478560)."""
    if not horse_id:
        return fallback
    if horse_id not in here:
        return NOT_HERE
    return here[horse_id] or fallback


def _miss_names(here: Dict[str, Any], horse_ids: List[Any]) -> List[Any]:
    """A miss's horses by name within this barn, saying NOT_HERE once however many aren't here now."""
    names: List[Any] = []
    for h in horse_ids:
        name = _named(here, h, h)
        if name != NOT_HERE or NOT_HERE not in names:
            names.append(name)
    return names


def _horse_link(horse_id: Any) -> Any:
    return f"/horses/{horse_id}?tab=care" if horse_id else None


async def _leave_out_not_here(db, collection: str, query: Dict[str, Any], here: Dict[str, Any],
                              fenced: List[str]) -> int:
    """Narrow ``query`` (already fenced) to horses in this barn now; how many of its rows that leaves out."""
    gone = sorted({str(i) for i in await db[collection].distinct("horse_id", query) if i and i not in here})
    if not gone:
        return 0
    left_out = await db[collection].count_documents({**query, "horse_id": {"$in": gone}})
    query["horse_id"] = {"$nin": sorted({*fenced, *gone})}
    return left_out


async def _misses_acknowledged_recently(db, barn_id: str, fenced: List[str]) -> List[Dict[str, Any]]:
    """Misses acknowledged within ACKNOWLEDGED_DAYS, with list_misses' FD-27 clause (named in _missed_care)."""
    since = (datetime.now(timezone.utc) - timedelta(days=ACKNOWLEDGED_DAYS)).isoformat()
    query: Dict[str, Any] = {"barn_id": barn_id, "acknowledged_at": {"$gte": since}}
    if fenced:
        query["horse_ids"] = {"$nin": fenced}
    fields = {"_id": 0, **{f: 1 for f in ("id", "task_id", "task_title", "category", "horse_ids", "missed_at",
                                            "acknowledged_at", "acknowledged_by_name", "reason", "action_taken")}}
    return await db.care_misses.find(query, fields).sort("acknowledged_at", -1).to_list(ACKNOWLEDGED_READ + 1)


async def _missed_care(db, user: Dict[str, Any], barn_id: str, fenced: List[str], here: Dict[str, Any]) -> Dict[str, Any]:
    from core import care_lifecycle
    unacknowledged = await care_lifecycle.list_misses(db, barn_id, limit=LIMIT + 1, fenced_horse_ids=fenced)
    acknowledged = await _misses_acknowledged_recently(db, barn_id, fenced)
    # The acknowledged read is the later one: a miss acknowledged between the two reads keeps its acknowledgment.
    rows = {r["id"]: r for r in [*unacknowledged, *acknowledged]}
    task_ids = sorted({r.get("task_id") for r in rows.values() if r.get("task_id")})
    tasks = {t["id"]: t.get("status") for t in await db.tasks.find(
        {"id": {"$in": task_ids}}, {"_id": 0, "id": 1, "status": 1}).to_list(None)} if task_ids else {}

    def work(r):
        if r.get("task_id") not in tasks:
            return "missing"
        status = tasks[r.get("task_id")]
        return status if status in ENDED_TASK_STATUSES else "open"
    # Settled once both: acknowledged with what was done, and its task ended.
    keep = sorted((r for r in rows.values() if not (r.get("acknowledged_at") and work(r) != "open")),
                  key=lambda r: str(r.get("missed_at") or ""), reverse=True)
    more = len(keep) > LIMIT or len(unacknowledged) > LIMIT or len(acknowledged) > ACKNOWLEDGED_READ
    keep = keep[:LIMIT]
    # Named here, within this barn, from the pulse's one read: acknowledged rows don't come through list_misses.
    for r in keep:
        r["horse_names"] = _miss_names(here, r.get("horse_ids") or [])
    notices = await db.notifications.find(
        {"user_id": user.get("id"), "event_type": "care.missed",
         "$or": [{"event_id": {"$in": [r["id"] for r in keep]}},
                 {"occurred_at": {"$in": sorted({r["missed_at"] for r in keep if r.get("missed_at")})}}]},
        {"_id": 0, "event_id": 1, "occurred_at": 1, "barn_id": 1, "read_at": 1, "subject_horse_ids": 1}).to_list(None)
    by_id = {n["event_id"]: n for n in notices if n.get("event_id")}
    by_sweep: Dict[str, List[Dict[str, Any]]] = {}
    for n in notices:
        if n.get("barn_id") == barn_id and n.get("occurred_at"):
            by_sweep.setdefault(n["occurred_at"], []).append(n)

    def covering(r):
        horses = set(r.get("horse_ids") or [])
        return next((n for n in by_sweep.get(r.get("missed_at"), [])
                     if horses <= set(n.get("subject_horse_ids") or [])), None)
    items = []
    for r in keep:
        acknowledged_by = None
        if r.get("acknowledged_at"):
            acknowledged_by = {"at": r["acknowledged_at"], "by": r.get("acknowledged_by_name") or "Someone",
                               "action_taken": r.get("action_taken"), "reason": r.get("reason")}
        notice = by_id.get(r["id"]) or covering(r)
        # A task's title may name its horse (a feed task's always does, core/feed_schedule.task_template_doc): a miss
        # naming a horse no longer here is titled by its category alone (the lead, #1985 comment 7694478560).
        gone = any(h and h not in here for h in (r.get("horse_ids") or []))
        title = (f"{_words(r.get('category'), {}, 'Care')} task" if gone
                 else r.get("task_title") or _words(r.get("category"), {}, "Care task"))
        items.append({"id": r["id"], "kind": "missed_care", "title": title,
                      "horses": list(r.get("horse_names") or []), "since": r.get("missed_at"),
                      # Today's missed-care list holds unacknowledged misses only: nothing to open for one acknowledged.
                      "link": None if acknowledged_by else f"/today?missId={r['id']}",
                      "status": "acknowledged" if acknowledged_by else "missed",
                      "notice": "none" if notice is None else ("read" if notice.get("read_at") else "unread"),
                      "acknowledged": acknowledged_by, "responded": None, "work": work(r)})
    return _source("missed_care", "Missed care", "/today", items, more)


async def _care_alerts(db, barn_id: str, fenced: List[str], here: Dict[str, Any]) -> Dict[str, Any]:
    query: Dict[str, Any] = {"barn_id": barn_id, "status": {"$in": ["open", "acknowledged"]}}
    if fenced:
        query["horse_id"] = {"$nin": fenced}
    not_here = await _leave_out_not_here(db, "horse_ledger_alerts", query, here, fenced)
    rows = await db.horse_ledger_alerts.find(query, {"_id": 0}).sort(
        [("severity_rank", -1), ("first_seen_at", -1)]).to_list(LIMIT + 1)
    more, rows = len(rows) > LIMIT, rows[:LIMIT]
    people = await _names(db, "users", (r.get("acknowledged_by_user_id") for r in rows), "full_name")
    items = []
    for r in rows:
        acknowledged = None
        if r.get("status") == "acknowledged":
            acknowledged = {"at": r.get("acknowledged_at"),
                            "by": people.get(r.get("acknowledged_by_user_id")) or "Someone"}
        items.append({"id": r["id"], "kind": "care_alert", "title": f"{_words(r.get('alert_type'), ALERT_TYPES, 'Care')} alert",
                      "severity": r.get("severity"), "horses": [_named(here, r.get("horse_id"), "A horse")],
                      "since": r.get("first_seen_at"), "link": _horse_link(r.get("horse_id")),
                      "status": r.get("status"), "notice": "not_sent", "acknowledged": acknowledged, "responded": None,
                      "work": "open"})
    return {**_source("care_alerts", "Care alerts", None, items, more), "not_in_barn": not_here}


async def _owner_requests(db, barn_id: str, fenced: List[str], here: Dict[str, Any]) -> Dict[str, Any]:
    query: Dict[str, Any] = {"barn_id": barn_id, "source": "owner_care_ledger", "status": {"$in": ["new", "in_progress"]}}
    if fenced:
        query["horse_id"] = {"$nin": fenced}
    not_here = await _leave_out_not_here(db, "service_requests", query, here, fenced)
    rows = await db.service_requests.find(query, {"_id": 0, "staff_note": 1, "id": 1, "horse_id": 1, "status": 1,
                                                  "request_type": 1, "created_at": 1, "updated_at": 1}
                                          ).sort("created_at", -1).to_list(LIMIT + 1)
    more, rows = len(rows) > LIMIT, rows[:LIMIT]
    items = []
    for r in rows:
        responded = None
        if r.get("status") == "in_progress":
            responded = {"at": r.get("updated_at"), "how": "in_progress"}
        elif str(r.get("staff_note") or "").strip():
            responded = {"at": r.get("updated_at"), "how": "note"}   # that there is one, never what it says
        items.append({"id": r["id"], "kind": "owner_request",
                      "title": _words(r.get("request_type"), REQUEST_TYPES, "Request"),
                      "horses": [_named(here, r.get("horse_id"), "A horse")], "since": r.get("created_at"),
                      "link": _horse_link(r.get("horse_id")), "status": r.get("status"),
                      "notice": "not_sent", "acknowledged": None, "responded": responded, "work": "open"})
    return {**_source("owner_requests", "Owner requests", None, items, more), "not_in_barn": not_here}


async def _need_help(db, barn_id: str) -> Dict[str, Any]:
    from core import care_help
    # Read only: care_help.settings answers a default for a barn with no row and writes nothing.
    settings = await care_help.settings(db, barn_id) if care_help.enabled() else {}
    on = settings.get("need_help_enabled") is True
    # On, but none of its named recipients can take a request now (care_help.status says the same to coordinators).
    nobody = on and not await care_help.current_recipients(db, barn_id, settings.get("recipient_user_ids") or [])
    out = _source("need_help", "Need help", "/care/help" if on else None, [], False, state="on" if on else "off")
    out["reaches_nobody"] = bool(nobody)
    return out


async def build(db, user: Dict[str, Any]) -> Dict[str, Any]:
    from core.horse_scope import fenced_horse_ids
    from core.tenancy import resolve_barn_id
    from core.barn_scope import role_of
    barn_id = resolve_barn_id(user)
    fenced = await fenced_horse_ids(db, user, barn_id)
    here = await _horses_here(db, barn_id)   # once per pulse: every source judges and names horses by this one read
    sources = [await _missed_care(db, user, barn_id, fenced, here), await _care_alerts(db, barn_id, fenced, here)]
    if role_of(user) in REQUEST_READERS:
        sources.append(await _owner_requests(db, barn_id, fenced, here))
    sources.append(await _need_help(db, barn_id))
    return {"barn_id": barn_id, "sources": sources}
