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
"""
from __future__ import annotations

from typing import Any, Callable, Coroutine

from fastapi import Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute

from core import audit
from core.permissions import PLATFORM_DENIAL_MESSAGE_PREFIXES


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

        async def handler(request: Request) -> Response:
            try:
                return await original(request)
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

        return handler
