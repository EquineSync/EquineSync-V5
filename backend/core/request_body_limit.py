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

Per-path overrides (``path_overrides``) raise the ceiling only where a route
legitimately carries a large body. Today that is the two onboarding CSV import
routes. The largest other bounded bodies are the ~400 KB DocuSign agreement text
and the ~350 KB input-recovery ciphertext, and a field with no bound of its own,
like a horse's name, has this cap as its bound. Files stay under the default: the
browser PUTs a stored file to storage on a presigned URL, and a private recovery
attachment comes through the API 256 KiB at a time. Both limits are
env-overridable so ops can tune them without a code change.

A provider's webhook is held to the default too. DocuSign Connect can be set in
the DocuSign account to include documents, and this repo can't see that setting.
This app reads only the envelope's status and needs no documents, so leave it
off: an event over the limit gets a 413 here and its status doesn't update.

A Quick Add form holds its input until the server says the attempt left nothing
behind, so a 413 on one carries that marker. It's true every time: the body is
read before the guard claims a receipt, so a refusal here is before any claim.
"""
from __future__ import annotations

import os

# Default ceiling for a request body (bytes). 1 MiB clears the largest bounded
# body (DocuSign agreement text, MAX_TEXT_BYTES = 400_000, plus its JSON envelope).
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
        # A calendar (.ics) file sent whole as a JSON string; core/calendar_import reads at most 5 MB of it.
        "/api/calendar-import/preview": limit,
        "/api/calendar-import/commit": limit,   # re-reads the same file: a preview is never trusted
    }


_413_BODY = b'{"detail":"Request body too large."}'
_413_QUICK_ADD_BODY = b'{"detail":"Request body too large.","code":"quick_add_rejected"}'  # quick_add_commands.REJECTED


async def _send_413(scope, send) -> None:
    quick_add = any(key == b"x-editor-request-id" for key, _value in scope.get("headers", []))
    body = _413_QUICK_ADD_BODY if quick_add else _413_BODY
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("latin-1"))]
    await send({"type": "http.response.start", "status": 413, "headers": headers})
    await send({"type": "http.response.body", "body": body})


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
            await _send_413(scope, send)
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
                await _send_413(scope, send)
