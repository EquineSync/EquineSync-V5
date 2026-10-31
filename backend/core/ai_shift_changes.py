"""B4 shift changes: "What changed in feed and turnout since yesterday?" (FF-38-R011, Barn Operations).

Behind ``AI_FEATURES=assistant_shift_changes``. For barn managers (and admins),
who may read every source below. The window is from the start of yesterday in
the barn's time zone until now. Only changes that leave a record with a time
can be listed, so each source here is one that keeps history:

- feed, hay and turnout profile versions (``care_plan_changes``: before and after,
  reason, effective date); the clinical ``meds_with_feed`` and turnout behaviour
  notes are left out (no feeding advice, FF-38-R009);
- care-profile section edits that record only which fields changed
  (``horse_ledger_audit``): the page says the fields changed, not what to;
- a meal switched on or off for a horse (``audit_log`` horse.feed_schedule.*);
- turnout and living-location plan changes, not status updates
  (``backlog_audit_events`` for pasture-schedule and stall-map, classified with
  core/turnout_plans.is_plan_change).

People are shown by role, never by name, and young riders' names are withheld
from free text (core/ai_minor_names). Nothing is changed or sent.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from core.ai_cited_summaries import Spec, fail, text
from core.ai_features import ASSISTANT_SHIFT_CHANGES
from core.barn_scope import role_of
from core.tenancy import resolve_barn_id

FEATURE = ASSISTANT_SHIFT_CHANGES
ROLES = frozenset({"admin", "barn_manager"})
CAP = 20  # per source; the rest is counted in omitted
SECTIONS = ("feeding", "hay_access", "turnout")
LEFT_OUT = {"feeding": {"meds_with_feed"}, "turnout": {"avoid", "injury_risk_notes", "catching_notes"}}
TURNOUT_MODULES = ("pasture-schedule", "stall-map")
PLAN_KEYS = {"pasture-schedule": ("pasture", "group_name", "horse_names", "start_time", "end_time", "weather_rule"),
             "stall-map": ("stall_id", "horse_name", "status")}
NOTICE = ("This lists only changes EquineSync keeps a record of. Edits to a horse's own feed-plan text, stall or "
          "turnout group, and meals added to or removed from the barn's feed schedule, leave no history and are "
          "not shown. It restates the records and is not feeding advice.")


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("The shift changes summary is for barn managers.", 403)
    return reader


def _render(value, limit=500):
    if value is None or isinstance(value, (str, int, float, bool)):
        return text(value, limit)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)[:limit]


def _leaf(section, path):
    """A profile-audit field path without its section prefix ("feeding.meds_with_feed" -> "meds_with_feed")."""
    return path[len(section) + 1:] if section and path.startswith(section + ".") else path


def _kept(section, values):
    drop = LEFT_OUT.get(section, set())
    return {k: v for k, v in (values or {}).items() if k not in drop and not any(k.startswith(d + ".") for d in drop)}


async def _names(db, barn_id, ids):
    if not ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(500)
    return {r["id"]: r.get("barn_name") or r.get("name") for r in rows}


async def _capped(collection, query, sort):
    rows = await collection.find(query, {"_id": 0}).sort(sort).limit(CAP + 1).to_list(CAP + 1)
    extra = await collection.count_documents(query) - CAP if len(rows) > CAP else 0
    return rows[:CAP], max(0, extra)


async def sources(db, reader):
    from core.ai_minor_names import barn_minor_names, redactor, scrub
    from core.barn_clock import barn_zone, local_day_bounds
    from core.helpers import iso
    from core.turnout_plans import is_plan_change

    barn_id = resolve_barn_id(reader)
    zone = await barn_zone(db, barn_id)
    now = datetime.now(timezone.utc)
    start, _ = local_day_bounds(now - timedelta(days=1), zone)
    since = iso(start)
    clean = redactor(await barn_minor_names(db, reader))
    rows, omitted = [], 0

    changes, more = await _capped(db.care_plan_changes, {"barn_id": barn_id, "created_at": {"$gte": since}},
                                  [("created_at", 1), ("id", 1)])
    omitted += more
    audits, more = await _capped(db.horse_ledger_audit, {"barn_id": barn_id, "section": {"$in": list(SECTIONS)},
                                                          "action": "updated", "ts": {"$gte": since}}, [("ts", 1), ("id", 1)])
    omitted += more
    meals, more = await _capped(db.audit_log, {"barn_id": barn_id, "ts": {"$gte": since},
                                                "action": {"$in": ["horse.feed_schedule.on", "horse.feed_schedule.off"]}},
                                [("ts", 1), ("id", 1)])
    omitted += more
    names = await _names(db, barn_id, {r.get("horse_id") for r in changes + audits if r.get("horse_id")}
                         | {m.get("resource_id") for m in meals if m.get("resource_id")})

    for change in changes:
        sections = {s: v for s, v in (change.get("sections") or {}).items() if s in SECTIONS}
        if not sections:
            continue
        previous = change.get("previous") or {}
        horse = names.get(change.get("horse_id")) or "a horse"
        values = {"horse": horse, "effective_date": change.get("effective_date"), "reason": _render(change.get("reason"), 500)}
        for section, new in sections.items():
            values[f"{section}_now"] = _render(_kept(section, new))
            values[f"{section}_before"] = _render(_kept(section, previous.get(section)))
        rows.append({"id": "care_plan_change:" + change["id"], "kind": "feed_plan_version",
                     "label": f"Care plan change: {horse}, {', '.join(sections)}", "values": values,
                     "as_of": change.get("created_at")})
    for row in audits:
        horse = names.get(row.get("horse_id")) or "a horse"
        section = row.get("section")
        drop = LEFT_OUT.get(section, set())
        paths = [p for p in row.get("field_paths") or []
                 if not any(_leaf(section, p) == d or _leaf(section, p).startswith(d + ".") for d in drop)]
        if not paths:
            continue
        rows.append({"id": "profile_edit:" + row["id"], "kind": "profile_fields_edited",
                     "label": f"{row.get('section')} fields edited: {horse}",
                     "values": {"horse": horse, "section": row.get("section"), "fields": paths,
                                "by_role": row.get("actor_role"), "values_recorded": False},
                     "as_of": row.get("ts")})
    for row in meals:
        horse = names.get(row.get("resource_id")) or "a horse"
        on = row.get("action", "").endswith(".on")
        rows.append({"id": "meal:" + row["id"], "kind": "feed_schedule_change",
                     "label": f"Meal {'on' if on else 'off'}: {horse}",
                     "values": {"horse": horse, "meal": _render((row.get("metadata") or {}).get("meal"), 50),
                                "switched": "on" if on else "off", "by_role": row.get("actor_role")},
                     "as_of": row.get("ts")})

    events = await db.backlog_audit_events.find(
        {"barn_id": barn_id, "module_key": {"$in": list(TURNOUT_MODULES)}, "created_at": {"$gte": since}},
        {"_id": 0}).sort([("created_at", 1), ("id", 1)]).to_list(500)
    plans = []
    for event in events:
        before = (event.get("before") or {}).get("data")
        after = (event.get("after") or {}).get("data") or {}
        archived = event.get("action") == "record_archived"
        if is_plan_change(event.get("module_key"), after if not archived else (before or {}), before if not archived else None, archived):
            plans.append(event)
    omitted += max(0, len(plans) - CAP)
    for event in plans[:CAP]:
        module = event.get("module_key")
        before = (event.get("before") or {}).get("data") or {}
        after = (event.get("after") or {}).get("data") or {}
        keys = PLAN_KEYS[module]
        what = {"record_created": "added", "record_archived": "ended"}.get(event.get("action"), "changed")
        place = after.get("pasture") or after.get("stall_id") or before.get("pasture") or before.get("stall_id") or ""
        rows.append({"id": "turnout_plan:" + event["id"], "kind": "turnout_plan_version",
                     "label": f"{'Turnout plan' if module == 'pasture-schedule' else 'Stall assignment'} {what} {place}".strip(),
                     "values": {"change": what, "by_role": event.get("actor_role"),
                                **{f"{k}_now": _render(after.get(k), 300) for k in keys if after.get(k) not in (None, "")},
                                **{f"{k}_before": _render(before.get(k), 300) for k in keys
                                   if before.get(k) not in (None, "") and before.get(k) != after.get(k)}},
                     "as_of": event.get("created_at")})

    rows.sort(key=lambda r: (str(r.get("as_of") or ""), r["id"]))
    scope = {"since": since, "barn_day": start.astimezone(zone).date().isoformat(), "timezone": str(zone.key)}
    # Free text (reasons, notes, horse names) never carries a young rider's name.
    rows = [{**row, "label": clean(row["label"], 160), "values": scrub(row["values"], clean)} for row in rows]
    return {"scope": scope, "sources": rows, "omitted": omitted}


SPEC = Spec(
    kind="shift-changes", feature=FEATURE, label="Feed and turnout changes since yesterday", actor=actor, sources=sources,
    prompt=("List what changed in horses' feed, hay and turnout since yesterday from the separately identified "
            "care-plan versions, profile edits, meal switches and turnout or stall plan changes. Say what changed "
            "from and to where the record has both, and only that fields were edited where it does not. Do not give "
            "feeding or turnout advice, and do not judge whether a change was right."),
    notice=NOTICE,
)
