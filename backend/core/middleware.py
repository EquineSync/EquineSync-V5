"""Phase 10A — pure ASGI request-context + completion-log middleware.

Implemented as a **pure ASGI** middleware (not Starlette's BaseHTTPMiddleware)
so the per-request `contextvars` set here propagate cleanly into the downstream
handler AND any values the handler sets (e.g. `user_id`/`barn_id` from
`get_current_user`) remain visible when we emit the request-completion log —
which BaseHTTPMiddleware's task-hopping would lose.

Strictly additive:
  * adds an `X-Request-ID` response header (never overwrites an existing one)
  * gives each request a fresh, server-made audit correlation id (FF-43-R004), never read from a header
  * logs one INFO completion line (or ERROR on unhandled exception) per request
  * never reads/logs request bodies, headers, or the query string
  * re-raises exceptions unchanged (response body/status are untouched)
  * resets all contextvars in `finally` so nothing leaks between requests
"""
from __future__ import annotations

import logging
import time
import uuid

from core.logging_config import (
    audit_correlation_var,
    request_id_var,
    user_id_var,
    user_role_var,
    barn_id_var,
    request_method_var,
    mask_token_paths,
    request_path_var,
    sanitize_request_id,
)

logger = logging.getLogger("equinesync.request")


class RequestContextMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        incoming = None
        for k, v in scope.get("headers", []):
            if k == b"x-request-id":
                try:
                    incoming = v.decode("latin-1")
                except Exception:
                    incoming = None
                break
        rid = sanitize_request_id(incoming)

        t_rid = request_id_var.set(rid)
        t_corr = audit_correlation_var.set(uuid.uuid4().hex)   # the server's own, whatever the caller sent
        t_uid = user_id_var.set(None)
        t_bid = barn_id_var.set(None)
        t_role = user_role_var.set(None)

        status_holder = {"code": 500}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", rid.encode("latin-1")))
                status_holder["code"] = message["status"]
            await send(message)

        method = scope.get("method")
        # path only — never the query string — with a share-link token masked (FF-31-R006); every log line written
        # during the request reads this masked path
        path = mask_token_paths(scope.get("path"))
        t_method = request_method_var.set(method)
        t_path = request_path_var.set(path)
        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.exception(
                "request failed",
                extra={"method": method, "path": path, "status_code": 500, "duration_ms": duration_ms},
            )
            raise
        else:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.info(
                "request completed",
                extra={"method": method, "path": path,
                       "status_code": status_holder["code"], "duration_ms": duration_ms},
            )
        finally:
            request_id_var.reset(t_rid)
            audit_correlation_var.reset(t_corr)
            user_id_var.reset(t_uid)
            barn_id_var.reset(t_bid)
            user_role_var.reset(t_role)
            request_method_var.reset(t_method)
            request_path_var.reset(t_path)
