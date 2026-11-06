"""Reject an over-sized request body before the whole of it is read.

A handler that does ``await request.body()`` or iterates ``request.stream()``
buffers the entire payload in memory first. Without an outer limit a single
request with a huge (or unbounded, chunked) body is a memory-exhaustion vector.
The onboarding CSV routes are the clearest case: ``csv_text`` has no
``max_length`` and ``_parse_csv`` reads every row into a list.

Implemented as **pure ASGI** (not Starlette's ``BaseHTTPMiddleware``), matching
``RequestContextMiddleware`` and ``ClientIpMiddleware``: it never buffers or
re-tasks the request, so the request-completion log and ``X-Request-ID`` the
inner/outer middlewares emit are unaffected.

Two layers, so the body is refused *before* it is read in full:

  * **Declared length (fast path).** Real clients — browsers, httpx, Stripe,
    DocuSign — send ``Content-Length``. If it is over the limit the request is
    refused with 413 without reading a single body byte.
  * **Streamed tally (defense in depth).** A hostile client can omit
    ``Content-Length`` and stream a chunked body. The wrapped ``receive`` keeps
    a running total and, the moment it crosses the limit, raises a
    ``BaseException`` sentinel. It subclasses ``BaseException`` on purpose: the
    body-reading handlers wrap their reads in ``except (ValueError, ...)`` (and
    some in ``except Exception``), so a plain exception would be swallowed by
    the handler instead of aborting the request.

Placement (see ``server.py``): added *before* CORS so it is the innermost of
the app's ASGI middlewares. CORS and ``RequestContextMiddleware`` therefore
wrap it, so a 413 still carries the CORS headers a browser needs to read it and
an ``X-Request-ID`` + completion log line. It still refuses before the handler
reads the body, because none of the outer middlewares touch the request body.

Per-path overrides (``PATH_OVERRIDES``) raise the ceiling only where a route
legitimately carries a large body. Today that is the two onboarding CSV import
routes; every other route's own validation keeps its body well under the
default (the largest bounded body is the ~400 KB DocuSign agreement text, then
the ~350 KB input-recovery ciphertext). Both limits are env-overridable so ops
can tune them without a code change.
"""
from __future__ import annotations

import os

# Default ceiling for a request body (bytes). 1 MiB clears the largest bounded
# body (DocuSign agreement text, MAX_TEXT_BYTES = 400_000, plus its JSON
# envelope) and every webhook event with wide margin.
_DEFAULT_LIMIT = 1 * 1024 * 1024

# The onboarding CSV import carries the whole file as a JSON string with no
# max_length; a real barn import of several thousand rows needs headroom.
_CSV_IMPORT_LIMIT = 8 * 1024 * 1024


def _env_int(name: str, default: int) -> int:
    """A positive integer from the environment, or the default if unset/invalid."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def default_limit() -> int:
    return _env_int("MAX_REQUEST_BODY_BYTES", _DEFAULT_LIMIT)


def csv_import_limit() -> int:
    return _env_int("MAX_CSV_IMPORT_BODY_BYTES", _CSV_IMPORT_LIMIT)


def path_overrides() -> dict[str, int]:
    """Full ASGI paths (the ``/api`` prefix included) that get a higher ceiling."""
    limit = csv_import_limit()
    return {
        "/api/onboarding/csv-preview": limit,
        "/api/onboarding/csv-commit": limit,
    }


_413_BODY = b'{"detail":"Request body too large."}'
_413_HEADERS = [
    (b"content-type", b"application/json"),
    (b"content-length", str(len(_413_BODY)).encode("latin-1")),
]


async def _send_413(send) -> None:
    await send({"type": "http.response.start", "status": 413, "headers": list(_413_HEADERS)})
    await send({"type": "http.response.body", "body": _413_BODY})


class _BodyTooLarge(BaseException):
    """Sentinel to abort a streamed over-sized body past a handler's except Exception."""


class RequestBodyLimitMiddleware:
    """Refuse an http request whose body exceeds the limit for its path."""

    def __init__(self, app, *, default=None, overrides=None):
        self.app = app
        self._default = default if default is not None else default_limit()
        self._overrides = dict(overrides) if overrides is not None else path_overrides()

    def _limit_for(self, path: str) -> int:
        return self._overrides.get(path, self._default)

    @staticmethod
    def _declared_length(scope) -> int | None:
        for key, value in scope.get("headers", []):
            if key == b"content-length":
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return None
        return None

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        limit = self._limit_for(scope.get("path", ""))

        declared = self._declared_length(scope)
        if declared is not None and declared > limit:
            await _send_413(send)
            return

        total = 0
        response_started = False

        async def limited_receive():
            nonlocal total
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body", b""))
                if total > limit:
                    raise _BodyTooLarge()
            return message

        async def watched_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, watched_send)
        except _BodyTooLarge:
            # Only safe to answer if the handler hasn't begun responding; if it
            # already has (it responded before reading the whole body), the
            # oversized read is moot and we let the partial response stand.
            if not response_started:
                await _send_413(send)
