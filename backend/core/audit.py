"""core/audit.py — Phase 5 immutable audit logging service (write-side).

An append-only operational/security audit trail written to the ``audit_log``
collection. Deliberately mirrors the analytics ``_track`` pattern:

* **Fail-open.** A write failure NEVER propagates to the caller and never
  blocks the primary action — audit is observational, not load-bearing.
* **Barn-stamped.** Every entry carries ``barn_id`` so the trail inherits the
  Phase-4 multi-tenant isolation guarantees (reads, when added in 5D, scope
  via ``barn_filter``).
* **PII-minimized.** A redaction pass strips sensitive keys (passwords, tokens,
  hashes, secrets) from ``metadata`` as defense-in-depth even though call-sites
  are expected to pass minimal, non-sensitive metadata.

v1 is **WRITE-ONLY**: there is no read/list API (deferred to Phase 5D, which
will also audit reads of the audit log itself). Retention is **indefinite** in
v1 — no TTL index. See ``docs/AUDIT_LOGGING.md``.

P01-E (ADM-005, decision D-08, 15 Oct 2026) adds a second, **fail-closed**
tier beside the fail-open ``record``:

* ``record_required`` — the row must be acknowledged by the store before the
  caller continues; otherwise ``AuditUnavailable`` (HTTP 503) is raised and
  nothing is disclosed or started. Used by the Assist customer-data reads.
* ``required_action`` — an async context manager for money, messaging and
  critical actions: an *intent* row is required before the action starts; an
  *outcome* row (success / refused / failed / uncertain) is written afterwards
  and linked by one ``action_id``. The outcome row is best-effort: once an
  external call has been made it cannot be undone, so an outcome-row failure
  is reported on the handle (``outcome_recorded`` False), never hidden and
  never presented as proof that the charge or email did not happen.
* ``health`` — process-local degraded state (recent failures in a window) that
  ``/admin/portal/health`` exposes for the portal's audit-degraded indication.
  Which routes are fail-closed, routine (fail-open) or still unresolved is
  declared in ``core/audit_policy.py``; ``core/audit_route.py`` records the
  403 denials those routers raise (F-06-4).

FF-43-R004 (IDENTITY_FEATURES=audit_context, the lead's answers on #1672, 19 Dec
2026) adds an optional typed ``context`` to a row; see ``context_enabled``. With
the switch off every row is exactly as before.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import uuid
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Deque, Dict, Optional, Tuple

from fastapi import HTTPException, Request

from core.db import db
from core.logging_config import audit_correlation_var, platform_gated
from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id

logger = logging.getLogger(__name__)

# Sensitive-data redaction. A metadata key is redacted when its normalized form
# (lowercased, separators/camelCase boundaries collapsed to alphanumerics) either
# (a) contains any sensitive *fragment* — so variants like `resetToken`,
# `verificationToken`, `authorization_header`, `apiKey`, `secretKey`, `jwt`,
# `session_token_id`, `password_hash` are all caught — or (b) exactly matches a
# token-bearing key whose name has no obvious fragment (e.g. accept/reset/verify
# URLs that embed a raw token).
_SENSITIVE_FRAGMENTS = (
    "password", "passwd", "token", "secret", "authorization",
    "credential", "apikey", "jwt", "hash",
)
_SENSITIVE_EXACT = {
    "devaccepturl", "accepturl", "reseturl", "verifyurl",
}
_MAX_STR = 500          # truncate over-long metadata strings
_MAX_LIST = 50          # cap metadata list length
_MAX_DEPTH = 6          # guard against pathological nesting

# Strong refs to fire-and-forget denial tasks so they aren't GC'd mid-flight.
_bg_tasks: set = set()


def _collapse_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _is_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    collapsed = _collapse_key(key)
    if collapsed in _SENSITIVE_EXACT:
        return True
    return any(frag in collapsed for frag in _SENSITIVE_FRAGMENTS)


def _redact(value: Any, _depth: int = 0) -> Any:
    if _depth > _MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if _is_sensitive_key(k):
                out[k] = "[redacted]"
            else:
                out[k] = _redact(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(v, _depth + 1) for v in list(value)[:_MAX_LIST]]
    if isinstance(value, str) and len(value) > _MAX_STR:
        return value[:_MAX_STR] + "…"
    return value


def _client_meta(request: Optional[Request]) -> Tuple[Optional[str], Optional[str]]:
    if request is None:
        return None, None
    ua = request.headers.get("user-agent")
    # The trusted client address that core.client_ip.ClientIpMiddleware
    # stored for this request (read from the scope: the audit test harnesses
    # admit no new imports here). Without the middleware (tests), the peer.
    scope = getattr(request, "scope", None)
    state = scope.get("state") if isinstance(scope, dict) else None
    if isinstance(state, dict) and "client_ip" in state:
        ip = state["client_ip"]
    else:
        ip = request.client.host if request.client else None
    return ua, ip


PLATFORM_AUDIT_BARN_ID = "platform"

# Rows that record that something was read. A list of recent activity about one person or
# record leaves out the reads that were served, so that views do not crowd out what was done
# (G1a-2: since G1a each view of a user leaves two rows naming them). A read that was not
# served stays listed: the portal's own refused reads are ``permission.denied`` rows, and
# Assist's refused and missing-id reads are ``admin.assist.read.<scope>`` rows whose outcome
# is ``denied`` or ``not_found``. The full trail (GET /api/admin/portal/audit-logs) shows
# every row.
PORTAL_READ_ACTION_PREFIXES = ("admin.read.access", "admin.portal.read.")
# Whole actions, not prefixes: ``admin.portal.me`` is written on every load of the portal, and
# a later action that merely starts with those letters is not a read.
PORTAL_READ_ACTIONS = ("admin.portal.me",)
ASSIST_READ_ACTION_PREFIXES = ("admin.assist.read.",)


def not_a_served_read(*, keep_assist_reads: bool = False) -> dict:
    """A Mongo clause: the row is not a read that was served. A row is left out only when its
    action is a read action AND its outcome is exactly ``success``, the one value that means a
    view was returned; a refusal, a missing-id lookup, any outcome added later and a row with
    no outcome all stay listed. Join it to a list's own clause with ``$and``, inside the
    query and before any limit, so the limit counts the rows that are kept.

    ``keep_assist_reads`` is for Assist's own account view, where who opened the account
    through Assist is the view's record; every other list leaves Assist's served reads out."""
    prefixes = PORTAL_READ_ACTION_PREFIXES + (() if keep_assist_reads else ASSIST_READ_ACTION_PREFIXES)
    parts = [re.escape(p) for p in prefixes] + [re.escape(a) + "$" for a in PORTAL_READ_ACTIONS]
    return {"$or": [{"action": {"$regex": "^(?!" + "|".join(parts) + ")"}},
                    {"outcome": {"$ne": "success"}}]}


# ---------------------------------------------------------------------------
# FF-43-R004: typed audit context (IDENTITY_FEATURES=audit_context)
# ---------------------------------------------------------------------------
#
# With the switch on, every row written during a request carries ``context.correlation_id``: the id
# RequestContextMiddleware makes for that request (core.logging_config.audit_correlation_var), never the caller's
# X-Request-ID. A row written outside a request has none. A caller may also give a ``context``: exactly what allowed
# the action, why, and references to the record before and after. The operator is taken from the signed-in user, never
# from the caller. Values stay in ``metadata``, where each domain already decides what it may keep: ``before`` and
# ``after`` name the record and the fields that changed. A context that doesn't validate is dropped and flagged
# (``context_invalid``) by the fail-open writer and refused by the two fail-closed ones. With the switch off a given
# context is neither read nor checked. A barn reader is shown neither field (core.audit_barn_view).

CONTEXT_ENV_VAR = "IDENTITY_FEATURES"
CONTEXT_FEATURE = "audit_context"
# Exactly what allowed an action; ``ref`` names it: the role, the delegation, the guardian link, the break-glass
# grant, the Assist case, the provider grant, the trainer-client link a trainer reaches a rider through
# (``trainer_link``, FF-43-R004 PR 3a, the owner, 20 Dec), or (``self``) the person's own record. There is no kind for
# a scheduled job yet: no job passes a context, so the kind is added when one first needs it (the lead).
AUTHORITY_KINDS = frozenset({"barn_role", "platform_role", "delegation", "guardian_link", "break_glass",
                             "assist_case", "provider_grant", "trainer_link", "self"})
_GIVEN_PARTS = ("authority", "reason", "before", "after", "on_behalf_of")
_REFERENCE_KEYS = frozenset({"resource_type", "id", "version", "fields"})


def context_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(CONTEXT_ENV_VAR) or ""
    return CONTEXT_FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


# A version is stored as a BSON integer, so it must fit in 64 bits.
_VERSION_RANGE = range(-(2 ** 63), 2 ** 63)
# FF-43-R004 (1): a context's ``before`` and ``after`` version is also read in the admin audit drawer, where a
# browser holds a number exactly only up to 2^53 - 1, so a larger one would show as a different number with nothing
# to say so. A reference's version is kept to that range; a larger one is refused, as any version that isn't a whole
# number is. ``_VERSION_RANGE`` stays 64-bit: ``core/corrections.py`` reuses it for whole numbers that aren't shown.
_REFERENCE_VERSION_RANGE = range(-(2 ** 53 - 1), 2 ** 53)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _too_long(*values: str) -> bool:
    """An identifier the redaction pass would cut short (``_MAX_STR``): refused, so none is stored changed."""
    return any(len(value) > _MAX_STR for value in values)


def _reference_problem(part: str, ref: Any) -> Optional[str]:
    if not isinstance(ref, dict) or set(ref) - _REFERENCE_KEYS:
        return f"{part}: unknown key"
    if not (_text(ref.get("resource_type")) and _text(ref.get("id"))):
        return f"{part}: needs resource_type and id as text"
    if _too_long(ref["resource_type"], ref["id"]):
        return f"{part}: resource_type and id must be at most {_MAX_STR} characters"
    version = ref.get("version")
    if "version" in ref and (isinstance(version, bool) or not isinstance(version, int)
                             or version not in _REFERENCE_VERSION_RANGE):
        return f"{part}: version must be a whole number"
    fields = ref.get("fields")
    if not isinstance(fields, list) or not fields or not all(_text(f) for f in fields):
        return f"{part}: fields must be a non-empty list of names"
    if len(fields) > _MAX_LIST:
        return f"{part}: at most {_MAX_LIST} fields"
    if _too_long(*fields):
        return f"{part}: a field name must be at most {_MAX_STR} characters"
    return None


def context_problem(context: Any, user: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why a caller's ``context`` can't be recorded, or None. Only what the caller gives is checked; the request's
    correlation id never makes a row invalid. The words name the part, never a value."""
    if not isinstance(context, dict):
        return "the context is not an object"
    for key in context:
        if key not in _GIVEN_PARTS:
            return f"unknown part: {key}"
    if not isinstance(user, dict) or not _text(user.get("id")):
        return "no signed-in operator"
    authority = context.get("authority")
    if authority is None:
        return "authority: missing"
    if not isinstance(authority, dict) or set(authority) != {"kind", "ref"}:
        return "authority: needs exactly kind and ref"
    if not isinstance(authority["kind"], str) or authority["kind"] not in AUTHORITY_KINDS:
        return "authority: unknown kind"
    if not _text(authority["ref"]):
        return "authority: ref must be text"
    if _too_long(authority["ref"]):
        return f"authority: ref must be at most {_MAX_STR} characters"
    if "reason" in context:
        reason = context["reason"]
        if not isinstance(reason, dict) or set(reason) != {"text"} or not _text(reason["text"]):
            return "reason: needs exactly text, as text"
    for part in ("before", "after"):
        if part in context:
            problem = _reference_problem(part, context[part])
            if problem:
                return problem
    if "on_behalf_of" in context:
        whom = context["on_behalf_of"]
        if not isinstance(whom, dict) or set(whom) != {"kind", "id"} or not all(_text(v) for v in whom.values()):
            return "on_behalf_of: needs exactly kind and id, as text"
        if _too_long(*whom.values()):
            return f"on_behalf_of: kind and id must be at most {_MAX_STR} characters"
    return None


def _typed_context(context: Any, user: Optional[Dict[str, Any]], action: str) -> Dict[str, Any]:
    """The fields a row gains with the switch on: ``context`` (when there is anything to put in it) and, for a given
    context that doesn't validate, ``context_invalid``."""
    correlation = {"correlation_id": cid} if (cid := audit_correlation_var.get()) else {}
    if context is None:
        return {"context": correlation} if correlation else {}
    problem = context_problem(context, user)
    if problem:
        logger.warning("audit context not recorded (%s) action=%s", problem, action)
        return {**({"context": correlation} if correlation else {}), "context_invalid": problem}
    operator = {"user_id": user["id"], "role": user.get("role"), "platform_role": user.get("platform_role")}
    if "on_behalf_of" in context:
        operator["on_behalf_of"] = dict(context["on_behalf_of"])
    typed = {"operator": operator, **{part: context[part] for part in ("authority", "reason", "before", "after")
                                      if part in context}}
    return {"context": _redact({**typed, **correlation})}


def build_entry(
    *,
    action: str,
    user: Optional[Dict[str, Any]] = None,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
    barn_id: Optional[str] = None,
    request: Optional[Request] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    status_code: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
    context: Any = None,
) -> Dict[str, Any]:
    """Build a single immutable audit entry (pure — no DB I/O). ``context``: see FF-43-R004 above; read only with
    IDENTITY_FEATURES=audit_context."""
    ua, ip = _client_meta(request)
    actor_user_id = None
    if user is not None:
        actor_user_id = user.get("id")
        if actor_email is None:
            actor_email = user.get("email")
        if actor_role is None:
            actor_role = user.get("role")
        if barn_id is None:
            # A request that passed the platform-role gate (core.logging_config.platform_gated) files a row that names
            # no barn with the platform, as core/audit_route files the access rows of platform routes. Any other row
            # that names no barn goes to the actor's barn.
            barn_id = PLATFORM_AUDIT_BARN_ID if platform_gated() else resolve_barn_id(user)
    if barn_id is None:
        # F-30-5 (2 Oct 2026): a row with no user and no named barn is a system
        # or command-line write. It used to be filed under `primary`, the barn
        # public signups share, where a barn-scoped audit reader would see
        # platform operations. It belongs to no barn.
        barn_id = PLATFORM_AUDIT_BARN_ID
    # Voice actions say where they came from (core.voice_features.origin_of,
    # same rule). Inline on purpose: this pure factory calls only the helpers
    # above it, and reads no application module but the module's own imports
    # (core.tenancy, and core.logging_config for the correlation id and the platform-gate mark).
    headers = getattr(request, "headers", None) if request is not None else None
    origin = ((headers.get("x-client-origin") if headers is not None else None) or "").strip().lower()
    metadata = {**(metadata or {}), "client_origin": "siri"} if origin == "siri" else (metadata or {})
    return {
        "id": str(uuid.uuid4()),
        "ts": datetime.now(timezone.utc).isoformat(),
        "barn_id": barn_id,
        "actor_user_id": actor_user_id,
        "actor_email": (actor_email.lower() if isinstance(actor_email, str) and actor_email else None),
        "actor_role": actor_role,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "outcome": outcome,
        "status_code": status_code,
        "ip": ip,
        "user_agent": ua,
        "metadata": _redact(metadata),
        **(_typed_context(context, user, action) if context_enabled() else {}),
    }


async def record(
    *,
    action: str,
    user: Optional[Dict[str, Any]] = None,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
    barn_id: Optional[str] = None,
    request: Optional[Request] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    status_code: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
    context: Any = None,
    row_id: Optional[str] = None,
    _db: Any = None,
) -> None:
    """Append one audit entry. **Fail-open** — never raises to the caller. A ``context`` that doesn't validate is
    dropped and the row flagged ``context_invalid`` (FF-43-R004).

    ``row_id`` (FF-43-R004 PR 3b), an ObjectId's text (``str(ObjectId())``), is the row's ``id``, and its ``_id`` as
    that ObjectId, so the admin portal opens the row by its reference. A caller gives it to name the row before it is
    written (a correction record's ``audit_action_id``). The row is then stored once: a duplicate-key answer means it
    already is, which isn't a failure.

    Only the routes in ``core.audit_policy.ROUTINE_READS`` (and the
    unresolved ones, until classified) may rely on this; a lost row is
    counted in ``health()`` so the portal can show that audit is degraded.
    """
    try:
        entry = build_entry(
            action=action, user=user, actor_email=actor_email,
            actor_role=actor_role, barn_id=barn_id, request=request,
            resource_type=resource_type, resource_id=resource_id,
            outcome=outcome, status_code=status_code, metadata=metadata, context=context,
        )
        if row_id is not None:
            from bson import ObjectId
            entry["id"], entry["_id"] = row_id, ObjectId(row_id)
        await (_db if _db is not None else db).audit_log.insert_one(entry)
        _note_success()
    except Exception as error:
        from pymongo.errors import DuplicateKeyError
        if row_id is not None and isinstance(error, DuplicateKeyError):
            _note_success()   # the row with this id is already stored
            return
        _note_failure()
        logger.exception("audit.record failed (fail-open) action=%s", action)


# ---------------------------------------------------------------------------
# P01-E (ADM-005, D-08): degraded state, fail-closed writes, intent → outcome
# ---------------------------------------------------------------------------

HEALTH_WINDOW_SECONDS = 600  # "recent" for the degraded indication

_state: Dict[str, Any] = {
    "failures_total": 0,
    "successes_total": 0,
    "last_failure_at": None,
    "last_success_at": None,
    "recent_failures": deque(),  # datetimes of failures inside the window
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _note_success() -> None:
    _state["successes_total"] += 1
    _state["last_success_at"] = _now().isoformat()


def _note_failure() -> None:
    now = _now()
    _state["failures_total"] += 1
    _state["last_failure_at"] = now.isoformat()
    _state["recent_failures"].append(now)


def _prune(now: datetime) -> None:
    recent: Deque[datetime] = _state["recent_failures"]
    while recent and (now - recent[0]).total_seconds() > HEALTH_WINDOW_SECONDS:
        recent.popleft()


def health(now: Optional[datetime] = None) -> Dict[str, Any]:
    """Process-local audit-store health for the portal's degraded indication.

    ``degraded`` is true while any write failed inside the window. The
    counters are per API process (not shared across instances or restarts);
    the response says so (``scope``) rather than implying a platform view.
    """
    now = now or _now()
    _prune(now)
    recent = len(_state["recent_failures"])
    return {
        "degraded": recent > 0,
        "failures_in_window": recent,
        "window_seconds": HEALTH_WINDOW_SECONDS,
        "failures_total": _state["failures_total"],
        "successes_total": _state["successes_total"],
        "last_failure_at": _state["last_failure_at"],
        "last_success_at": _state["last_success_at"],
        "scope": "process",
    }


def reset_health_for_tests() -> None:
    _state.update({"failures_total": 0, "successes_total": 0, "last_failure_at": None,
                   "last_success_at": None, "recent_failures": deque()})


class AuditUnavailable(HTTPException):
    """The audit store did not acknowledge a required row: nothing is disclosed or started."""

    def __init__(self, action: str, action_id: Optional[str] = None):
        super().__init__(
            status_code=503,
            detail={
                "code": "audit_unavailable",
                "message": "The audit store did not confirm this action's record, so it was not performed. "
                           "Nothing was disclosed, charged or sent. Try again once audit is healthy.",
                "action": action,
                "action_id": action_id,
            },
        )
        self.action = action
        self.action_id = action_id
        self.before_effect = False  # set by required_action when its intent row is refused


class AuditContextInvalid(AuditUnavailable):
    """A fail-closed row's ``context`` didn't validate (FF-43-R004): it is refused like a store failure, before
    anything is disclosed or started, and says why."""

    def __init__(self, action: str, why: str, action_id: Optional[str] = None):
        super().__init__(action, action_id=action_id)
        self.detail = {**self.detail, "code": "audit_context_invalid", "why": why,
                       "message": "This action's audit record was incomplete, so it was not performed. Nothing was "
                                  "disclosed, charged or sent."}
        self.why = why


def _refuse_invalid_context(action: str, context: Any, user: Optional[Dict[str, Any]],
                            action_id: Optional[str] = None) -> None:
    if context is not None and context_enabled():
        problem = context_problem(context, user)
        if problem:
            logger.error("audit context refused (%s) action=%s", problem, action)
            raise AuditContextInvalid(action, problem, action_id=action_id)


async def record_required(
    *,
    action: str,
    user: Optional[Dict[str, Any]] = None,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
    barn_id: Optional[str] = None,
    request: Optional[Request] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    status_code: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
    entry_id: Optional[str] = None,
    context: Any = None,
    _db: Any = None,
) -> Dict[str, Any]:
    """Append one entry and **require** the store's acknowledgement.

    Raises ``AuditUnavailable`` (503) when the insert fails or is not
    acknowledged. The caller must call this *before* disclosing data or
    starting an action, so a refusal here means nothing happened.

    ``entry_id`` (P01-E2, R-487-01) gives the row a deterministic ``_id``: a
    retry of the same action writes the same row, and a duplicate-key answer
    means the row is already stored, which is the acknowledgement.

    A ``context`` that doesn't validate raises ``AuditContextInvalid`` (FF-43-R004)
    before anything is written.
    """
    from pymongo.errors import DuplicateKeyError

    _refuse_invalid_context(action, context, user, action_id=(metadata or {}).get("action_id"))
    entry = build_entry(
        action=action, user=user, actor_email=actor_email,
        actor_role=actor_role, barn_id=barn_id, request=request,
        resource_type=resource_type, resource_id=resource_id,
        outcome=outcome, status_code=status_code, metadata=metadata, context=context,
    )
    if entry_id:
        entry["_id"] = entry_id
    try:
        result = await (_db if _db is not None else db).audit_log.insert_one(dict(entry))
        if not getattr(result, "acknowledged", True):
            raise RuntimeError("audit insert not acknowledged")
    except DuplicateKeyError:
        _note_success()
        return entry
    except Exception:
        _note_failure()
        logger.exception("audit.record_required failed (fail-closed) action=%s", action)
        raise AuditUnavailable(action, action_id=(metadata or {}).get("action_id"))
    _note_success()
    return entry


# The action_id of the ``required_action`` block currently running on this task,
# so a write made inside it (the editor adapter's atomic proof, R-420-03) can be
# stamped with the id without the caller threading it through.
current_action_id: ContextVar[Optional[str]] = ContextVar("audit_current_action_id", default=None)


class ActionHandle:
    """What a ``required_action`` block can see and report."""

    def __init__(self, action: str, action_id: str, intent_entry: Dict[str, Any], operation_id: Optional[str] = None):
        self.action = action
        self.action_id = action_id
        self.operation_id = operation_id
        self.intent_entry = intent_entry
        self.external_started_at: Optional[str] = None
        self.outcome: Optional[str] = None
        self.outcome_recorded: Optional[bool] = None
        self.outcome_metadata: Dict[str, Any] = {}
        # A normal exit records "success" unless the route says the effect is not
        # a success yet (a pending provider result) or at all (a failed one).
        self.outcome_override: Optional[str] = None
        self.status_override: Optional[int] = None   # the HTTP status the route will answer with

    def effect_started(self) -> None:
        """Call immediately before the first call or write that can commit an effect:
        a provider call, a mail send, a delete, **or a local database update**
        (R-420-02). After this point an exception means the effect may exist, so the
        outcome is recorded ``uncertain``, never ``failed``."""
        self.external_started_at = _now().isoformat()

    # kept for callers written before R-420-02; same meaning
    external_started = effect_started

    def no_effect(self) -> None:
        """The write was acknowledged and matched nothing (P01-E2, R-487-01): the
        effect is proven absent, so a refusal raised now is ``refused``, not
        ``uncertain``."""
        self.external_started_at = None

    def note(self, **metadata: Any) -> None:
        self.outcome_metadata.update(metadata)

    def summary(self) -> Dict[str, Any]:
        """For the response: the stable id and whether the outcome row was confirmed.
        ``audit_outcome_recorded`` False means the store lost the outcome row *after*
        the action; it never means the action did not happen."""
        return {
            "audit_action_id": self.action_id,
            "audit_intent_recorded": True,
            "audit_outcome": self.outcome,
            "audit_outcome_recorded": self.outcome_recorded,
            **({"operation_id": self.operation_id} if self.operation_id else {}),
        }


async def _record_outcome(handle: ActionHandle, *, outcome: str, status_code: Optional[int],
                          user, request, resource_type, resource_id, _db, context: Any = None,
                          barn_id: Optional[str] = None) -> None:
    """The linked outcome row, written through ``record_required`` so it leaves
    by the same seam as the intent row. Its loss is reported on the handle and
    counted; it is never raised, because the action has already happened."""
    handle.outcome = outcome
    try:
        await record_required(
            action=handle.action, user=user, request=request, barn_id=barn_id,
            resource_type=resource_type, resource_id=resource_id,
            outcome=outcome, status_code=status_code,
            metadata={**handle.outcome_metadata, "action_id": handle.action_id, "phase": "outcome",
                      "external_started_at": handle.external_started_at,
                      **({"operation_id": handle.operation_id} if handle.operation_id else {})},
            context=context, _db=_db,
        )
        handle.outcome_recorded = True
    except AuditUnavailable:
        handle.outcome_recorded = False
        logger.error("audit outcome row lost (action already performed) action=%s action_id=%s",
                     handle.action, handle.action_id)


@asynccontextmanager
async def required_action(
    *,
    action: str,
    user: Optional[Dict[str, Any]],
    request: Optional[Request] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    operation_id: Optional[str] = None,
    action_id: Optional[str] = None,
    context: Any = None,
    barn_id: Optional[str] = None,
    _db: Any = None,
) -> AsyncIterator[ActionHandle]:
    """Fail-closed intent, then a linked outcome, for money / messaging / critical actions.

    * Before the block runs, an ``<action>.intent`` row with a fresh
      ``action_id`` must be acknowledged, or ``AuditUnavailable`` is raised and
      the block never runs.
    * After the block: ``success``; an ``HTTPException`` raised before
      ``external_started()`` is ``refused``; any other exception is ``failed``
      before the external call and ``uncertain`` after it (the side effect may
      have happened: reconcile, do not assume). The outcome row is best-effort
      and its fate is on the handle.
    * ``action_id`` (P01-E2, R-487-01): a caller that holds a durable action
      identity (``core.admin_action_claims``) passes it, so a retry runs under
      the same id and its intent row is the same row (deterministic ``_id``).
    * ``context`` (FF-43-R004) goes on the intent and the outcome row; one that
      doesn't validate refuses the action before the block runs.
    * ``barn_id`` files both rows in that barn's log (``build_entry`` otherwise uses
      the actor's own barn), as ``record_required`` does.
    """
    stable = action_id is not None
    action_id = action_id or uuid.uuid4().hex
    try:
        intent = await record_required(
            action=f"{action}.intent", user=user, request=request, barn_id=barn_id,
            resource_type=resource_type, resource_id=resource_id,
            outcome="intent", status_code=None,
            metadata={**(metadata or {}), "action_id": action_id, "phase": "intent",
                      **({"operation_id": operation_id} if operation_id else {})},
            **({"entry_id": f"{action_id}:intent"} if stable else {}),
            context=context, _db=_db,
        )
    except AuditUnavailable as refused:
        # R-487-D07: the refusal precedes any effect, so a caller holding a durable
        # receipt for this action may release it as confirmed no-effect.
        refused.before_effect = True
        raise
    handle = ActionHandle(action, action_id, intent, operation_id=operation_id)
    token = current_action_id.set(action_id)
    try:
        yield handle
    except HTTPException as exc:
        outcome = "uncertain" if handle.external_started_at else "refused"
        await _record_outcome(handle, outcome=outcome, status_code=exc.status_code, user=user,
                              request=request, resource_type=resource_type, resource_id=resource_id, _db=_db,
                              context=context, barn_id=barn_id)
        raise
    except BaseException:
        outcome = "uncertain" if handle.external_started_at else "failed"
        await _record_outcome(handle, outcome=outcome, status_code=None, user=user, request=request,
                              resource_type=resource_type, resource_id=resource_id, _db=_db, context=context,
                              barn_id=barn_id)
        raise
    else:
        await _record_outcome(handle, outcome=handle.outcome_override or "success",
                              status_code=handle.status_override or 200, user=user,
                              request=request, resource_type=resource_type, resource_id=resource_id, _db=_db,
                              context=context, barn_id=barn_id)
    finally:
        current_action_id.reset(token)


async def outcome_status(action_id: str, _db: Any = None) -> Dict[str, Any]:
    """Read back whether the outcome row of an action exists (R-420-03 reconciliation).
    Reads the audit store only; it never re-runs the action. Returns
    ``audit_outcome_recorded`` True with the outcome, False when no outcome row is
    stored, or ``None`` when the store could not be read."""
    try:
        row = await (_db if _db is not None else db).audit_log.find_one(
            {"metadata.action_id": action_id, "metadata.phase": "outcome"}, {"_id": 0, "outcome": 1})
    except Exception:
        logger.exception("audit.outcome_status read failed action_id=%s", action_id)
        return {"audit_action_id": action_id, "audit_outcome_recorded": None}
    if row:
        return {"audit_action_id": action_id, "audit_outcome": row.get("outcome"), "audit_outcome_recorded": True}
    return {"audit_action_id": action_id, "audit_outcome_recorded": False}


async def intent_unanswered(action_id: str, _db: Any = None) -> Optional[bool]:
    """Whether an action has an intent row and no outcome or resolution row; None when the store
    could not be read."""
    try:
        rows = await (_db if _db is not None else db).audit_log.find(
            {"metadata.action_id": action_id}, {"_id": 0, "metadata.phase": 1}).to_list(None)
    except Exception:
        logger.exception("audit.intent_unanswered read failed action_id=%s", action_id)
        return None
    phases = {(row.get("metadata") or {}).get("phase") for row in rows}
    return "intent" in phases and not phases & {"outcome", "resolution"}


async def record_resolution(*, action: str, action_id: str, user: Optional[Dict[str, Any]] = None,
                            request: Optional[Request] = None, resource_type: Optional[str] = None,
                            resource_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None,
                            applied: bool = True, _db: Any = None) -> bool:
    """The row that settles an uncertain or lost outcome (P01-E2, R-487-01).

    Written only once durable evidence on the record shows that the effect landed
    (its own proof, read back) or, with ``applied=False``, that it never can (no
    proof and a later action's order, in one read; or its claim is sealed as not
    applied). It links to the same
    ``action_id`` and never replaces the earlier rows. One row per action
    (deterministic ``_id``): an action has one of the two ends, never both.
    Returns whether the store acknowledged it; it never raises, because the
    fact is already proven."""
    try:
        await record_required(
            action=action, user=user, request=request, resource_type=resource_type,
            resource_id=resource_id, outcome="success" if applied else "refused",
            status_code=200 if applied else 409,
            metadata={**(metadata or {}), "action_id": action_id, "phase": "resolution", "reconciled": True},
            entry_id=f"{action_id}:resolution", _db=_db,
        )
        return True
    except AuditUnavailable:
        logger.error("audit resolution row lost action=%s action_id=%s", action, action_id)
        return False


async def record_denial_awaited(user: Optional[Dict[str, Any]], *, capability: str, message: str,
                                request: Optional[Request] = None) -> None:
    """Awaited (not fire-and-forget) denial row; fail-open, counted in ``health``."""
    await record(
        action="permission.denied", user=user, request=request, resource_type="capability",
        resource_id=capability, outcome="denied", status_code=403,
        metadata={"capability": capability, "message": message},
    )


async def job_pass(name: str, coro) -> Any:
    """Audit one background-loop pass (fail-open): the loops cannot refuse, but each
    pass leaves a ``job.<name>`` row with its stats or its failure (F-06-1 for the
    automatic dunning tick and email pass)."""
    try:
        result = await coro
    except Exception as exc:
        await record(action=f"job.{name}", actor_role="system", resource_type="job", resource_id=name,
                     outcome="failed", metadata={"error_type": type(exc).__name__})
        raise
    stats = result.get("stats", result) if isinstance(result, dict) else {}
    await record(action=f"job.{name}", actor_role="system", resource_type="job", resource_id=name,
                 outcome="success", metadata={"stats": stats} if isinstance(stats, dict) else {})
    return result


def record_denial(user: Dict[str, Any], capability: str, message: str) -> None:
    """Sync entrypoint for ``core.permissions.require()`` denials.

    Schedules a fire-and-forget audit write on the running event loop so the
    403 path stays synchronous + behavior-identical. A no-op when there is no
    running loop (e.g. pure unit tests), so ``require()`` is never affected.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        task = loop.create_task(record(
            action="permission.denied", user=user, resource_type="capability",
            resource_id=capability, outcome="denied", status_code=403,
            metadata={"capability": capability, "message": message},
        ))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    except Exception:  # pragma: no cover - scheduling must never break require()
        logger.debug("record_denial scheduling failed", exc_info=True)


async def ensure_audit_indexes(database: Any = None) -> None:
    """Additive, idempotent indexes for the (future) read API + retention work."""
    d = database if database is not None else db
    try:
        await d.audit_log.create_index([("barn_id", 1), ("ts", -1)])
        await d.audit_log.create_index([("action", 1), ("ts", -1)])
        await d.audit_log.create_index([("actor_user_id", 1), ("ts", -1)])
    except Exception:
        logger.exception("ensure_audit_indexes failed (non-fatal)")
    try:
        # One action's rows (intent, outcome, resolution) are found by their shared id, so it is not
        # unique; most rows have none, so it is sparse. Apart from the others: neither stops the other.
        await d.audit_log.create_index("metadata.action_id", name="metadata_action_id_1", sparse=True)
    except Exception:
        logger.exception("ensure_audit_indexes: the action id index failed (non-fatal)")
