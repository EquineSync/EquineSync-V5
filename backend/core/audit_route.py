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
``admin.read.access`` (the route template, the path ids, the query keys; no
query values, no record content; filed with the platform, not in the acting
administrator's barn) is written with ``audit.record_required``; a store
that does not acknowledge raises ``AuditUnavailable`` (503) and the response
is discarded, so nothing is disclosed without its row. A D-08a routine read
(``audit_policy._D08A_ROUTINE_READS``) gets the same row fail-open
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
_KEY_MAX = 64    # characters kept of each query key, as for a path id
_KEYS_MAX = 20   # query keys kept in one row


def _resource(path_params: dict) -> tuple:
    """(resource_type, resource_id) from the first path id, e.g. user_id -> user."""
    for name, value in path_params.items():
        kind = name[:-3] if name.endswith("_id") else name.replace("_ref", "")
        return kind, str(value)[:64]
    return None, None


async def _access_row(request: Request, template: str, *, required: bool) -> None:
    user = getattr(request.state, "user", None)
    params = {k: str(v)[:64] for k, v in (request.path_params or {}).items()}
    resource_type, resource_id = _resource(params)
    write = audit.record_required if required else audit.record
    # Filed with the platform, not under the acting administrator's own barn (build_entry's default):
    # a barn's audit readers (GET /api/audit-logs) are served their barn's rows, and this row names
    # a platform route and the ids it read. Query keys are the caller's text, so they are bounded.
    query_keys = sorted({str(k)[:_KEY_MAX] for k in request.query_params.keys()})[:_KEYS_MAX]
    await write(
        action=ACCESS_ACTION, user=user if isinstance(user, dict) else None, request=request,
        barn_id=audit.PLATFORM_AUDIT_BARN_ID,
        resource_type=resource_type, resource_id=resource_id, outcome="success", status_code=200,
        metadata={"route": f"{request.method.upper()} {template}", "params": params,
                  "query_keys": query_keys, "required": required},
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
                elif key in audit_policy._D08A_ROUTINE_READS:
                    await _access_row(request, template, required=False)
            return response

        return handler
