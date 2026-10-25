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


def register(contract: MetricContract, compute: Callable[..., Awaitable[Dict[str, Any]]]) -> MetricContract:
    validate(contract)
    if contract.id in REGISTRY:
        raise ContractError(f"{contract.id}: already registered")
    REGISTRY[contract.id] = contract
    COMPUTE[contract.id] = compute
    return contract


async def serve(metric_id: str, db, user) -> Optional[Dict[str, Any]]:
    """Compute a registered metric for the caller's scope, or None if unknown."""
    contract = REGISTRY.get(metric_id)
    if contract is None:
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
            {"_id": 0, "user_id": 1, "steps": 1, "completed": 1}).to_list(None):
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
    confirmed = sum(1 for row in records.values() if row.get("completed") is True)
    return {**result, "self_reported_steps": steps,
            "confirmed_completion": {"value": confirmed, "of": accounts, "fact_kind": "confirmed"}}


async def _serve_barn_setup_progress(db, user):
    from core.tenancy import resolve_barn_id
    from routes.onboarding import ONBOARDING_STEPS
    return await barn_setup_progress(db, resolve_barn_id(user), [s["id"] for s in ONBOARDING_STEPS])


SETUP_PROGRESS = register(MetricContract(
    id="adoption.barn_setup_progress",
    version=1,
    domain="adoption",
    owner_group="Communications",
    title="Barn setup progress",
    sources=(
        SourceFact("core/account_memberships.py", "account_memberships", "barn_id, role, membership_status",
                   "membership-mirror-v1", "recorded"),
        SourceFact("routes/onboarding.py", "onboarding_progress", "steps.<step_id>",
                   "onboarding-steps-v1", "self_reported"),
        SourceFact("routes/onboarding.py", "onboarding_progress", "completed",
                   "onboarding-complete-readiness-v1", "confirmed"),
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
), _serve_barn_setup_progress)
