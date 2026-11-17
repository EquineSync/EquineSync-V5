"""
Owner daily digest — Phase-C (Feb 20 2026).

Composes calm, wellness-oriented summaries for horse owners. Designed
around the user's editorial direction:
  - reassuring · thoughtful · operationally aware · emotionally calm
  - concise summaries · meaningful updates · soft hierarchy
Exclusions are explicit (per OWNER_VISIBLE_CATEGORIES in task_engine):
  no stall cleaning, no turnout-only, no internal staffing chatter.
Founder, 31 Oct 2026 15:21Z: every care item reaches the owner. Categories
with no line of their own are counted as recorded (never described, no
notes or titles) beside the existing lines.
"""
from __future__ import annotations

import html as _html
import logging
import inspect
import os
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from typing import List, Dict, Optional, Set

from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from routes.owner import _friendly_title  # DRY: shared owner-facing title humanizer (added in 7D-2)

logger = logging.getLogger(__name__)

OWNER_DIGEST_CATEGORIES = {"medication", "farrier", "vet", "rehab", "feed"}
# Categories with no phrase of their own, counted in the "Also recorded" line.
RECORDED_CARE_LABELS = {"feed": "feeding", "turnout_out": "turnout", "turnout_in": "bringing in",
                        "stall_clean": "stall cleaning", "custom": "other care"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _fmt_date(dt: datetime) -> str:
    return dt.strftime("%A, %b %-d") if hasattr(dt, "strftime") else str(dt)


def _fmt_short(dt: datetime) -> str:
    return dt.strftime("%b %-d") if hasattr(dt, "strftime") else str(dt)


def _parse(s: str) -> datetime:
    if not s:
        return _now()
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------------------------------------------------------------------
# Pure composition helpers (testable in isolation, no DB)
# ---------------------------------------------------------------------------

def _vet_phrase(events: List[dict], horse_name: str) -> Optional[str]:
    completed = [e for e in events if e["event_type"] == "task.completed" and e.get("category") == "vet"]
    if not completed:
        return None
    e = completed[0]
    snap = e.get("payload_snapshot") or {}
    vet = snap.get("vet_name")
    title = snap.get("title") or "Vet visit"
    if vet:
        return f"{horse_name} had a {title.lower()} with {vet} today."
    return f"{horse_name} completed a {title.lower()} today."


def _farrier_phrase(events: List[dict], horse_name: str) -> Optional[str]:
    completed = [e for e in events if e["event_type"] == "task.completed" and e.get("category") == "farrier"]
    if not completed:
        return None
    e = completed[0]
    snap = e.get("payload_snapshot") or {}
    farrier = snap.get("farrier_name")
    if farrier:
        return f"{horse_name} had a farrier visit completed with {farrier}."
    return f"{horse_name} had a farrier visit completed today."


def _given_in_full(event: dict) -> bool:
    # "partial" and "issue" outcomes also close a task as task.completed when
    # care task outcomes are off; only a "done" (or legacy unset) outcome is a
    # dose given in full.
    return (event.get("payload_snapshot") or {}).get("outcome") in (None, "done")


def _skipped_doses_phrase(skipped: List[dict], horse_name: str, window_label: str) -> str:
    """Calm, but only what the events record (FF-29-R005/R008). A skip event
    carries its outcome (skipped or refused) and staff notes, nothing else: no
    rescheduled task and no vet note exist to point to, so neither is claimed.
    Staff notes never reach the owner."""
    if len(skipped) == 1:
        snap = skipped[0].get("payload_snapshot") or {}
        med = snap.get("title")
        if snap.get("outcome") == "refused":
            return f"{horse_name} declined {med or 'a dose'} {window_label}. Your team recorded it."
        if med:
            return f"{horse_name}'s {med} was not given {window_label}. Your team recorded it as skipped."
        return f"A dose for {horse_name} was not given {window_label}. Your team recorded it as skipped."
    refused = sum(1 for e in skipped if (e.get("payload_snapshot") or {}).get("outcome") == "refused")
    not_given = len(skipped) - refused
    parts = []
    if not_given:
        parts.append(f"{not_given} medication dose{'s' if not_given != 1 else ''} not given")
    if refused:
        noun = "" if not_given else f" medication dose{'s' if refused != 1 else ''}"
        parts.append(f"{refused}{noun} declined")
    return f"{horse_name} had {' and '.join(parts)} {window_label}. Your team recorded each one."


def _medication_phrase(events: List[dict], horse_name: str, window_label: str = "today") -> Optional[str]:
    completed = [e for e in events
                 if e.get("category") == "medication" and e["event_type"] == "task.completed"]
    skipped = [e for e in events
               if e.get("category") == "medication" and e["event_type"] == "task.skipped"]
    if not completed and not skipped:
        return None
    if skipped:
        return _skipped_doses_phrase(skipped, horse_name, window_label)
    if not all(_given_in_full(e) for e in completed):
        return f"Your team recorded {horse_name}'s medications {window_label}."
    if len(completed) == 1:
        snap = completed[0].get("payload_snapshot") or {}
        name = snap.get("title") or "medication"
        return f"{horse_name} received {name} {window_label}."
    return f"{horse_name} completed all scheduled medications {window_label}."


def _rehab_phrase(events: List[dict], horse_name: str) -> Optional[str]:
    completed = [e for e in events if e.get("category") == "rehab" and e["event_type"] == "task.completed"]
    if not completed:
        return None
    if len(completed) == 1:
        return f"{horse_name} completed a rehab session today."
    return f"{horse_name} completed {len(completed)} rehab sessions today."


def _upcoming_phrase(tasks: List[dict], horse_name: str) -> Optional[str]:
    """Tasks within the next 7 days. Soft, anticipatory phrasing."""
    if not tasks:
        return None
    # Group by category, then describe the soonest
    by_cat: Dict[str, list] = defaultdict(list)
    for t in tasks:
        by_cat[t.get("category", "custom")].append(t)
    lines = []
    if by_cat.get("vet"):
        next_v = by_cat["vet"][0]
        when = _parse(next_v["scheduled_at"])
        # Humanize the title so an engine token (e.g. "Follow-up: vetfu-<uuid>")
        # never reaches an owner. _friendly_title returns the human-entered text
        # verbatim, or a clean category/follow-up label when it's empty/id-like.
        raw_title = (next_v.get("title") or (next_v.get("payload") or {}).get("title") or "").strip()
        friendly = _friendly_title(raw_title, "vet")
        if friendly == raw_title and raw_title:
            # Genuine human title (e.g. "Spring Vaccines") — keep natural plural phrasing.
            lines.append(f"{friendly} are scheduled for {_fmt_date(when)}.")
        else:
            # Sanitized/label fallback — calm singular phrasing, no raw id.
            lines.append(f"A {friendly.lower()} is scheduled for {_fmt_date(when)}.")
    if by_cat.get("farrier"):
        next_f = by_cat["farrier"][0]
        when = _parse(next_f["scheduled_at"])
        lines.append(f"Farrier visit for {horse_name} scheduled for {_fmt_date(when)}.")
    return " ".join(lines) if lines else None


def _recorded_care_phrase(events: List[dict]) -> Optional[str]:
    """Closing records in the categories without a line of their own: a count per category, with the
    skipped or refused ones said. A partial is progress, not a record of its own; a voided record is not counted."""
    voided = {(e.get("payload_snapshot") or {}).get("voided_completion_id")
              for e in events if e.get("event_type") == "task.voided"} - {None}
    counts: Dict[str, list] = {}
    for e in events:
        label = RECORDED_CARE_LABELS.get(e.get("category"))
        if not label or e.get("event_type") not in ("task.completed", "task.skipped"):
            continue
        if (e.get("payload_snapshot") or {}).get("completion_id") in voided:
            continue
        tally = counts.setdefault(label, [0, 0])
        tally[0] += 1
        tally[1] += e["event_type"] == "task.skipped"
    if not counts:
        return None
    parts = [f"{label} ({counts[label][0]}, {counts[label][1]} skipped or refused)" if counts[label][1]
             else f"{label} ({counts[label][0]})" for label in RECORDED_CARE_LABELS.values() if label in counts]
    return "Also recorded today: " + ", ".join(parts) + "."


def compose_horse_section(horse: dict, events_24h: List[dict],
                          events_7d_meds: List[dict],
                          upcoming_7d: List[dict],
                          events_7d_all: Optional[List[dict]] = None,
                          recorded_24h: Optional[List[dict]] = None) -> Optional[dict]:
    """Returns {horse_name, lines: [string], muted: bool} or None if nothing meaningful.

    If `events_7d_all` is provided, an optional calm 7-day pulse line may
    be appended via wellness_pulse.compose_pulse — strictly observational,
    only when confidence is high enough.
    """
    horse_name = horse.get("name") or "Your horse"
    lines: List[str] = []

    # Recent care (last 24h)
    for getter in (_vet_phrase, _farrier_phrase, _rehab_phrase):
        line = getter(events_24h, horse_name)
        if line:
            lines.append(line)

    # Medications: roll up the last 24h
    med_line = _medication_phrase(events_24h, horse_name, window_label="today")
    if med_line:
        lines.append(med_line)

    # Weekly medication adherence as a soft signal (only if it's a positive)
    if not med_line:
        weekly = _medication_phrase(events_7d_meds, horse_name, window_label="this week")
        if weekly and "completed all" in weekly:
            lines.append(weekly)

    # Upcoming (soft anticipatory phrasing)
    up = _upcoming_phrase(upcoming_7d, horse_name)
    if up:
        lines.append(up)

    if not lines:
        return None

    # The rest of the day's recorded care, counted. It joins a section; it does not make one.
    recorded = _recorded_care_phrase(events_24h if recorded_24h is None else recorded_24h)
    if recorded:
        lines.append(recorded)

    # Optional wellness-pulse line (observational, restrained — only added
    # when there's something meaningful to say AND the section already has
    # at least one care line to anchor it).
    if events_7d_all is not None:
        try:
            from wellness_pulse import compose_pulse
            pulse = compose_pulse(horse_name, events_7d_all)
            if pulse:
                lines.append(pulse)
        except Exception:
            logger.exception("wellness pulse composition failed for horse=%s", horse.get("id"))

    return {"horse_id": horse.get("id"), "horse_name": horse_name, "lines": lines}


# ---------------------------------------------------------------------------
# Composition with DB context
# ---------------------------------------------------------------------------

async def _owner_updates_for(db, owner_user_id: str, now: datetime) -> List[dict]:
    """FF-29-R009 part (b), COMMS_FEATURES=owner_update_email: the published
    care updates this reader takes by daily email, from where their last daily
    digest's window ended (at most DIGEST_LOOKBACK_DAYS back) or the last 24
    hours. Read at send time, so a choice made before the digest goes out
    decides. Only daily rows count: the weekly recap carries no owner updates."""
    from core import owner_update_email as oue
    if not oue.enabled():
        return []
    floor = now - timedelta(days=oue.DIGEST_LOOKBACK_DAYS)
    last = await db.notification_digest_log.find_one(
        {"owner_user_id": owner_user_id, "for_date": {"$exists": True}, "kind": {"$ne": "weekly"}},
        {"_id": 0, "sent_at": 1, "window_until": 1}, sort=[("sent_at", -1)])
    since = now - timedelta(hours=24)
    anchor = (last or {}).get("window_until") or (last or {}).get("sent_at")
    if anchor:
        since = min(max(_parse(anchor), floor), now)
    prefs = await db.notification_preferences.find_one({"user_id": owner_user_id}, {"_id": 0}) or {}
    return await oue.digest_updates(db, owner_user_id, prefs, _iso(since), _iso(now))


async def build_digest_for_owner(db, owner_user_id: str,
                                  now: Optional[datetime] = None, updates_only: bool = False) -> Optional[dict]:
    """Build the full digest payload. Returns None if owner has no horses or
    no meaningful updates worth sending. ``updates_only``: owner updates and
    no care sections (an owner by barn membership whose role is not owner).
    """
    now = now or _now()
    since_24h = now - timedelta(hours=24)
    since_7d = now - timedelta(days=7)
    until_7d = now + timedelta(days=7)

    # 1. Find horses owned by this user, co-owners included (founder C91)
    from core.leasee_grants import owner_clause  # call time: harnesses stub core modules
    horses = [] if updates_only else await db.horses.find(
        owner_clause(owner_user_id), {"_id": 0, "id": 1, "name": 1, "barn_id": 1},
    ).to_list(50)
    if not horses:
        # A lessee owns no horse here but may read published updates.
        owner_updates = await _owner_updates_for(db, owner_user_id, now)
        if not owner_updates:
            return None
        return {"owner_user_id": owner_user_id, "generated_at": _iso(now), "for_date": now.date().isoformat(),
                "sections": [], "horse_count": 0, "owner_updates": owner_updates, "updates_count": len(owner_updates)}
    horse_ids = [h["id"] for h in horses]
    owner_barn = horses[0].get("barn_id", "primary")

    # 2. Events in last 24h for those horses (curated categories only)
    events_24h_cursor = db.task_events.find(
        {
            "barn_id": owner_barn,
            "subject_horse_ids": {"$in": horse_ids},
            "category": {"$in": list(OWNER_DIGEST_CATEGORIES)},
            "event_type": {"$in": ["task.completed", "task.skipped"]},
            "occurred_at": {"$gte": _iso(since_24h)},
        },
        {"_id": 0},
    ).sort("occurred_at", -1)
    events_24h = await events_24h_cursor.to_list(500)
    # A task's own title is free text naming horses or people: kept only when this owner may read every horse on it
    # (core/task_event_scope; lead, 15 Nov 2026). The lines then fall back to their category words.
    from core import task_event_scope
    events_24h = await task_event_scope.strip_unreadable(db, owner_user_id, owner_barn, events_24h,
                                                         horse_field="subject_horse_ids", own=horse_ids)

    # 2b. The rest of the day's recorded care, counted in its own read so it never crowds out the lines above;
    # voids too, so a withdrawn record is not counted. Small projection: no titles or notes are read.
    recorded_24h = await db.task_events.find(
        {
            "barn_id": owner_barn,
            "subject_horse_ids": {"$in": horse_ids},
            "category": {"$in": sorted(RECORDED_CARE_LABELS)},
            "event_type": {"$in": ["task.completed", "task.skipped", "task.voided"]},
            "occurred_at": {"$gte": _iso(since_24h)},
        },
        {"_id": 0, "category": 1, "event_type": 1, "subject_horse_ids": 1,
         "payload_snapshot.completion_id": 1, "payload_snapshot.voided_completion_id": 1},
    ).to_list(5000)

    # 3. Medication events over the last 7d for the "completed all this week" line
    events_7d_meds = await db.task_events.find(
        {
            "barn_id": owner_barn,
            "subject_horse_ids": {"$in": horse_ids},
            "category": "medication",
            "event_type": {"$in": ["task.completed", "task.skipped"]},
            "occurred_at": {"$gte": _iso(since_7d)},
        },
        {"_id": 0},
    ).to_list(2000)
    events_7d_meds = await task_event_scope.strip_unreadable(db, owner_user_id, owner_barn, events_7d_meds,
                                                             horse_field="subject_horse_ids", own=horse_ids)

    # 3b. Broader 7d window across all curated categories — feeds the
    # optional wellness-pulse observation. Kept lightweight: projection
    # is just event_type + category + subject_horse_ids.
    events_7d_all = await db.task_events.find(
        {
            "barn_id": owner_barn,
            "subject_horse_ids": {"$in": horse_ids},
            "category": {"$in": list(OWNER_DIGEST_CATEGORIES) + ["turnout_out", "turnout_in"]},
            "event_type": {"$in": ["task.completed", "task.skipped"]},
            "occurred_at": {"$gte": _iso(since_7d)},
        },
        {"_id": 0, "category": 1, "event_type": 1, "subject_horse_ids": 1},
    ).to_list(5000)

    # 4. Upcoming curated tasks in the next 7 days
    upcoming = await db.tasks.find(
        {
            "barn_id": owner_barn,
            "linked_horse_ids": {"$in": horse_ids},
            "category": {"$in": ["vet", "farrier"]},
            "status": {"$nin": ["completed", "skipped", "cancelled"]},
            "scheduled_at": {"$gte": _iso(now), "$lte": _iso(until_7d)},
        },
        {"_id": 0},
    ).sort("scheduled_at", 1).to_list(200)
    upcoming = await task_event_scope.strip_unreadable(db, owner_user_id, owner_barn, upcoming,
                                                       horse_field="linked_horse_ids", own=horse_ids)

    # 5. Compose per-horse sections
    sections = []
    for h in horses:
        e24 = [e for e in events_24h if h["id"] in (e.get("subject_horse_ids") or [])]
        e7 = [e for e in events_7d_meds if h["id"] in (e.get("subject_horse_ids") or [])]
        e7_all = [e for e in events_7d_all if h["id"] in (e.get("subject_horse_ids") or [])]
        up = [t for t in upcoming if h["id"] in (t.get("linked_horse_ids") or [])]
        rec = [e for e in recorded_24h if h["id"] in (e.get("subject_horse_ids") or [])]
        sec = compose_horse_section(h, e24, e7, up, events_7d_all=e7_all, recorded_24h=rec)
        if sec:
            sections.append(sec)

    owner_updates = await _owner_updates_for(db, owner_user_id, now)
    if not sections and not owner_updates:
        return None  # caller should skip sending an empty digest

    payload = {
        "owner_user_id": owner_user_id,
        "generated_at": _iso(now),
        "for_date": now.date().isoformat(),
        "sections": sections,
        "horse_count": len(horses),
        "updates_count": sum(len(s["lines"]) for s in sections) + len(owner_updates),
    }
    if owner_updates:
        payload["owner_updates"] = owner_updates
    return payload


def _owner_update_line(item: dict) -> str:
    from core.owner_update_email import update_title
    when = _fmt_short(_parse(item.get("published_at"))) if item.get("published_at") else ""
    return update_title(item.get("horse_name"), bool(item.get("corrected"))) + (f" · {when}" if when else "")


# ---------------------------------------------------------------------------
# Render — minimal, calm HTML & text
# ---------------------------------------------------------------------------

DIGEST_CSS = """
  body { background:#f7f3ee; margin:0; padding:0; font-family:'Georgia',ui-serif,serif; color:#2a2730; }
  .wrap { max-width:560px; margin:0 auto; padding:36px 28px; }
  .eyebrow { font-family:ui-sans-serif,system-ui,sans-serif; letter-spacing:.22em; text-transform:uppercase; font-size:10.5px; color:#857d6f; }
  h1 { font-size:28px; line-height:1.15; margin:6px 0 18px; color:#2a2730; font-weight:400; }
  .horse { padding:18px 0; border-top:1px solid #eae3d4; }
  .horse-name { font-family:ui-sans-serif,system-ui,sans-serif; font-size:11px; letter-spacing:.18em; text-transform:uppercase; color:#857d6f; margin-bottom:6px; }
  p { margin:6px 0; font-size:15.5px; line-height:1.55; color:#2a2730; }
  .footer { margin-top:32px; padding-top:18px; border-top:1px solid #eae3d4; font-size:11.5px; color:#857d6f; font-family:ui-sans-serif,system-ui,sans-serif; }
  a.prefs { color:#857d6f; text-decoration:underline; }
  /* ---- Phase 8D brand presence (additive; warm calm bg preserved) ---- */
  .brandhead { margin-bottom:14px; }
  .brand-mark { display:block; width:48px; height:48px; border:0; margin-bottom:10px; }
  .brand { font-family:'Cormorant Garamond','Georgia',serif; font-size:25px; line-height:1; letter-spacing:.005em; }
  .brand .eq { color:#232734; }
  .brand .sync { color:#6E5A99; }
  .tagline { font-family:ui-sans-serif,system-ui,sans-serif; letter-spacing:.18em; text-transform:uppercase; font-size:9px; color:#667085; margin-top:7px; }
  .signoff { font-family:'Cormorant Garamond','Georgia',serif; font-size:16px; color:#232734; margin-bottom:5px; }
  .signoff .sync { color:#6E5A99; }
"""


def _brand_header_html(app_base_url: str, section_label: str) -> str:
    """Email-safe brand lockup: hosted horse mark when PUBLIC_APP_URL is set,
    always followed by the CSS wordmark + tagline (renders even if images are blocked)."""
    base = (app_base_url or "").rstrip("/")
    mark = (
        f'<img class="brand-mark" src="{base}/icon-192.png" width="48" height="48" alt="EquineSync" />'
        if base else ""
    )
    return (
        f'<div class="brandhead">{mark}'
        f'<div class="brand"><span class="eq">Equine</span><span class="sync">Sync</span></div>'
        f'<div class="tagline">Every Horse. Every Task. In Sync.</div></div>'
        f'<div class="eyebrow">{section_label}</div>'
    )


def render_digest_html(payload: dict, app_base_url: str = "") -> str:
    parts = ['<!DOCTYPE html><html><head><meta charset="utf-8"><style>',
             DIGEST_CSS, '</style></head><body><div class="wrap">']
    parts.append(_brand_header_html(app_base_url, "Daily Care"))
    parts.append('<h1>Today at the barn</h1>')
    for sec in payload["sections"]:
        parts.append('<div class="horse">')
        parts.append(f'<div class="horse-name">{sec["horse_name"]}</div>')
        for line in sec["lines"]:
            parts.append(f'<p>{line}</p>')
        parts.append('</div>')
    if payload.get("owner_updates"):
        # FF-29-R009: titles only, as in the one-by-one email; the text is read in the app.
        # One email reaches an owner of any role and their guardian, so the link opens every role's own landing page.
        updates_url = (app_base_url.rstrip("/") + "/dashboard") if app_base_url else "/dashboard"
        parts.append('<div class="horse"><div class="horse-name">Owner updates</div>')
        for item in payload["owner_updates"]:
            parts.append(f'<p>{_html.escape(_owner_update_line(item))}</p>')
        parts.append(f'<p><a class="prefs" href="{updates_url}">Open EquineSync</a></p></div>')
    settings_url = (app_base_url.rstrip("/") + "/settings") if app_base_url else "/settings"
    parts.append(
        f'<div class="footer">'
        f'<div class="signoff">Equine<span class="sync">Sync</span></div>'
        f'You receive this digest because your horse is in care at the barn. '
        f'<a class="prefs" href="{settings_url}">Manage preferences</a>.'
        f'</div></div></body></html>'
    )
    return "".join(parts)


def render_digest_text(payload: dict) -> str:
    out = ["EquineSync", "Every Horse. Every Task. In Sync.", "",
           "Today at the barn", "=" * 32, ""]
    for sec in payload["sections"]:
        out.append(sec["horse_name"].upper())
        for line in sec["lines"]:
            out.append(f"  {line}")
        out.append("")
    if payload.get("owner_updates"):
        out.append("OWNER UPDATES")
        for item in payload["owner_updates"]:
            out.append(f"  {_owner_update_line(item)}")
        out.append("  Open EquineSync.")
        out.append("")
    out.append("Manage preferences in Settings → Notifications.")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

async def _resolve_owner_email(db, owner_user_id: str, kind: str, *, recurring: bool = False) -> dict:
    """FD-2026-09-20-03: the digest is conversational content about the
    owner's horses, so it goes through the delivery chokepoint. A 13 to 17
    owner receives it with their guardians copied; an under-13 or
    unknown-age owner's guardians receive it in their place; a held owner
    gets nothing on this channel and the reason is returned. Each person's
    Email and digest switches govern mail to them (lead, 4 Nov 2026), so an
    owner's pause leaves their guardian's copy alone. "Send me" is the owner's
    own request, so it isn't a ``recurring`` send and only their switches step
    aside."""
    from core.minor_communication import resolve_delivery_recipients
    return await resolve_delivery_recipients(
        db, channel="email", recipient_user_ids=[owner_user_id],
        source={"kind": kind, "id": owner_user_id}, template=None,
        off_switches=("email_enabled", "digest_enabled"), requested_by=None if recurring else owner_user_id)


async def _send_to_all(mailer, deliveries, *, subject: str, html: str, text: str):
    """Send to every resolved delivery. mailer.send is a coroutine function;
    the digest called it without awaiting until 20 Sep 2026, so no digest
    had ever left (Directive 19 finding)."""
    last = None
    for d in deliveries:
        last = mailer["send"](to=d["address"], subject=subject, html=html, text=text)
        if inspect.isawaitable(last):
            last = await last
    return last


async def send_digest_to_owner(db, mailer, owner_user_id: str,
                                now: Optional[datetime] = None,
                                dry_run: bool = False, updates_only: bool = False, recurring: bool = False) -> dict:
    # Passed only when set, so the plain call is unchanged for everything else.
    payload = await build_digest_for_owner(db, owner_user_id, now=now, **({"updates_only": True} if updates_only else {}))
    if not payload:
        return {"sent": False, "reason": "no_updates"}
    owner = await db.users.find_one({"id": owner_user_id}, {"_id": 0, "email": 1, "full_name": 1})
    if not owner:
        return {"sent": False, "reason": "owner_not_found"}
    html = render_digest_html(payload, app_base_url=os.environ.get("PUBLIC_APP_URL", ""))
    text = render_digest_text(payload)
    if dry_run:
        return {"sent": False, "reason": "dry_run", "preview": {"html": html, "text": text, "payload": payload}}
    if not payload["sections"]:
        subject = "EquineSync · New updates about your horses"
    else:
        subject = f"EquineSync · Today's update on {'your horses' if payload['horse_count'] > 1 else payload['sections'][0]['horse_name']}"
    resolution = await _resolve_owner_email(db, owner_user_id, "owner_digest", recurring=recurring)
    if not resolution["deliveries"]:
        return {"sent": False, "reason": (resolution["held"] or [{"reason": "held_no_address"}])[0]["reason"],
                "delivery_recipient_policy": resolution["policy"]}
    try:
        send_res = await _send_to_all(mailer, resolution["deliveries"], subject=subject, html=html, text=text)
        # One row per owner and day (the unique index): a second send the same day
        # (send-me after the daily pass) updates it rather than failing after the
        # email went, and moves the window on so the next digest does not repeat it.
        # Where the window ended: the next digest starts there, so an update
        # published while this one was sending is not skipped.
        await db.notification_digest_log.update_one(
            {"owner_user_id": owner_user_id, "for_date": payload["for_date"]},
            {"$set": {"sent_at": _iso(_now()), "updates_count": payload["updates_count"], "result": send_res},
             "$max": {"window_until": payload.get("generated_at") or ""},
             "$setOnInsert": {"id": __import__("uuid").uuid4().hex}},
            upsert=True)
        return {"sent": True, "updates_count": payload["updates_count"], "result": send_res}
    except Exception:
        logger.exception("digest send failed for owner=%s", owner_user_id)
        return {"sent": False, "reason": "send_error"}


async def already_sent_today(db, owner_user_id: str, for_date: str) -> bool:
    rec = await db.notification_digest_log.find_one(
        {"owner_user_id": owner_user_id, "for_date": for_date},
        {"_id": 0, "id": 1},
    )
    return bool(rec)


async def _record_owners(db, known: Set[str]) -> List[dict]:
    """Adults a horse's record names as owner whose account holds another role (founder, 4 Nov 2026: they get the full
    digest and recap). Selected by the person, not the horse: a known minor is never added, nor anyone the minor rules
    list, which includes a rider's login with no age. A working student with no age is held too (lead, 4 Nov: they are
    often minors, and this is email). Another account with no age counts as an adult's, as it does everywhere (founder
    C26). A failure here leaves the rest out and costs nobody else their digest."""
    from core.barn_members import PERSON_PROJECTION, person_is_current
    from core.horse_documents import owner_user_ids
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, known_minor
    from core.minor_communication import resolve_minor_recipients
    fields = {field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}
    adults = []
    try:
        horses = await db.horses.find({}, {"_id": 0, "barn_id": 1, **fields}).to_list(None)
        barns = {uid: h.get("barn_id") or "" for h in horses for uid in owner_user_ids(h)}
        wanted = sorted(set(barns) - known)
        columns = {**PERSON_PROJECTION, "minor_status": 1, "birthdate": 1}
        people = await db.users.find({"id": {"$in": wanted}}, columns).to_list(len(wanted)) if wanted else []
        for person in people:
            uid, barn = person["id"], barns[person["id"]]
            no_age = not (person.get("minor_status") or person.get("birthdate"))
            if person_is_current(person) and not (no_age and person.get("role") == "working_student") \
                    and not await known_minor(db, uid, barn) \
                    and not await resolve_minor_recipients(db, barn_id=barn, user_ids=[uid]):
                adults.append(person)
    except Exception:  # noqa: BLE001 - fails closed: whoever isn't confirmed adult stays out
        logger.exception("digest: owners on a horse record could not all be read; %d kept", len(adults))
    return adults


async def run_daily_digest_pass(db, mailer) -> dict:
    """Run a pass: send to any owner who hasn't received today's digest yet,
    and to whoever is copied, each by their own switches. Idempotent — safe to call multiple times.
    """
    today_str = _now().date().isoformat()
    # FF-04-R009: a recurring send goes only to current principals.
    owners = [o for o in await db.users.find({"role": "horse_owner"}, PRINCIPAL_STATUS_PROJECTION).to_list(500)
              if principal_is_current(o)]
    owners += await _record_owners(db, {o["id"] for o in owners})
    # FF-29-R009 (COMMS_FEATURES=owner_update_email): an owner by barn membership
    # whose account role is something else reads owner updates too; they get
    # the owner-updates part of the digest only.
    updates_only = set()
    from core import owner_update_email as oue
    if oue.enabled():
        known = {o["id"] for o in owners}
        rows = await db.account_memberships.find(
            {"membership_status": "active", "account_type": "facility", "role": "horse_owner",
             "source": {"$ne": "users_mirror"}}, {"_id": 0, "user_id": 1}).to_list(2000)
        readers = {r["user_id"] for r in rows if r.get("user_id")}
        if oue.TRAINING_UPDATES_AVAILABLE:
            # Training updates reach current owners whatever their account role
            # (a minor whose login came from a student profile is a rider).
            recent = _iso(_now() - timedelta(days=oue.DIGEST_LOOKBACK_DAYS))
            readers |= {u for u in await db[oue.TRAINING_UPDATES].distinct(
                "audience_user_ids", {"delivery.notice": oue.TRAINING_NOTICE, "superseded_by": None,
                                      "published_at": {"$gt": recent}}) if u}
        from core import owner_update_readers
        if owner_update_readers.in_effect():
            # C47 row 13: a guardian is told of a ward's owner update hidden from the ward. Any active link: the
            # digest (owner_update_email) checks the link's scope and standing in full for each update.
            readers |= {g for g in await db.guardian_links.distinct("guardian_user_id", {"status": "active"}) if g}
        extra = sorted(readers - known)
        if extra:
            more = [u for u in await db.users.find({"id": {"$in": extra}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(extra))
                    if principal_is_current(u)]
            owners += more
            updates_only = {u["id"] for u in more}
    sent = 0
    skipped = 0
    for o in owners:
        if await already_sent_today(db, o["id"], today_str):
            skipped += 1
            continue
        res = await send_digest_to_owner(db, mailer, o["id"], updates_only=o["id"] in updates_only, recurring=True)
        if res.get("sent"):
            sent += 1
        else:
            skipped += 1
    return {"sent": sent, "skipped": skipped, "for_date": today_str}


async def ensure_digest_indexes(db):
    await db.notification_digest_log.create_index([("owner_user_id", 1), ("for_date", 1)], unique=True)
    await db.notification_digest_log.create_index(
        [("owner_user_id", 1), ("for_week", 1)],
        unique=True,
        partialFilterExpression={"for_week": {"$exists": True}},
    )
    # FF-29-R009 part (b2): the digest reads a reader's training updates by audience and time.
    await db.training_owner_updates.create_index([("audience_user_ids", 1), ("published_at", 1)])


# ---------------------------------------------------------------------------
# Weekly recap — lightweight, calm Sunday-evening summary
# ---------------------------------------------------------------------------

def _iso_week_key(dt: datetime) -> str:
    """Return ISO 8601 year-week (e.g. '2026-W08') used as idempotency key."""
    iso = dt.isocalendar()
    return f"{iso.year:04d}-W{iso.week:02d}"


def _weekly_compose_section(horse: dict, events_7d: List[dict],
                              upcoming_7d: List[dict]) -> Optional[dict]:
    """Compose a calm per-horse weekly section. Limits itself to ≤ 3 lines
    so the email stays scannable and reassuring.
    """
    horse_name = horse.get("name") or "Your horse"
    lines: List[str] = []

    # Medications — only surface positive adherence or notable refusal once.
    med_completed = [e for e in events_7d
                     if e.get("category") == "medication" and e["event_type"] == "task.completed"]
    med_skipped = [e for e in events_7d
                   if e.get("category") == "medication" and e["event_type"] == "task.skipped"]
    if med_completed and not med_skipped and all(_given_in_full(e) for e in med_completed):
        lines.append(f"{horse_name} completed all scheduled medications this week.")
    elif med_skipped:
        # Only what the events record (FF-29-R005/R008); see _skipped_doses_phrase.
        lines.append(_skipped_doses_phrase(med_skipped, horse_name, "this week"))

    # Farrier — single positive line if any completed visit
    farrier = [e for e in events_7d
               if e.get("category") == "farrier" and e["event_type"] == "task.completed"]
    if farrier:
        snap = farrier[0].get("payload_snapshot") or {}
        if snap.get("farrier_name"):
            lines.append(f"{horse_name} had a successful farrier visit with {snap['farrier_name']}.")
        else:
            lines.append(f"{horse_name} had a successful farrier follow-up.")

    # Vet — single line if any completed visit
    vet = [e for e in events_7d
           if e.get("category") == "vet" and e["event_type"] == "task.completed"]
    if vet:
        snap = vet[0].get("payload_snapshot") or {}
        title = (snap.get("title") or "vet visit").lower()
        lines.append(f"{horse_name} had a {title} this week.")

    # Rehab — single positive line
    rehab = [e for e in events_7d
             if e.get("category") == "rehab" and e["event_type"] == "task.completed"]
    if rehab:
        lines.append(f"{horse_name} completed {len(rehab)} rehab session{'s' if len(rehab) != 1 else ''}.")

    if not lines:
        return None

    # Cap at 3 lines per horse to preserve calm signal-to-noise.
    lines = lines[:3]
    return {"horse_id": horse.get("id"), "horse_name": horse_name, "lines": lines}


async def build_weekly_recap_for_owner(db, owner_user_id: str,
                                         now: Optional[datetime] = None) -> Optional[dict]:
    """Compose a calm weekly recap. Returns None if there's nothing meaningful."""
    now = now or _now()
    since_7d = now - timedelta(days=7)
    until_7d = now + timedelta(days=7)

    from core.leasee_grants import owner_clause  # every owner field, co-owners included (founder C91)
    horses = await db.horses.find(
        owner_clause(owner_user_id), {"_id": 0, "id": 1, "name": 1, "barn_id": 1},
    ).to_list(50)
    if not horses:
        return None
    horse_ids = [h["id"] for h in horses]
    owner_barn = horses[0].get("barn_id", "primary")

    events_7d = await db.task_events.find(
        {
            "barn_id": owner_barn,
            "subject_horse_ids": {"$in": horse_ids},
            "category": {"$in": list(OWNER_DIGEST_CATEGORIES)},
            "event_type": {"$in": ["task.completed", "task.skipped"]},
            "occurred_at": {"$gte": _iso(since_7d)},
        },
        {"_id": 0},
    ).sort("occurred_at", -1).to_list(2000)
    from core import task_event_scope   # as in the daily digest: a title only for a reader of every horse on it
    events_7d = await task_event_scope.strip_unreadable(db, owner_user_id, owner_barn, events_7d,
                                                        horse_field="subject_horse_ids", own=horse_ids)

    upcoming = await db.tasks.find(
        {
            "barn_id": owner_barn,
            "linked_horse_ids": {"$in": horse_ids},
            "category": {"$in": ["vet", "farrier", "rehab"]},
            "status": {"$nin": ["completed", "skipped", "cancelled"]},
            "scheduled_at": {"$gte": _iso(now), "$lte": _iso(until_7d)},
        },
        {"_id": 0},
    ).sort("scheduled_at", 1).to_list(200)
    upcoming = await task_event_scope.strip_unreadable(db, owner_user_id, owner_barn, upcoming,
                                                       horse_field="linked_horse_ids", own=horse_ids)

    sections: List[dict] = []
    for h in horses:
        e7 = [e for e in events_7d if h["id"] in (e.get("subject_horse_ids") or [])]
        up = [t for t in upcoming if h["id"] in (t.get("linked_horse_ids") or [])]
        sec = _weekly_compose_section(h, e7, up)
        if sec:
            sections.append(sec)

    upcoming_total = len(upcoming)

    # Only send if at least one section OR there's meaningful upcoming activity.
    if not sections and upcoming_total == 0:
        return None

    return {
        "owner_user_id": owner_user_id,
        "kind": "weekly",
        "generated_at": _iso(now),
        "for_week": _iso_week_key(now),
        "sections": sections,
        "horse_count": len(horses),
        "upcoming_count": upcoming_total,
        "updates_count": sum(len(s["lines"]) for s in sections) + (1 if upcoming_total else 0),
    }


def render_weekly_recap_html(payload: dict, app_base_url: str = "") -> str:
    """Render the weekly recap with the same calm visual language as the daily digest."""
    parts = ['<!DOCTYPE html><html><head><meta charset="utf-8"><style>',
             DIGEST_CSS, '</style></head><body><div class="wrap">']
    parts.append(_brand_header_html(app_base_url, "Weekly Recap"))
    parts.append('<h1>This week at the barn</h1>')
    for sec in payload["sections"]:
        parts.append('<div class="horse">')
        parts.append(f'<div class="horse-name">{sec["horse_name"]}</div>')
        for line in sec["lines"]:
            parts.append(f'<p>{line}</p>')
        parts.append('</div>')
    if payload.get("upcoming_count"):
        n = payload["upcoming_count"]
        parts.append('<div class="horse">')
        parts.append('<div class="horse-name">Looking ahead</div>')
        parts.append(
            f'<p>{n} upcoming care appointment{"s" if n != 1 else ""} '
            f'scheduled in the next 7 days.</p>'
        )
        parts.append('</div>')
    settings_url = (app_base_url.rstrip("/") + "/settings") if app_base_url else "/settings"
    parts.append(
        f'<div class="footer">'
        f'<div class="signoff">Equine<span class="sync">Sync</span></div>'
        f'A short Sunday update from the barn. '
        f'<a class="prefs" href="{settings_url}">Manage preferences</a>.'
        f'</div></div></body></html>'
    )
    return "".join(parts)


def render_weekly_recap_text(payload: dict) -> str:
    out = ["EquineSync", "Every Horse. Every Task. In Sync.", "",
           "This week at the barn", "=" * 36, ""]
    for sec in payload["sections"]:
        out.append(sec["horse_name"].upper())
        for line in sec["lines"]:
            out.append(f"  {line}")
        out.append("")
    if payload.get("upcoming_count"):
        n = payload["upcoming_count"]
        out.append("LOOKING AHEAD")
        out.append(f"  {n} upcoming care appointment{'s' if n != 1 else ''} scheduled in the next 7 days.")
        out.append("")
    out.append("Manage preferences in Settings → Notifications.")
    return "\n".join(out)


async def already_sent_this_week(db, owner_user_id: str, for_week: str) -> bool:
    rec = await db.notification_digest_log.find_one(
        {"owner_user_id": owner_user_id, "for_week": for_week},
        {"_id": 0, "id": 1},
    )
    return bool(rec)


async def send_weekly_recap_to_owner(db, mailer, owner_user_id: str,
                                       now: Optional[datetime] = None,
                                       dry_run: bool = False, recurring: bool = False) -> dict:
    payload = await build_weekly_recap_for_owner(db, owner_user_id, now=now)
    if not payload:
        return {"sent": False, "reason": "no_updates"}
    owner = await db.users.find_one({"id": owner_user_id}, {"_id": 0, "email": 1, "full_name": 1})
    if not owner:
        return {"sent": False, "reason": "owner_not_found"}
    html = render_weekly_recap_html(payload, app_base_url=os.environ.get("PUBLIC_APP_URL", ""))
    text = render_weekly_recap_text(payload)
    if dry_run:
        return {"sent": False, "reason": "dry_run",
                "preview": {"html": html, "text": text, "payload": payload}}
    subject = "EquineSync · This week at the barn"
    resolution = await _resolve_owner_email(db, owner_user_id, "owner_weekly_recap", recurring=recurring)
    if not resolution["deliveries"]:
        return {"sent": False, "reason": (resolution["held"] or [{"reason": "held_no_address"}])[0]["reason"],
                "delivery_recipient_policy": resolution["policy"]}
    try:
        send_res = await _send_to_all(mailer, resolution["deliveries"], subject=subject, html=html, text=text)
        # The daily index is unique on (owner, for_date) and not partial: a weekly
        # row without for_date counted as null, so every week after an owner's
        # first failed to record after the email went. Its own for_date key keeps
        # weekly rows apart from the daily ones; one row per owner and week.
        await db.notification_digest_log.update_one(
            {"owner_user_id": owner_user_id, "for_week": payload["for_week"], "kind": "weekly"},
            {"$set": {"sent_at": _iso(_now()), "updates_count": payload["updates_count"], "result": send_res,
                      "for_date": f"week:{payload['for_week']}"},
             "$setOnInsert": {"id": __import__("uuid").uuid4().hex}},
            upsert=True)
        return {"sent": True, "updates_count": payload["updates_count"], "result": send_res}
    except Exception:
        logger.exception("weekly recap send failed for owner=%s", owner_user_id)
        return {"sent": False, "reason": "send_error"}


async def run_weekly_recap_pass(db, mailer, now: Optional[datetime] = None) -> dict:
    """Run a weekly recap pass. Idempotent on (owner, ISO-week). Respects
    digest_enabled toggle (shared with daily digest — one preference governs both).
    """
    now = now or _now()
    week_key = _iso_week_key(now)
    # FF-04-R009: a recurring send goes only to current principals.
    owners = [o for o in await db.users.find({"role": "horse_owner"}, PRINCIPAL_STATUS_PROJECTION).to_list(500)
              if principal_is_current(o)]
    owners += await _record_owners(db, {o["id"] for o in owners})
    sent = 0
    skipped = 0
    for o in owners:
        if await already_sent_this_week(db, o["id"], week_key):
            skipped += 1
            continue
        res = await send_weekly_recap_to_owner(db, mailer, o["id"], now=now, recurring=True)
        if res.get("sent"):
            sent += 1
        else:
            skipped += 1
    return {"sent": sent, "skipped": skipped, "for_week": week_key, "kind": "weekly"}
