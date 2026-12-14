"""core/audit_route.py — a route class that records permission denials (P01-E, F-06-4).

APG-00 finding F-06-4: most per-surface guards (``_require_*``,
``_check_user_mutation_allowed``, ``_require_platform_billing_authority``)
raise 403 without a ``permission.denied`` audit row; only
``require_platform_role`` records one, and it does so fire-and-forget.

``AuditedRoute`` wraps the full request handler (dependencies included) of
every route on a router built with ``route_class=AuditedRoute``. Any
``HTTPException`` with status 403 is recorded with an **awaited** write before
it propagates, so the denial row exists when the 403 leaves the server. The
write is fail-open: a denial is already the safe outcome, and a failed denial
row is counted in ``audit.health`` like any other failure.

Denials raised by ``require_platform_role`` are skipped here because that
function already schedules its own row; the two message prefixes it builds
are exported by ``core.permissions`` so the match is exact, not a guess.

``remember_user`` wraps a ``get_current_user`` dependency so the resolved
user is available on ``request.state.user`` to the denial row.

P01-E2 (ADM-005 part 2, D-08a): the same route class is where the
Founder-classified fail-closed reads in ``audit_policy.GENERIC_ACCESS_ROWS``
get their **acknowledged access row**.
Once the handler has produced a success response and before anything is sent,
``admin.read.access`` (the route template, the path ids, the query keys and
how many there were; no record content; filed with the platform, not in the
acting administrator's barn; its resource named by ``_RESOURCE_TYPES``, for the
admin editor-command receipts by ``_TEMPLATE_RESOURCES``, for the KYC account by
``_KIND_RESOURCES``, or by the one query value ``_QUERY_RESOURCES``
names for a few routes, kept only as the resource id: no other query value is kept)
is written with ``audit.record_required``; a store
that does not acknowledge raises ``AuditUnavailable`` (503) and the response
is discarded, so nothing is disclosed without its row. A routine read
(``audit_policy.ROUTINE_ACCESS_ROWS``: D-08a's three and the G1e billing overview) gets the same row fail-open
(``audit.record``), so a lost row counts in ``audit.health`` without refusing
static configuration. The four Assist reads
keep their own in-handler required row (P01-E) and are not written twice.
"""
from __future__ import annotations

from typing import Any, Callable, Coroutine

from fastapi import Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute

from core import audit
from core import audit_policy
from core.permissions import PLATFORM_DENIAL_MESSAGE_PREFIXES

ACCESS_ACTION = "admin.read.access"
_ID_MAX = 64     # characters kept of a path id, and of the one query value _QUERY_RESOURCES names
_KEY_MAX = 64    # characters kept of each query key, as for a path id
_KEYS_MAX = 20   # query keys kept in one row


# The resource type an access row carries, by path parameter. Named here and never made from the
# parameter's name: the rows are permanent. A ``*_ref`` value is the portal's opaque reference to a
# record, not the record's id, and its type says so.
_RESOURCE_TYPES = {
    "user_id": "user",
    "barn_id": "barn",
    "horse_id": "horse",
    "admin_ref": "subscription_ref",
    "ticket_ref": "support_ticket_ref",
    "audit_ref": "audit_log_ref",
    "operation_id": "billing_operation",
    "practice_id": "practice",
    "subscription_id": "subscription",   # G1e: a subscription and a free period (a comped subscription row)
}


# G1d: the admin editor-command receipts name the request they acknowledge by their `request_id`
# path value. Other routes use a parameter of that name for other things (AI drafts, care
# checklists), so it is not in the path table. This table is closed and keyed by method and exact
# route template; it names the parameter whose value is the id, cut to 64 characters as every path
# id is, and its type.
_TEMPLATE_RESOURCES = {
    ("GET", "/api/editor-commands/admin_facility_editor/edit/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_facility_status_editor/disable/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_facility_status_editor/reenable/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_support_editor/assign/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_support_editor/notes/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_support_editor/status/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_user_action_editor/approve/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_user_action_editor/reactivate/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_user_action_editor/reject/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_user_action_editor/request-info/{request_id}"): ("request_id", "editor_command_request"),
    ("GET", "/api/editor-commands/admin_user_action_editor/suspend/{request_id}"): ("request_id", "editor_command_request"),
}


# G1c: the KYC account read names its record by two path parameters: `kind` says which collection
# `account_id` is an id in. The row takes the type the path table gives that collection's own id
# (a provider's users.id is a user, a provider_practices.id is a practice), so it joins with the rows
# that name the same record by path. This table is closed and keyed by method, exact route template
# and the `kind` value; it names the parameter whose value is the id. Any other `kind` labels nothing.
_KIND_RESOURCES = {
    ("GET", "/api/admin/billing/kyc/accounts/{kind}/{account_id}", "individual"): ("account_id", "user"),
    ("GET", "/api/admin/billing/kyc/accounts/{kind}/{account_id}", "practice"): ("account_id", "practice"),
}


# G1b, G1c: a few reads name their record by a query value, not a path parameter, so the path
# table cannot label their rows. A fail-closed read that cannot say whose record was opened is no
# record of it. This table is closed and keyed by method and exact route template, never by
# anything the request says: it names the one query key whose value a row may keep, and that
# value's type. The value is cut to 64 characters, as a path id is, and kept only as the row's
# resource_id. This table is the only way a query value enters an access row: every other query
# value, on these routes and every other, is kept as its key alone.
_QUERY_RESOURCES = {
    ("GET", "/api/editor-sources/admin_facility_editor"): ("subject_id", "barn"),
    ("GET", "/api/editor-sources/admin_facility_status_editor"): ("subject_id", "barn"),
    ("GET", "/api/editor-sources/admin_support_editor"): ("subject_id", "support_ticket_ref"),
    ("GET", "/api/editor-sources/admin_user_action_editor"): ("subject_id", "user"),
    ("GET", "/api/admin/billing/barn-platform-fee/revenue"): ("barn_id", "barn"),
}


def _resource(params: dict) -> tuple:
    """(resource_type, resource_id) for the first path parameter ``_RESOURCE_TYPES`` names.
    A parameter it does not name gives the row no resource: the route and the params in the
    row's metadata still say what was read."""
    for name, value in params.items():
        kind = _RESOURCE_TYPES.get(name)
        if kind:
            return kind, value
    return None, None


def _template_resource(method: str, template: str, params: dict) -> tuple:
    """(resource_type, resource_id) for a route ``_TEMPLATE_RESOURCES`` names; (None, None) for any
    other route, or when the named id is absent or empty. ``params`` are the row's own path params,
    already cut to 64 characters."""
    named = _TEMPLATE_RESOURCES.get((method.upper(), template))
    if not named:
        return None, None
    key, kind = named
    value = params.get(key) or ""
    return (kind, value) if value else (None, None)


def _kind_resource(method: str, template: str, params: dict) -> tuple:
    """(resource_type, resource_id) for a route ``_KIND_RESOURCES`` names, by its ``kind`` path value;
    (None, None) for any other route or kind, or when the named id is absent or empty. ``params`` are
    the row's own path params, already cut to 64 characters."""
    named = _KIND_RESOURCES.get((method.upper(), template, params.get("kind")))
    if not named:
        return None, None
    key, kind = named
    value = params.get(key) or ""
    return (kind, value) if value else (None, None)


def _query_resource(method: str, template: str, query_params) -> tuple:
    """(resource_type, resource_id) for a route ``_QUERY_RESOURCES`` names; (None, None) for any
    other route, or when the named value is absent or empty."""
    named = _QUERY_RESOURCES.get((method.upper(), template))
    if not named:
        return None, None
    key, kind = named
    value = str(query_params.get(key) or "")[:_ID_MAX]
    return (kind, value) if value else (None, None)


async def _access_row(request: Request, template: str, *, required: bool) -> None:
    user = getattr(request.state, "user", None)
    params = {k: str(v)[:_ID_MAX] for k, v in (request.path_params or {}).items()}
    resource_type, resource_id = _resource(params)
    if resource_type is None:
        resource_type, resource_id = _template_resource(request.method, template, params)
    if resource_type is None:
        resource_type, resource_id = _kind_resource(request.method, template, params)
    if resource_type is None:
        resource_type, resource_id = _query_resource(request.method, template, request.query_params)
    write = audit.record_required if required else audit.record
    # Filed with the platform, not under the acting administrator's own barn (build_entry's default):
    # a barn's audit readers (GET /api/audit-logs) are served their barn's rows, and this row names
    # a platform route and the ids it read. Query keys are the caller's text, so they are bounded:
    # each is cut, at most _KEYS_MAX are kept, and the row says how many distinct keys there were.
    query_keys = sorted({str(k)[:_KEY_MAX] for k in request.query_params.keys()})
    await write(
        action=ACCESS_ACTION, user=user if isinstance(user, dict) else None, request=request,
        barn_id=audit.PLATFORM_AUDIT_BARN_ID,
        resource_type=resource_type, resource_id=resource_id, outcome="success", status_code=200,
        metadata={"route": f"{request.method.upper()} {template}", "params": params,
                  "query_keys": query_keys[:_KEYS_MAX], "query_keys_total": len(query_keys),
                  "required": required},
    )


def remember_user(get_current_user: Callable[..., Any]) -> Callable[..., Any]:
    """Return a dependency that resolves the user and stores it on ``request.state``."""

    async def _dep(request: Request, user=Depends(get_current_user)):
        request.state.user = user
        return user

    return _dep


def _is_platform_role_denial(detail: Any) -> bool:
    return isinstance(detail, str) and detail.startswith(PLATFORM_DENIAL_MESSAGE_PREFIXES)


class AuditedRoute(APIRoute):
    """Record a ``permission.denied`` row for any 403 the route raises."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()

        template = self.path

        async def handler(request: Request) -> Response:
            try:
                response = await original(request)
            except HTTPException as exc:
                if exc.status_code == 403 and not _is_platform_role_denial(exc.detail):
                    user = getattr(request.state, "user", None)
                    await audit.record_denial_awaited(
                        user if isinstance(user, dict) else None,
                        capability=f"route:{request.method} {request.url.path}",
                        message=str(exc.detail)[:200],
                        request=request,
                    )
                raise
            key = (request.method.upper(), template)
            if response.status_code < 400:
                if key in audit_policy.GENERIC_ACCESS_ROWS:
                    await _access_row(request, template, required=True)   # 503 here: nothing is sent
                elif key in audit_policy.ROUTINE_ACCESS_ROWS:
                    await _access_row(request, template, required=False)
            return response

        return handler
