"""Analytics metric contracts (FF-37-R012 / FF-37-R013).

A metric is served only by id from ``REGISTRY``, and a contract registers only
when it names everything the governed expectation requires: the owning
producer and versioned source facts, unit and grain, the permitted cohort, the
exact aggregation and dedupe key, the date basis, how missing data is
reported, privacy/retention, and the result series it returns. System and
executive metrics (R013) also name their denominator and release evidence.

Enforced rules, not conventions:

- Missing telemetry is never zero: an empty scope reports ``value: None``
  with ``missing: "no_telemetry"``.
- Each declared series carries exactly one fact kind, and every served result
  is checked against the declaration (``conform``): a cell labelled with
  another kind, or an empty cell that does not say why, is refused. Keeping a
  self-reported mark apart from a confirmed outcome (or a delivery from a
  read, a request from a booking, an AI suggestion from a confirmed action)
  is the compute function's duty; ``conform`` checks its labels.
- Wellness metrics are observational records, never diagnosis, and must name
  the comparison key that keeps comparisons within compatible cohorts.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple
from core.retained_archive import not_archived

# FF-37-R012: horse and operational domains.
HORSE_OPERATIONAL_DOMAINS = frozenset({
    "horse", "care", "training", "wellness", "competition", "owner_guardian",
    "trainer", "staff", "facility", "business", "provider",
})
# FF-37-R013: system and executive domains.
SYSTEM_EXECUTIVE_DOMAINS = frozenset({
    "financial", "marketplace", "communications", "scheduling", "documents",
    "adoption", "support", "reliability", "security", "ai", "executive",
})
DOMAINS = HORSE_OPERATIONAL_DOMAINS | SYSTEM_EXECUTIVE_DOMAINS

FACT_KINDS = frozenset({
    "recorded", "self_reported", "confirmed", "requested", "booked",
    "delivered", "read", "ai_suggested",
})
AGGREGATIONS = frozenset({"count_distinct", "sum", "ratio", "latest"})
MISSINGNESS = frozenset({"no_telemetry_is_null"})
NO_TELEMETRY = "no_telemetry"


class ContractError(ValueError):
    """A metric contract, or a result served under it, breaks the governed rules."""


@dataclass(frozen=True)
class SourceFact:
    producer: str        # module that owns the writes, e.g. "routes/onboarding.py"
    collection: str
    field: str
    version: str         # bumps when the producer changes the fact's meaning
    fact_kind: str


@dataclass(frozen=True)
class MetricContract:
    id: str
    version: int
    domain: str
    owner_group: str
    title: str
    sources: Tuple[SourceFact, ...]
    series: Tuple[Tuple[str, str], ...]   # (result key, fact kind)
    unit: str
    grain: str
    cohort: str          # the permission that may read it, and its scope
    aggregation: str
    dedupe_key: Tuple[str, ...]
    date_basis: str
    missingness: str
    retention: str
    contains_personal_data: bool
    numerator: Optional[str] = None
    denominator: Optional[str] = None
    release_evidence: Tuple[str, ...] = ()
    comparison_key: Tuple[str, ...] = ()
    observational_only: bool = False


def validate(contract: MetricContract) -> MetricContract:
    required = ("id", "domain", "owner_group", "title", "unit", "grain", "cohort",
                "aggregation", "date_basis", "missingness", "retention")
    missing = [name for name in required if not str(getattr(contract, name) or "").strip()]
    if missing:
        raise ContractError(f"{contract.id or '?'}: missing {', '.join(missing)}")
    if not isinstance(contract.version, int) or contract.version < 1:
        raise ContractError(f"{contract.id}: version must be a positive integer")
    if contract.domain not in DOMAINS:
        raise ContractError(f"{contract.id}: unknown domain {contract.domain!r}")
    if not contract.sources:
        raise ContractError(f"{contract.id}: no source facts")
    for source in contract.sources:
        if not all(str(getattr(source, k) or "").strip() for k in ("producer", "collection", "field", "version")):
            raise ContractError(f"{contract.id}: incomplete source {source!r}")
        if source.fact_kind not in FACT_KINDS:
            raise ContractError(f"{contract.id}: unknown fact kind {source.fact_kind!r}")
    if not contract.series:
        raise ContractError(f"{contract.id}: no result series")
    names = [name for name, _ in contract.series]
    if len(set(names)) != len(names):
        raise ContractError(f"{contract.id}: a series name is declared twice")
    declared_kinds = {s.fact_kind for s in contract.sources}
    for name, kind in contract.series:
        if kind not in declared_kinds:
            raise ContractError(f"{contract.id}: series {name!r} has no {kind!r} source")
    if contract.aggregation not in AGGREGATIONS:
        raise ContractError(f"{contract.id}: unknown aggregation {contract.aggregation!r}")
    if contract.aggregation == "count_distinct" and not contract.dedupe_key:
        raise ContractError(f"{contract.id}: count_distinct needs a dedupe key")
    if contract.aggregation == "ratio" and not (contract.numerator and contract.denominator):
        raise ContractError(f"{contract.id}: a ratio names its numerator and denominator")
    if contract.domain in SYSTEM_EXECUTIVE_DOMAINS and not (contract.denominator and contract.release_evidence):
        raise ContractError(f"{contract.id}: system and executive metrics name a denominator and release evidence")
    if contract.missingness not in MISSINGNESS:
        raise ContractError(f"{contract.id}: missing data must be reported as no telemetry, never zero")
    if contract.domain == "wellness" and not (contract.observational_only and contract.comparison_key):
        raise ContractError(f"{contract.id}: wellness metrics are observational and name a comparison key")
    return contract


def conform(contract: MetricContract, result: Dict[str, Any]) -> Dict[str, Any]:
    """Refuse a computed result that mixes fact kinds or invents zeros."""
    if result.get("metric") != contract.id or result.get("version") != contract.version:
        raise ContractError(f"{contract.id}: result names another metric or version")
    for name, kind in contract.series:
        cells = result.get(name)
        if not isinstance(cells, dict):
            raise ContractError(f"{contract.id}: result lacks series {name!r}")
        for cell in (cells.values() if "value" not in cells else [cells]):
            if cell.get("value") is None:
                if cell.get("missing") != NO_TELEMETRY:
                    raise ContractError(f"{contract.id}: {name!r} is empty without saying why")
            elif cell.get("fact_kind") != kind:
                raise ContractError(f"{contract.id}: {name!r} carries {cell.get('fact_kind')!r}, declared {kind!r}")
    return result


REGISTRY: Dict[str, MetricContract] = {}
COMPUTE: Dict[str, Callable[..., Awaitable[Dict[str, Any]]]] = {}
# A metric may be dormant behind a switch: it is neither listed nor served
# until its ``enabled`` check passes.
ENABLED: Dict[str, Callable[[], bool]] = {}


def register(contract: MetricContract, compute: Callable[..., Awaitable[Dict[str, Any]]],
             enabled: Optional[Callable[[], bool]] = None) -> MetricContract:
    validate(contract)
    if contract.id in REGISTRY:
        raise ContractError(f"{contract.id}: already registered")
    REGISTRY[contract.id] = contract
    COMPUTE[contract.id] = compute
    if enabled is not None:
        ENABLED[contract.id] = enabled
    return contract


def available(metric_id: str) -> bool:
    return metric_id in REGISTRY and ENABLED.get(metric_id, lambda: True)()


def listed() -> list:
    return [c for c in REGISTRY.values() if available(c.id)]


async def serve(metric_id: str, db, user) -> Optional[Dict[str, Any]]:
    """Compute a registered metric for the caller's scope, or None if unknown."""
    contract = REGISTRY.get(metric_id)
    if contract is None or not available(metric_id):
        return None
    return conform(contract, await COMPUTE[metric_id](db, user))


def describe(contract: MetricContract) -> Dict[str, Any]:
    return {
        "id": contract.id, "version": contract.version, "domain": contract.domain,
        "owner_group": contract.owner_group, "title": contract.title,
        "sources": [vars(s) for s in contract.sources],
        "series": [{"name": n, "fact_kind": k} for n, k in contract.series],
        "unit": contract.unit, "grain": contract.grain, "cohort": contract.cohort,
        "aggregation": contract.aggregation, "dedupe_key": list(contract.dedupe_key),
        "date_basis": contract.date_basis, "missingness": contract.missingness,
        "retention": contract.retention, "contains_personal_data": contract.contains_personal_data,
        "numerator": contract.numerator, "denominator": contract.denominator,
        "release_evidence": list(contract.release_evidence),
        "comparison_key": list(contract.comparison_key),
        "observational_only": contract.observational_only,
    }


def _keyed(cells: Dict[str, Any]) -> list:
    """The ids a series is keyed by. An empty scope is one cell, not a map."""
    return [] if "value" in cells else sorted(cells)


async def _names(db, collection: str, field: str, ids: list, scope: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Names for the screen, beside the series and never in them. An id with no row is left out, so the reader is told
    it can't be named rather than shown an id."""
    if not ids:
        return {}
    rows = await db[collection].find(not_archived({"id": {"$in": ids}, **(scope or {})}),
                                     {"_id": 0, "id": 1, field: 1}).to_list(len(ids))
    return {row["id"]: row.get(field) or "" for row in rows}


async def _trainer_names(db, barn_id: str, ids: list) -> Dict[str, str]:
    """Only people at this barn, at home or by a membership placed here. Someone who has moved on keeps their hours, not
    a name read from wherever they are now."""
    from core.barn_members import first_rows  # call time: harnesses stub other core modules
    from core.tenancy import resolve_barn_id
    if not ids:
        return {}
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "barn_id": 1, "full_name": 1}).to_list(len(ids))
    here = await first_rows(db, barn_id, ids)
    return {row["id"]: row.get("full_name") or "" for row in rows if row["id"] in here or resolve_barn_id(row) == barn_id}


# ---------------------------------------------------------------- metrics

STEP_STATUSES = ("complete", "in_progress", "skipped", "pending")


async def barn_setup_progress(db, barn_id: str, step_ids, *, as_of: Optional[datetime] = None) -> Dict[str, Any]:
    """Self-reported step marks and confirmed completions of a barn's setup team.

    The cohort is the barn's current, active setup-role members. The producer
    keeps one progress record per user, not per barn, so a member with any
    membership in another barn (current or ended) cannot be attributed to this
    barn and is counted as unattributable instead. A single-barn member without a record is counted
    as having none, never as pending.
    """
    from core.account_memberships import MEMBERSHIP_COLLECTION, principal_is_current
    from core.permissions import SETUP_ROLES

    as_of = as_of or datetime.now(timezone.utc)
    rows = await db[MEMBERSHIP_COLLECTION].find(
        {"barn_id": barn_id, "membership_status": "active", "role": {"$in": sorted(SETUP_ROLES)}},
        {"_id": 0, "user_id": 1},
    ).to_list(None)
    member_ids = sorted({r["user_id"] for r in rows if r.get("user_id")})
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": member_ids}}, {"_id": 0, "password_hash": 0}).to_list(None)}
    current = [uid for uid in member_ids if principal_is_current(users.get(uid))]
    # Any membership elsewhere, ended or not: progress recorded while working
    # in that barn would otherwise be credited here.
    other_barns = await db[MEMBERSHIP_COLLECTION].find(
        {"user_id": {"$in": current}, "barn_id": {"$nin": [barn_id, None]}},
        {"_id": 0, "user_id": 1},
    ).to_list(None)
    multi = {r["user_id"] for r in other_barns}
    attributable = [uid for uid in current if uid not in multi]
    records = {}
    for row in await db.onboarding_progress.find(
            {"user_id": {"$in": attributable}, "barn_id": barn_id},
            {"_id": 0, "user_id": 1, "steps": 1, "completed": 1, "completed_at": 1}).to_list(None):
        records.setdefault(row["user_id"], row)
    accounts = len(records)
    result = {
        "metric": SETUP_PROGRESS.id, "version": SETUP_PROGRESS.version, "barn_id": barn_id,
        "as_of": as_of.isoformat(), "setup_members": len(current), "unattributable_multi_barn": len(multi & set(current)),
        "without_progress_record": len(attributable) - accounts, "accounts_with_progress": accounts,
    }
    if not accounts:
        empty = {"value": None, "missing": NO_TELEMETRY}
        return {**result, "confirmed_completion": dict(empty),
                "self_reported_steps": {step: dict(empty) for step in step_ids}}
    steps = {}
    for step in step_ids:
        counts = {status: 0 for status in STEP_STATUSES}
        counts["other"] = 0
        for row in records.values():
            status = (row.get("steps") or {}).get(step, "pending")
            counts[status if status in counts else "other"] += 1
        steps[step] = {"value": counts, "of": accounts, "fact_kind": "self_reported"}
    # Only /onboarding/complete stamps completed_at. Accepting an invite sets completed for anyone joining, who confirmed nothing.
    confirmed = sum(1 for row in records.values() if row.get("completed") is True and row.get("completed_at"))
    return {**result, "self_reported_steps": steps,
            "confirmed_completion": {"value": confirmed, "of": accounts, "fact_kind": "confirmed"}}


def _report_metrics_on() -> bool:
    from core import comms_features
    return comms_features.enabled(comms_features.REPORT_METRICS)


async def _serve_barn_setup_progress(db, user):
    from core.tenancy import resolve_barn_id
    from routes.onboarding import ONBOARDING_STEPS
    result = await barn_setup_progress(db, resolve_barn_id(user), [s["id"] for s in ONBOARDING_STEPS])
    return {**result, "step_labels": {s["id"]: s["label"] for s in ONBOARDING_STEPS}}


SETUP_PROGRESS = register(MetricContract(
    id="adoption.barn_setup_progress",
    version=2,   # 2: confirmed needs completed_at, so the same records can read lower
    domain="adoption",
    owner_group="Communications",
    title="Barn setup progress",
    sources=(
        SourceFact("core/account_memberships.py", "account_memberships", "barn_id, role, membership_status",
                   "membership-mirror-v1", "recorded"),
        SourceFact("routes/onboarding.py", "onboarding_progress", "steps.<step_id>",
                   "onboarding-steps-v1", "self_reported"),
        SourceFact("routes/onboarding.py", "onboarding_progress", "completed, completed_at",
                   "onboarding-complete-readiness-v2", "confirmed"),
    ),
    series=(("self_reported_steps", "self_reported"), ("confirmed_completion", "confirmed")),
    unit="setup-role members of this barn with a progress record",
    grain="barn x onboarding step, as of the request time",
    cohort="barn:manage, own active barn only",
    aggregation="count_distinct",
    dedupe_key=("user_id",),
    date_basis="current state of each member's progress record at as_of",
    missingness="no_telemetry_is_null",
    retention="derived on request from live records; nothing is stored",
    contains_personal_data=False,
    denominator="current single-barn setup-role members of this barn with a progress record in this barn",
    release_evidence=("backend/tests/test_metric_contracts.py",),
), _serve_barn_setup_progress, enabled=_report_metrics_on)


# ------------------------------------------------- FF-37-R005 trainer coaching time

COACHING_WINDOW_DAYS = 30
COACHING_MAX_ROWS = 5000


def _instructor(row: Dict[str, Any]) -> Optional[str]:
    """Who taught (lessons and training sessions alike, as routes/operations.py
    writes them): the accepted substitute, else the scheduled trainer."""
    if row.get("substitution_state") == "substituted" and row.get("substitute_trainer_id"):
        return str(row["substitute_trainer_id"])
    who = row.get("trainer_id") or row.get("trainer_user_id")
    return str(who) if who else None


def _union_minutes(intervals) -> int:
    """Minutes covered by the intervals, overlapping time counted once."""
    total, end_so_far, start_so_far = 0, None, None
    for start, end in sorted(intervals):
        if end_so_far is None or start > end_so_far:
            if end_so_far is not None:
                total += int((end_so_far - start_so_far).total_seconds() // 60)
            start_so_far, end_so_far = start, end
        elif end > end_so_far:
            end_so_far = end
    if end_so_far is not None:
        total += int((end_so_far - start_so_far).total_seconds() // 60)
    return total


def _parse_instant(value, zone) -> Optional[datetime]:
    """A lesson start: a time without a zone is the barn's wall clock, as
    routes/operations.py reads it."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)


def _parse_day(value):
    from datetime import date
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


async def trainer_coaching_time(db, barn_id: str, *, as_of: Optional[datetime] = None) -> Dict[str, Any]:
    """Three series kept apart, per trainer, over the window: booked lesson
    minutes of completed lessons (overlaps counted once), sessions whose hours
    cannot be measured, and explicit actual minutes, which no producer records
    yet and so always read no_telemetry. Booked time is never actual time.

    The window is the last 30 days of the barn's own clock: lessons starting
    in [as_of - 30 days, as_of), training sessions dated after the barn-local
    day 30 days ago and up to today. A record whose start, length or date
    cannot be read is counted in skipped_records and the result says it is
    not complete."""
    from datetime import timedelta
    from core.barn_clock import barn_zone
    zone = await barn_zone(db, barn_id)
    as_of = as_of or datetime.now(timezone.utc)
    since = as_of - timedelta(days=COACHING_WINDOW_DAYS)
    first_day, last_day = since.astimezone(zone).date(), as_of.astimezone(zone).date()
    # A cheap superset; the exact window is applied below. It compares ISO
    # strings, as every current writer stores them (routes/operations.py
    # _lesson_start validates new lessons); a pre-validation row holding a
    # BSON datetime or a non-ISO date string is not read at all.
    floor = (first_day - timedelta(days=1)).isoformat()
    lessons = await db.lessons.find({"barn_id": barn_id, "completed": True, "start_time": {"$gte": floor}},
                                    {"_id": 0}).sort("start_time", -1).to_list(COACHING_MAX_ROWS + 1)
    sessions = await db.training.find({"barn_id": barn_id, "date": {"$gte": floor}},
                                      {"_id": 0}).sort("date", -1).to_list(COACHING_MAX_ROWS + 1)
    capped = len(lessons) > COACHING_MAX_ROWS or len(sessions) > COACHING_MAX_ROWS
    booked: Dict[str, list] = {}
    unknown: Dict[str, int] = {}
    unattributed = skipped = 0
    for lesson in lessons[:COACHING_MAX_ROWS]:
        if lesson.get("cancelled") or lesson.get("status") == "cancelled":
            continue
        start = _parse_instant(lesson.get("start_time"), zone)
        if start is not None and not (since <= start < as_of):
            continue   # outside the window: neither counted nor judged
        minutes = lesson.get("duration_min")
        if start is None or isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0:
            skipped += 1
            continue
        who = _instructor(lesson)
        if not who:
            unattributed += 1
            continue
        booked.setdefault(who, []).append((start, start + timedelta(minutes=minutes)))
        unknown[who] = unknown.get(who, 0) + 1   # booked, but how long it really ran is not recorded
    for session in sessions[:COACHING_MAX_ROWS]:
        if session.get("cancelled") or session.get("status") == "cancelled":
            continue
        day = _parse_day(session.get("date"))
        if day is None:
            skipped += 1
            continue
        if not (first_day < day <= last_day):
            continue
        who = _instructor(session)
        if not who:
            unattributed += 1
            continue
        unknown[who] = unknown.get(who, 0) + 1   # a date, no hours
    trainers = sorted(set(booked) | set(unknown))
    empty = {"value": None, "missing": NO_TELEMETRY}
    result = {
        "metric": COACHING_TIME.id, "version": COACHING_TIME.version, "barn_id": barn_id,
        "as_of": as_of.isoformat(), "since": since.isoformat(), "timezone": str(zone.key),
        "complete": not capped and not skipped, "capped": capped, "skipped_records": skipped,
        "unattributed_sessions": unattributed,
    }
    if not trainers:
        return {**result, "booked_lesson_minutes": dict(empty), "sessions_with_unknown_hours": dict(empty),
                "explicit_actual_minutes": dict(empty)}
    return {
        **result,
        "booked_lesson_minutes": {t: ({"value": _union_minutes(booked[t]), "fact_kind": "booked"} if t in booked else dict(empty))
                                  for t in trainers},
        "sessions_with_unknown_hours": {t: {"value": unknown.get(t, 0), "fact_kind": "recorded"} for t in trainers},
        "explicit_actual_minutes": {t: dict(empty) for t in trainers},
    }


async def _serve_trainer_coaching_time(db, user):
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    result = await trainer_coaching_time(db, barn_id)
    return {**result, "names": await _trainer_names(db, barn_id, _keyed(result["booked_lesson_minutes"]))}


COACHING_TIME = register(MetricContract(
    id="trainer.coaching_time",
    version=1,
    domain="trainer",
    owner_group="Communications",
    title="Trainer coaching time: booked, unmeasured and actual kept apart",
    sources=(
        SourceFact("routes/operations.py", "lessons", "start_time, duration_min, completed, trainer_id, substitute_trainer_id",
                   "lesson-schedule-v1", "booked"),
        SourceFact("routes/operations.py", "training", "date, trainer_id", "training-session-day-v1", "recorded"),
        SourceFact("routes/operations.py", "lessons", "actual start and end (not recorded by any producer yet)",
                   "none-v0", "recorded"),
        SourceFact("routes/auth.py", "users", "full_name, barn_id", "trainer-name-v1", "recorded"),
        SourceFact("core/account_memberships.py", "account_memberships", "barn_id, account_id, role_status, membership_status",
                   "membership-placement-v1", "recorded"),
    ),
    series=(("booked_lesson_minutes", "booked"), ("sessions_with_unknown_hours", "recorded"),
            ("explicit_actual_minutes", "recorded")),
    unit="minutes (booked, actual) and sessions (unknown hours)",
    grain="trainer, over the 30 days up to the request on the barn's clock (lesson start; training session date)",
    cohort="setup roles (barn management), own active barn only",
    aggregation="sum",
    dedupe_key=("lessons.id", "training.id"),
    date_basis="lesson start_time and training session date, within the window",
    missingness="no_telemetry_is_null",
    retention="derived on request from live records; nothing is stored",
    contains_personal_data=True,
), _serve_trainer_coaching_time, enabled=_report_metrics_on)


# ------------------------------------------------ FF-37-R007 turnout intervals

TURNOUT_WINDOW_DAYS = 30
TURNOUT_MAX_ROWS = 5000
_ACTIVE, _COMPLETE = "active", "complete"


def _turnout_ids(value) -> Optional[list]:
    """The horses a move names, deduplicated; None when they are unknown (an
    older entry without ids, or a name that matched no horse or several)."""
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        return None
    return sorted(set(value))


def _turnout_stretches(record: Dict[str, Any]) -> list:
    """A pasture block's recorded moves as turned-out stretches.

    A stretch opens on the move into "active" (horses went out) and closes on
    the next move into "complete" (horses came in). Each stretch is one of:
    ``closed`` (both moves recorded and readable, horses known at both: an
    actual interval), ``ongoing`` (still active now), or ``unknown`` (no
    recorded outbound, a weather hold or replanning in between, the block
    ended without a bring-in, the horses changed while out, a move time that
    cannot be read). ``open`` marks an unknown stretch still unresolved now.
    A stretch whose horses are not known at all has ``horse_ids`` None.
    Planned start and end times are never read."""
    history = [m for m in record.get("move_history") or [] if isinstance(m, dict)]
    out: list = []

    def emit(kind, start, end, ids, open_=False, unplaced=False, seen=None):
        out.append({"kind": kind, "start": start, "end": end, "horse_ids": ids, "open": open_, "block": record.get("id"),
                    "unplaced": unplaced or open_, "seen": seen})   # seen: the last time this stretch recorded them

    def emit_unknown(start, end, *id_sets, open_=False, unplaced=False, seen=None):
        known = [ids for ids in id_sets if ids is not None]
        horses = sorted(set().union(*known)) if known else []
        if horses:
            emit("unknown", start, end, horses, open_, unplaced, seen)
        if len(known) < len(id_sets):
            emit("unknown", start, end, None, open_, unplaced, seen)   # some of the horses are not known

    def left_out(every, brought_in):
        """Horses that went out and aren't in the bring-in: nothing records them coming back."""
        if brought_in is None or any(ids is None for ids in every):
            return []
        return sorted(set().union(*every) - set(brought_in))

    opened = None   # {"start", "latest", "ids", "later_ids", "broken", "seen"}
    if history and history[0].get("from") in (_ACTIVE, "weather_hold"):
        # The oldest moves were trimmed (the history keeps the last 200): the
        # horses may have been out since an unknown time.
        opened = {"start": None, "latest": None, "ids": _turnout_ids(history[0].get("horse_ids")), "later_ids": [],
                  "broken": True, "seen": None}
    for move in history:
        at, to = _parse_instant(move.get("at"), timezone.utc), move.get("to")
        ids = _turnout_ids(move.get("horse_ids"))
        if to == _ACTIVE:
            if opened is None:
                opened = {"start": at, "latest": at, "ids": ids, "later_ids": [], "broken": at is None, "seen": at}
            else:
                # Back out after a hold: still one stretch, its interval unknown.
                opened["latest"] = at
                opened["later_ids"].append(ids)
                opened["seen"] = at   # unreadable means the last word can't be dated, not that an older one stands
        elif to == _COMPLETE:
            if opened is None:
                emit_unknown(None, at, ids)   # brought in, with no recorded turnout before it
                continue
            start = opened["start"]
            every = (opened["ids"], *opened["later_ids"])
            gone = left_out(every, ids)
            if gone:
                emit("unknown", start, at, gone, unplaced=True, seen=opened["seen"])
            if opened["broken"] or at is None or opened["ids"] is None or ids is None or at < start:
                rest = [None if group is None else sorted(set(group) - set(gone)) for group in every]
                if any(group is None or group for group in (*rest, ids)):
                    emit_unknown(start, at, *rest, ids)
            else:
                both = sorted(set(opened["ids"]) & set(ids))
                if both:
                    emit("closed", start, at, both)
                joined = sorted(set(ids) - set(opened["ids"]))
                if joined:
                    emit("unknown", start, at, joined)
            opened = None
        elif opened is not None:
            opened["broken"] = True   # a weather hold or replanning: whether they came in is not recorded
            opened["seen"] = at
            if ids is not None:
                opened["later_ids"].append(ids)   # a hold can name a horse that joined while out
    if opened is not None:
        current = record.get("data") or {}
        every = (opened["ids"], *opened["later_ids"])

        def with_block(groups):
            """The block's own list can name horses its moves don't, and a gap in the moves stays on record."""
            on_block = _turnout_ids(record.get("horse_ids"))
            return groups if on_block is None else (*groups, on_block)
        if record.get("archived_at"):
            # Archiving writes no move: the block ended with nothing saying they came in.
            ended = _parse_instant(record.get("archived_at"), timezone.utc)
            emit_unknown(opened["start"] or opened["latest"], ended, *with_block(every), unplaced=True, seen=ended or opened["seen"])
        elif current.get("status") != _ACTIVE or opened["latest"] is None:
            emit_unknown(opened["start"] or opened["latest"], None, *with_block(every), open_=True, seen=opened["seen"])
        else:
            out_ids = None if any(ids is None for ids in every) else sorted(set().union(*every))
            now_ids = _turnout_ids(record.get("horse_ids"))
            if out_ids is None or now_ids is None:
                # A running block names its horses as of now, and adding one writes no move: no older record settles that.
                if now_ids:
                    emit("unknown", opened["latest"], None, now_ids, True)
                others = [None if ids is None else sorted(set(ids) - set(now_ids or [])) for ids in every]
                emit_unknown(opened["latest"], None, *others, *([] if now_ids is not None else [None]), open_=True, seen=opened["seen"])
            else:
                both = sorted(set(out_ids) & set(now_ids))
                if both:
                    emit("ongoing", opened["latest"], None, both)
                joined = sorted(set(now_ids) - set(out_ids))
                if joined:
                    emit("unknown", opened["latest"], None, joined, True)   # named as of now, as above
                gone = sorted(set(out_ids) - set(now_ids))
                if gone:
                    emit("unknown", opened["latest"], None, gone, True, seen=opened["seen"])
    return out


async def turnout_intervals(db, barn_id: str, *, as_of: Optional[datetime] = None) -> Dict[str, Any]:
    """Per horse, over the last 30 days: minutes of actual turnout intervals
    (a recorded outbound and inbound, clipped to the window), turnouts still
    under way, intervals that conflict (the same horse recorded out in two
    blocks at once within the window: neither is counted as turnout), and
    intervals whose outbound, inbound or horses are not recorded. Missing
    data reads no_telemetry; a horse with no recorded interval has no
    minutes, never zero. Stretches with unknown horses, or with no readable
    time at all, are counted on their own and mark the result incomplete.

    Source: Facilities' pasture-block move history (routes/backlog.py,
    turnout_plans), whose moves carry the horses' ids at that moment."""
    from datetime import timedelta
    as_of = as_of or datetime.now(timezone.utc)
    since = as_of - timedelta(days=TURNOUT_WINDOW_DAYS)
    floor = (since - timedelta(days=1)).date().isoformat()
    records = await db.pasture_schedules.find(
        {"barn_id": barn_id, "$or": [{"move_history.at": {"$gte": floor}}, {"data.status": _ACTIVE},
                                     {"archived_at": {"$gte": floor}},
                                     # held or replanned after going out, however long ago: unresolved now
                                     # (an archived block has a dated end, so only live ones)
                                     {"data.status": {"$in": ["weather_hold", "planned"]}, "move_history.to": _ACTIVE,
                                      "archived_at": {"$exists": False}}]},
        {"_id": 0, "id": 1, "data.status": 1, "horse_ids": 1, "archived_at": 1, "move_history": 1},
    ).sort("id", 1).to_list(TURNOUT_MAX_ROWS + 1)
    capped = len(records) > TURNOUT_MAX_ROWS
    stretches: list = []
    for record in records[:TURNOUT_MAX_ROWS]:
        stretches += _turnout_stretches(record)

    undated = 0

    def in_window(s):
        nonlocal undated
        if s["kind"] == "ongoing" or s["open"]:
            return s["start"] is None or s["start"] < as_of   # unresolved now
        if s["kind"] == "closed":
            return s["end"] > since and s["start"] < as_of
        known = [t for t in (s["start"], s["end"]) if t is not None]
        if not known or (s["end"] is None and s["start"] < since):
            undated += 1   # no readable end, or none at all: cannot be placed in or out of the window
            return False
        return max(known) >= since and min(known) < as_of

    stretches = [s for s in stretches if in_window(s)]
    unidentified = sum(1 for s in stretches if s["horse_ids"] is None)
    stretches = [s for s in stretches if s["horse_ids"] is not None]
    # The same horse recorded out in two blocks at overlapping times within
    # the window: the records disagree, so neither interval is counted as turnout.
    spans: Dict[str, list] = {}
    for i, s in enumerate(stretches):
        if s["kind"] in ("closed", "ongoing"):
            span = (max(s["start"], since), min(s["end"] or as_of, as_of))
            for hid in s["horse_ids"]:
                spans.setdefault(hid, []).append((*span, s["block"], i))
    conflicting: Dict[str, set] = {}
    for hid, rows in spans.items():
        rows.sort()
        for a in range(len(rows)):
            for b in range(a + 1, len(rows)):
                if rows[b][0] >= rows[a][1]:
                    break
                if rows[a][2] != rows[b][2]:
                    conflicting.setdefault(hid, set()).update({rows[a][3], rows[b][3]})
    minutes: Dict[str, int] = {}
    ongoing: Dict[str, int] = {}
    conflicts: Dict[str, int] = {}
    unknown: Dict[str, int] = {}
    unsettled: Dict[str, list] = {}
    horses: set = set()
    for i, s in enumerate(stretches):
        for hid in s["horse_ids"]:
            horses.add(hid)
            if i in conflicting.get(hid, ()):
                conflicts[hid] = conflicts.get(hid, 0) + 1
                if s["end"] is None:
                    unsettled.setdefault(hid, []).append(s["start"])   # out with no end: its start is its last word
            elif s["kind"] == "closed":
                start, end = max(s["start"], since), min(s["end"], as_of)
                minutes[hid] = minutes.get(hid, 0) + int((end - start).total_seconds() // 60)
            elif s["kind"] == "ongoing":
                ongoing[hid] = ongoing.get(hid, 0) + 1
            else:
                unknown[hid] = unknown.get(hid, 0) + 1
                if s["unplaced"]:
                    unsettled.setdefault(hid, []).append(s["seen"])
    # A clean record settles it only if it starts after the last time the unknown stretch recorded the horse.
    latest_clean: Dict[str, datetime] = {}
    for i, s in enumerate(stretches):
        if s["kind"] in ("closed", "ongoing"):
            for hid in s["horse_ids"]:
                if i not in conflicting.get(hid, ()) and (hid not in latest_clean or s["start"] > latest_clean[hid]):
                    latest_clean[hid] = s["start"]
    unresolved = {hid: n for hid, last_seen in unsettled.items()
                  if (n := sum(1 for seen in last_seen if seen is None or hid not in latest_clean or latest_clean[hid] <= seen))}
    empty = {"value": None, "missing": NO_TELEMETRY}
    result = {
        "metric": TURNOUT_INTERVALS.id, "version": TURNOUT_INTERVALS.version, "barn_id": barn_id,
        "as_of": as_of.isoformat(), "since": since.isoformat(),
        "complete": not capped and not unidentified and not undated, "capped": capped,
        "unidentified_intervals": unidentified, "undated_intervals": undated,
        "unresolved_now": unresolved,   # horses the records can't place: a count of zero out is not "in"
    }
    series = ("turnout_minutes", "ongoing_turnouts", "conflicting_intervals", "unknown_intervals")
    if not horses:
        return {**result, **{name: dict(empty) for name in series}}
    ordered = sorted(horses)

    def count(values):
        return {h: {"value": values.get(h, 0), "fact_kind": "recorded"} for h in ordered}
    return {
        **result,
        "turnout_minutes": {h: ({"value": minutes[h], "fact_kind": "recorded"} if h in minutes else dict(empty)) for h in ordered},
        "ongoing_turnouts": count(ongoing), "conflicting_intervals": count(conflicts), "unknown_intervals": count(unknown),
    }


async def _serve_turnout_intervals(db, user):
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    result = await turnout_intervals(db, barn_id)
    return {**result, "names": await _names(db, "horses", "name", _keyed(result["turnout_minutes"]), {"barn_id": barn_id})}


def _turnout_metric_on() -> bool:
    # The move history is written only while turnout_plans is on; with it off,
    # moves go unrecorded and the metric would read as fewer turnouts.
    from core import facility_features
    return _report_metrics_on() and facility_features.enabled("turnout_plans")


TURNOUT_INTERVALS = register(MetricContract(
    id="facility.turnout_intervals",
    version=1,
    domain="facility",
    owner_group="Communications",
    title="Turnout intervals: actual, ongoing, conflicting and unknown kept apart",
    sources=(
        SourceFact("routes/backlog.py", "pasture_schedules", "move_history[].from, to, at, horse_ids",
                   "turnout-move-history-v1", "recorded"),
        SourceFact("routes/backlog.py", "pasture_schedules", "horse_ids, data.status, archived_at",
                   "turnout-current-block-v1", "recorded"),
        SourceFact("routes/horses.py", "horses", "name, barn_id", "horse-name-at-barn-v1", "recorded"),
    ),
    series=(("turnout_minutes", "recorded"), ("ongoing_turnouts", "recorded"),
            ("conflicting_intervals", "recorded"), ("unknown_intervals", "recorded")),
    unit="minutes (turnout) and intervals (ongoing, conflicting, unknown)",
    grain="horse, over the 30 days up to the request (recorded move times, UTC)",
    cohort="setup roles (barn management), own active barn only",
    aggregation="sum",
    dedupe_key=("pasture_schedules.id", "horse_id", "outbound move"),
    date_basis="recorded outbound and inbound move times; planned start and end are never read",
    missingness="no_telemetry_is_null",
    retention="derived on request from live records; nothing is stored",
    contains_personal_data=False,
), _serve_turnout_intervals, enabled=_turnout_metric_on)


# ------------------------------------------------- FF-37-R003 barn and pasture capacity

CAPACITY_MAX_PLACES = 5000
_RESTRICTED = ("restricted", "quarantined")


async def capacity_snapshot(db, barn_id: str, *, as_of: Optional[datetime] = None) -> Dict[str, Any]:
    """Per place kind, now: usable capacity, horses occupying and held, and restricted capacity kept apart.

    Residence only: turnout lives in facility.turnout_intervals and pasture_schedules is never read. A place is
    usable when it is live and active; restricted and quarantined places are counted on their own, unavailable
    and retired places not at all. Occupancy uses the stall map's own rules (core/facility_locations.py): an
    assignment is live until it is ended (archived_at), it occupies when its status is occupied or hold (absent
    reads occupied), and it is on a place by location id or by name. One horse is one horse as the stall map's
    admission check reads it (core/facility_admission.py, after #1887): the id stamped on the row, else the one in
    its data, read as the current horse through merges (a stay left on a merged profile is the horse it was merged
    into), or for a row with no id the one current horse with its name or barn nickname (location_ids.Index.stored).
    Where that names no current horse (an archived horse, or a name two current horses share), or the index can't be
    read (a current or merged horse record without an id; said as horse_index_unreadable, and the answer is then
    incomplete), the row's own key is used, as before: the id in its data, else, under
    FACILITY_FEATURES=location_ids, the id stamped on the row, else its name (fl._horse_key of fl._compared). Both
    halves give keys of one form ("id:..." or "name:..."), so one horse read either way is one horse; a stay with no
    horse is a horse of its own ("row:#n", by its position) (reviews 8 to 11).

    Unknown denominators: usable capacity is given only when every usable place of the kind has a capacity, and
    the rate only then. The rate counts the occupied and hold assignments on each place, as the stall map's row
    check (fl.check_assignment) counts them before it refuses a new one, each place up to its capacity and never
    more, over usable capacity. Approved dated placements are plans and are not counted, though since #1887 the
    admission check also counts those overlapping from now on toward a place being full (review 8; whether they
    count as taken is the lead's decision). What is beyond a place's capacity is said apart (over_capacity), so an
    over-full place never cancels out a free one; it counts, per place, the same horses as Horses in and Held, so a
    horse's assignments on one place count once, and it is summed place by place: a horse with live stays on two
    over-full places (rows the stall map's own checks would now refuse) counts on each, so it can exceed Horses in
    for such rows (reviews 11 to 13). For stays, #1887's location edit counts the same for a horse the index names,
    but each row it can't name once: for older rows the index can't tie to a current horse (a shared name; an id of a
    horse archived, merged into an archived horse, or gone; a name no current horse goes by, with no record or only an
    archived or merged horse's), the edit can count more than this does. It also counts approved placements, which
    this doesn't (above). Where the index can't be read the edit doesn't count at all (it raises). Horses in and held
    are kept
    apart within each kind: a horse that is in a place of a kind counts as in there, not also as held there.
    in_restricted_places counts each horse in or held on a restricted or quarantined place once per kind. A usable
    place with no capacity is counted (places_without_capacity), never read as zero. A stay on an unavailable place
    is said once, as that. Only the request time is answered: a stay's hold or occupied status is edited in place,
    so a past date cannot be told apart."""
    from core import facility_locations as fl
    as_of = as_of or datetime.now(timezone.utc)
    places = await db[fl.COLLECTION].find(
        {"barn_id": barn_id, "live": True},
        {"_id": 0, "id": 1, "kind": 1, "capacity": 1, "status": 1, "name_key": 1},
    ).sort("id", 1).to_list(CAPACITY_MAX_PLACES + 1)
    if len(places) > CAPACITY_MAX_PLACES:
        from fastapi import HTTPException
        raise HTTPException(409, "The places exceed the checked bound; review them before reading capacity.")
    rows = await fl._live_assignments(db, barn_id)   # refuses above its bound rather than reading part
    from core import location_ids
    try:
        horses = await location_ids.index(db, barn_id, unbounded=True)   # admission's identities, merges followed
    except KeyError:   # a horse record without an id: each row's own key, rather than no answer (review 9)
        horses = None
    by_id = {p["id"]: p for p in places}
    by_name = {p.get("name_key"): p for p in places if p.get("name_key")}
    kinds = sorted({str(p.get("kind") or "area") for p in places})
    usable: Dict[str, list] = {k: [] for k in kinds}
    restricted: Dict[str, list] = {k: [] for k in kinds}
    unavailable = 0
    for place in places:
        kind = str(place.get("kind") or "area")
        if place.get("status") == "active":
            usable[kind].append(place.get("capacity"))
        elif place.get("status") in _RESTRICTED:
            restricted[kind].append(place.get("capacity"))
        else:
            unavailable += 1
    # Review 1: the stall map's row check (core/facility_locations.check_assignment) counts every occupying stay on
    # a place against its capacity; the rate counts the same way, one place at a time. Beyond capacity, the horses
    # the card shows are counted, place by place (review 11).
    stays_on: Dict[str, int] = {}
    occupants_on: Dict[str, set] = {}
    occupied: Dict[str, set] = {k: set() for k in kinds}
    held: Dict[str, set] = {k: set() for k in kinds}
    in_restricted: Dict[str, set] = {k: set() for k in kinds}
    unplaced = unidentified = on_unavailable = counted = 0
    for index, row in enumerate(rows):
        if not fl._occupying(row):
            continue
        data = row.get("data") or {}
        location_id = data.get("location_id")   # the stall map compares it (fl._on_location): a list or dict is no id
        place = (by_id.get(location_id) if isinstance(location_id, str) else None) or by_name.get(
            fl.name_key(data.get("stall_id")))
        if place is None:
            unplaced += 1   # no live place by that id or name: the dictionary does not hold it
            continue
        kind, status = str(place.get("kind") or "area"), place.get("status")
        if status != "active" and status not in _RESTRICTED:
            on_unavailable += 1   # left out, and said once: not also counted as a stay with no horse
            continue
        current = horses.stored(row.get("horse_id") or data.get("horse_id"), data.get("horse_name")) if horses else None
        counted += 1
        horse = "id:" + str(current) if current else fl._horse_key(fl._compared(row))   # one key form either way
        if horse is None:
            # The row check counts this stay, so it takes a place here too: one each, as it can't be matched.
            unidentified += 1
            horse = "row:#" + str(index)   # each row its own, an id-less one included
        if status == "active":
            stays_on[place["id"]] = stays_on.get(place["id"], 0) + 1
            occupants_on.setdefault(place["id"], set()).add(horse)   # the horses the card shows, per place
            hold = str(data.get("status") or "occupied").lower() == "hold"
            (held if hold else occupied)[kind].add(horse)
        else:
            in_restricted[kind].add(horse)
    try:
        from core.barn_clock import barn_zone
        zone = str(await barn_zone(db, barn_id))
    except Exception:   # the label is context, never a reason to withhold the counts
        zone = None
    empty = {"value": None, "missing": NO_TELEMETRY}
    result = {
        "metric": CAPACITY_SNAPSHOT.id, "version": CAPACITY_SNAPSHOT.version, "barn_id": barn_id,
        "as_of": as_of.isoformat(), "time_zone": zone,
        "complete": not unplaced and not unidentified and (horses is not None or not counted),
        "horse_index_unreadable": horses is None,
        "unplaced_assignments": unplaced, "unidentified_assignments": unidentified,
        "assignments_on_unavailable_places": on_unavailable, "unavailable_places": unavailable,
    }
    series = ("usable_capacity", "places_without_capacity", "occupied", "held", "occupancy_rate",
              "restricted_capacity", "in_restricted_places", "over_capacity")
    if not places:
        return {**result, **{name: dict(empty) for name in series}}

    def cell(value):
        return {"value": value, "fact_kind": "recorded"} if value is not None else dict(empty)

    def whole(capacities):
        # A sum only over places that all have a capacity; one unknown place makes the total unknown.
        return sum(capacities) if capacities and all(c for c in capacities) else (0 if not capacities else None)

    out = {name: {} for name in series}
    active_places = [p for p in places if p.get("status") == "active"]
    for kind in kinds:
        total = whole(usable[kind])
        here = [p for p in active_places if str(p.get("kind") or "area") == kind and p.get("capacity")]
        # Each place counts up to its capacity, never more, so an over-full place can't cancel out a free one; the
        # horses beyond a place's capacity are said apart.
        taken = sum(min(stays_on.get(p["id"], 0), p["capacity"]) for p in here)
        over = sum(max(0, len(occupants_on.get(p["id"], ())) - p["capacity"]) for p in here)
        out["usable_capacity"][kind] = cell(total if usable[kind] else None)
        out["places_without_capacity"][kind] = cell(sum(1 for c in usable[kind] if not c))
        out["occupied"][kind] = cell(len(occupied[kind]))
        out["held"][kind] = cell(len(held[kind] - occupied[kind]))   # a horse that is in counts as in, not also held
        out["occupancy_rate"][kind] = cell(round(taken / total, 4) if total else None)
        out["over_capacity"][kind] = cell(over)
        out["restricted_capacity"][kind] = cell(whole(restricted[kind]))
        out["in_restricted_places"][kind] = cell(len(in_restricted[kind]))
    return {**result, **out}


async def _serve_capacity_snapshot(db, user):
    from core.tenancy import resolve_barn_id
    return await capacity_snapshot(db, resolve_barn_id(user))


def _capacity_metric_on() -> bool:
    # Places, capacities and statuses exist only while the location dictionary is on.
    from core import facility_features
    return _report_metrics_on() and facility_features.enabled("locations")


CAPACITY_SNAPSHOT = register(MetricContract(
    id="facility.capacity_snapshot",
    version=1,
    domain="facility",
    owner_group="Communications",
    title="Barn and pasture capacity: usable capacity, occupied and held, restricted kept apart",
    sources=(
        SourceFact("core/facility_locations.py", "facility_locations", "kind, capacity, status, live, name_key",
                   "location-dictionary-v1", "recorded"),
        SourceFact("routes/backlog.py", "stall_assignments",
                   "data.status, data.location_id, data.stall_id, data.horse_id, data.horse_name, horse_id, archived_at",
                   "stall-assignment-occupancy-v1", "recorded"),
        SourceFact("routes/horses.py", "horses",
                   "id, name, barn_name, archived_at, lifecycle_state, merged_into_horse_id",
                   "horse-identity-v1", "recorded"),
    ),
    series=(("usable_capacity", "recorded"), ("places_without_capacity", "recorded"), ("occupied", "recorded"),
            ("held", "recorded"), ("occupancy_rate", "recorded"), ("restricted_capacity", "recorded"),
            ("in_restricted_places", "recorded"), ("over_capacity", "recorded")),
    unit=("summed capacity (usable; restricted or quarantined), horses (occupied, held, in or held in restricted or "
          "quarantined places), horses (over capacity, beyond a place's capacity), places (without a capacity) and a "
          "fraction (rate)"),
    grain="barn x place kind, at the request time",
    cohort="setup roles (barn management), own active barn only",
    aggregation="ratio",
    numerator=("live occupied or hold assignments on each active place of the kind, each place counted up to its "
               "capacity (horses beyond a capacity are over_capacity); approved placement plans are not counted"),
    denominator="summed capacity of the kind's active places, only when every one of them has a capacity",
    dedupe_key=("current horse id, merges followed (row id, else data id, else the one current horse by name)",
                "when no current horse is named: the data id, else the stamped id under location_ids, else the horse "
                "name key; a stay with no horse is its own"),
    date_basis="live records at the request time; a past date is not answered (hold and occupied are edited in place)",
    missingness="no_telemetry_is_null",
    retention="derived on request from live records; nothing is stored",
    contains_personal_data=False,
), _serve_capacity_snapshot, enabled=_capacity_metric_on)
