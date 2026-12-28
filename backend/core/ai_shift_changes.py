"""B4 shift changes: "What changed in feed and turnout since yesterday?" (FF-38-R011, Barn Operations).

Behind ``AI_FEATURES=assistant_shift_changes``. For barn managers (and admins),
who may read every source below. The window is from the start of yesterday in
the barn's time zone until now. Only changes that leave a record with a time
can be listed, so each source here is one that keeps history:

- feed, hay and turnout profile versions (``care_plan_changes``: before and after,
  reason, effective date); medication, allergy, restriction, sensitivity and
  behaviour notes are left out (no feeding or health advice, FF-38-R009), and a
  change only to those fields is not shown at all;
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
from datetime import datetime, time, timedelta, timezone

from core.ai_cited_summaries import Spec, fail
from core.ai_features import ASSISTANT_SHIFT_CHANGES
from core.barn_scope import role_of
from core.tenancy import resolve_barn_id

FEATURE = ASSISTANT_SHIFT_CHANGES
ROLES = frozenset({"admin", "barn_manager"})
CAP = 20  # shown per source, newest first; the rest is counted in omitted
READ = 2000  # rows read per source in the window; any beyond are counted, not classified
SECTIONS = ("feeding", "hay_access", "turnout")
# Clinical, allergy, restriction and behaviour notes stay out (no feeding or health advice, FF-38-R009).
LEFT_OUT = {"feeding": {"meds_with_feed", "sensitivities", "staff_only_warnings", "special_handling_notes"},
            "hay_access": {"allergy_restriction_notes", "restriction_flags"},
            "turnout": {"avoid", "injury_risk_notes", "catching_notes", "grass_restrictions", "mud_restrictions"}}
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


def _render(value, clean, limit=500):
    """Free text for the provider: young riders' names withheld first, then shortened
    (core/ai_minor_names: never cut a name before it is redacted)."""
    if value is None or isinstance(value, (int, float, bool)):
        return value
    from core.ai_minor_names import withheld_fields
    if isinstance(value, str):
        return clean(value, limit)
    # The strings are masked before dumping: an escaped newline would hide the name after it.
    return clean(json.dumps(withheld_fields(value, clean), sort_keys=True, ensure_ascii=False, default=str), limit)


def _name_key(name):
    return " ".join(str(name).split()).lower()


async def _typed_horses(db, barn_id, plans, clean):
    """The names of the barn's horses, to find in turnout lists someone typed. Read only if such a list names a young
    rider or a horse that shares a word with one."""
    typed = [((event.get(side) or {}).get("data") or {}).get("horse_names") for event in plans for side in ("before", "after")]
    if not any(isinstance(text, str) and clean(text, None) != text for text in typed):
        return frozenset()
    rows = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "name": 1, "barn_name": 1}).to_list(1000)
    return frozenset(_name_key(n) for row in rows for n in (row.get("name"), row.get("barn_name")) if n)


def _plan_value(key, value, clean, horses=frozenset()):
    """One field of a turnout or stall plan, as it may be sent. The horse fields hold names: one, a list, or a list
    someone typed, where only a part that is one of ``horses`` is a name and the rest ("not June") is typed text."""
    from core.ai_minor_names import horse_name_sent
    from core.turnout_plans import _names as plan_names
    if key == "horse_name":
        value = horse_name_sent(value, clean)
    elif key == "horse_names" and isinstance(value, list):
        value = [horse_name_sent(name, clean) for name in value]
    elif key == "horse_names" and isinstance(value, str) and clean(value, None) != value:
        value = ", ".join(horse_name_sent(name, clean) if _name_key(name) in horses else name for name in plan_names(value))
    return _render(value, clean, 300)


def _leaf(section, path):
    """A profile-audit field path without its section prefix ("feeding.meds_with_feed" -> "meds_with_feed")."""
    return path[len(section) + 1:] if section and path.startswith(section + ".") else path


def _kept(section, values):
    drop = LEFT_OUT.get(section, set())
    return {k: v for k, v in (values or {}).items() if k not in drop and not any(k.startswith(d + ".") for d in drop)}


async def _names(db, barn_id, ids, clean):
    """{horse id: its name as it may be sent}"""
    from core.ai_minor_names import horse_name_sent
    if not ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(500)
    return {r["id"]: horse_name_sent(r.get("barn_name") or r.get("name"), clean) for r in rows}


# Only the fields each source uses: a turnout audit event otherwise carries whole records
# (move history included), and this runs on every manager's Today page.
FIELDS = {
    "care_plan_changes": ("id", "horse_id", "sections", "previous", "reason", "effective_date", "created_at"),
    "horse_ledger_audit": ("id", "horse_id", "section", "field_paths", "actor_role", "ts"),
    "audit_log": ("id", "resource_id", "action", "metadata.meal", "actor_role", "ts"),
    "backlog_audit_events": ("id", "action", "module_key", "actor_role", "created_at", "before.data", "after.data"),
}


def _touches_left_out(change):
    """Did the change touch a field this summary never shows, in any section, before or after?
    A section outside SECTIONS (riding, handling, bedding) counts whole: the reason covers it too."""
    for side in ("sections", "previous"):
        for section, values in (change.get(side) or {}).items():
            if values and (section not in SECTIONS or set(values) - set(_kept(section, values))):
                return True
    return False


async def _window(db, name, query, field):
    """Every row in the window, newest first, and how many lie beyond the read bound."""
    collection = db[name]
    projection = {"_id": 0, **{key: 1 for key in FIELDS[name]}}
    rows = await collection.find(query, projection).sort([(field, -1), ("id", -1)]).limit(READ).to_list(READ)
    beyond = max(0, await collection.count_documents(query) - READ) if len(rows) >= READ else 0
    return rows, beyond


def _shown(rows):
    """The newest CAP rows a source shows, and how many it leaves out."""
    return rows[:CAP], max(0, len(rows) - CAP)


async def sources(db, reader):
    from core.ai_minor_names import barn_minor_names, redactor, scrub
    from core.barn_clock import barn_zone, local_day_bounds
    from core.helpers import iso
    from core.turnout_plans import _names as plan_names, is_plan_change

    barn_id = resolve_barn_id(reader)
    zone = await barn_zone(db, barn_id)
    # The start of yesterday's barn-local date (noon is inside that day whatever the clock change).
    yesterday = datetime.now(timezone.utc).astimezone(zone).date() - timedelta(days=1)
    start, _ = local_day_bounds(datetime.combine(yesterday, time(12), zone), zone)
    since = iso(start)
    clean = redactor(await barn_minor_names(db, reader))
    rows, omitted = [], 0
    from core.horse_scope import fence_clause   # FD-27: nothing about a horse whose owner removed the reader
    by_horse = await fence_clause(db, reader, "horse_id", barn_id)
    by_resource = await fence_clause(db, reader, "resource_id", barn_id)

    changes, beyond = await _window(db, "care_plan_changes", {"barn_id": barn_id, "created_at": {"$gte": since},
                                                             **by_horse}, "created_at")
    omitted += beyond
    audits, beyond = await _window(db, "horse_ledger_audit", {"barn_id": barn_id, "section": {"$in": list(SECTIONS)},
                                                           "action": "updated", "ts": {"$gte": since}, **by_horse}, "ts")
    omitted += beyond
    meals, beyond = await _window(db, "audit_log", {"barn_id": barn_id, "ts": {"$gte": since}, **by_resource,
                                                 "action": {"$in": ["horse.feed_schedule.on", "horse.feed_schedule.off"]}}, "ts")
    omitted += beyond

    # Filter first, then cap: a row that shows nothing never takes a slot or counts as left out.
    feed = []
    for change in changes:
        kept = {s: (_kept(s, v), _kept(s, (change.get("previous") or {}).get(s)))
                for s, v in (change.get("sections") or {}).items() if s in SECTIONS}
        kept = {s: pair for s, pair in kept.items() if pair[0] or pair[1]}
        if kept:  # a change only to left-out fields is not shown at all, reason included
            feed.append((change, kept))
    edits = []
    for row in audits:
        section = row.get("section")
        drop = LEFT_OUT.get(section, set())
        paths = [p for p in row.get("field_paths") or []
                 if not any(_leaf(section, p) == d or _leaf(section, p).startswith(d + ".") for d in drop)]
        if paths:
            edits.append((row, paths))
    feed, more = _shown(feed)
    omitted += more
    edits, more = _shown(edits)
    omitted += more
    meals, more = _shown(meals)
    omitted += more
    names = await _names(db, barn_id, {c.get("horse_id") for c, _ in feed if c.get("horse_id")}
                         | {r.get("horse_id") for r, _ in edits if r.get("horse_id")}
                         | {m.get("resource_id") for m in meals if m.get("resource_id")}, clean)

    for change, kept in feed:
        horse = names.get(change.get("horse_id")) or "a horse"
        # A free-text reason can name what was left out (a medication, an allergy), so it is
        # withheld whenever the change touched a left-out field.
        reason = None if _touches_left_out(change) else _render(change.get("reason"), clean, 500)
        values = {"horse": horse, "effective_date": change.get("effective_date"), "reason": reason,
                  **({"reason_withheld": True} if reason is None and change.get("reason") else {})}
        for section, (now_values, before_values) in kept.items():
            values[f"{section}_now"] = _render(now_values, clean)
            values[f"{section}_before"] = _render(before_values, clean)
        rows.append({"id": "care_plan_change:" + change["id"], "kind": "feed_plan_version",
                     "label": f"Care plan change: {horse}, {', '.join(kept)}", "values": values,
                     "as_of": change.get("created_at")})
    for row, paths in edits:
        horse = names.get(row.get("horse_id")) or "a horse"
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
                     "values": {"horse": horse, "meal": _render((row.get("metadata") or {}).get("meal"), clean, 50),
                                "switched": "on" if on else "off", "by_role": row.get("actor_role")},
                     "as_of": row.get("ts")})

    # Status updates (carrying out a plan) share these modules; every event in the window
    # is classified before any cap, so a busy day of status changes cannot hide a plan change.
    events, beyond = await _window(db, "backlog_audit_events", {"barn_id": barn_id, "module_key": {"$in": list(TURNOUT_MODULES)},
                                                             "created_at": {"$gte": since}}, "created_at")
    omitted += beyond
    # FD-27: turnout and stall plans name horses by name (horse_names, horse_name), not id; a plan naming a horse
    # whose owner removed the reader, by its name or barn name, is left out (one sharing that name with it too).
    fenced_names = set()
    if by_horse:
        fenced_rows = await db.horses.find({"id": {"$in": by_horse["horse_id"]["$nin"]}},
                                           {"_id": 0, "name": 1, "barn_name": 1}).to_list(1000)
        for horse in fenced_rows:
            fenced_names |= {" ".join(str(n).split()).lower() for n in (horse.get("name"), horse.get("barn_name")) if n}

    def names_a_fenced_horse(event) -> bool:
        for side in ("before", "after"):
            data = (event.get(side) or {}).get("data") or {}
            named = data.get("horse_names") or []
            # Free text on the pasture schedule ("June, Pip", or one per line), split as every other reader does.
            named = plan_names(named) if isinstance(named, str) else list(named)
            named.append(data.get("horse_name"))
            if any(n and " ".join(str(n).split()).lower() in fenced_names for n in named):
                return True
        return False
    events = [e for e in events if not names_a_fenced_horse(e)]
    plans = []
    for event in events:
        before = (event.get("before") or {}).get("data")
        after = (event.get("after") or {}).get("data") or {}
        archived = event.get("action") == "record_archived"
        if is_plan_change(event.get("module_key"), after if not archived else (before or {}), before if not archived else None, archived):
            plans.append(event)
    plans, more = _shown(plans)
    omitted += more
    horses = await _typed_horses(db, barn_id, plans, clean)
    for event in plans:
        module = event.get("module_key")
        before = (event.get("before") or {}).get("data") or {}
        after = (event.get("after") or {}).get("data") or {}
        keys = PLAN_KEYS[module]
        what = {"record_created": "added", "record_archived": "ended"}.get(event.get("action"), "changed")
        if what == "ended":  # an ended plan's values are what it was, never what is current
            values = {f"{k}_before": _plan_value(k, before.get(k) if before.get(k) not in (None, "") else after.get(k), clean, horses)
                      for k in keys if (before.get(k) or after.get(k)) not in (None, "")}
        else:
            values = {**{f"{k}_now": _plan_value(k, after.get(k), clean, horses) for k in keys if after.get(k) not in (None, "")},
                      **{f"{k}_before": _plan_value(k, before.get(k), clean, horses) for k in keys
                         if before.get(k) not in (None, "") and before.get(k) != after.get(k)}}
        place = after.get("pasture") or after.get("stall_id") or before.get("pasture") or before.get("stall_id") or ""
        rows.append({"id": "turnout_plan:" + event["id"], "kind": "turnout_plan_version",
                     "label": f"{'Turnout plan' if module == 'pasture-schedule' else 'Stall assignment'} {what} {place}".strip(),
                     "values": {"change": what, "by_role": event.get("actor_role"), **values},
                     "as_of": event.get("created_at")})

    # Newest first: if the provider limit trims the list, the oldest changes go first.
    rows.sort(key=lambda r: (str(r.get("as_of") or ""), r["id"]), reverse=True)
    scope = {"since": since, "barn_day": yesterday.isoformat(), "timezone": str(zone.key)}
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
