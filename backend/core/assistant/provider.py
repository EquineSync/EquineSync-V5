"""The assistant's only way to reach the model provider, Anthropic (FD-2026-12-18-01, step 1b).

The client is built here and nowhere else, and only with a key this app was given (``ANTHROPIC_API_KEY``), passed to
the SDK explicitly. Left to itself the SDK looks for credentials on its own: environment variables, then a profile
on disk from a command-line sign-in. Passing the key makes it read none of those, so a machine that has signed in
cannot reach the API through this app without a key in the app's environment.

Everything that could carry chat text somewhere other than the one request is fixed here, whatever the environment
says:

- the address is ``BASE_URL``, so ``ANTHROPIC_BASE_URL`` cannot send the request elsewhere;
- the SDK's own OpenTelemetry spans are off (``ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content`` would put the
  messages in them), and so is trace propagation;
- the SDK's loggers stay at WARNING: with ``ANTHROPIC_LOG=debug`` the SDK logs every request's options, the messages
  included. They are set again each time a client is built, so a level set after start-up does not stay.

Tests replace ``_http_client`` with a client on a mock transport, so no test reaches the network.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

import anthropic
import httpx2

KEY_ENV = "ANTHROPIC_API_KEY"
BASE_URL = "https://api.anthropic.com"
SDK_LOGGERS = ("anthropic", "httpx2", "httpcore2")
# No retries. An attempt that times out may still be generating, and billed, so a retry can pay for the answer twice;
# and the SDK waits as long as a 429's or 529's retry-after asks (_base_client._calculate_retry_timeout), which could
# outlast the question. So a failure answers its fixed sentence at once and the person may ask again. One attempt is
# bounded by the question's deadline (core/assistant/chat, which runs the whole question under asyncio.timeout).
MAX_RETRIES = 0
TIMEOUT_SECONDS = 45.0
# Connecting gets the SDK's own default, 5 s (anthropic/_constants.DEFAULT_TIMEOUT), and not the whole 45: a bare
# number would set every phase, connect included, and the question's deadline (which starts earlier) would always
# fire first, so a connect that never answers would be counted as a request whose usage is unknown.
CONNECT_TIMEOUT_SECONDS = 5.0
NO_TELEMETRY = {"traces": False, "propagation": False}


class NotConfigured(RuntimeError):
    """No key is set: the assistant cannot answer, and nothing is sent."""


def key() -> Optional[str]:
    value = (os.environ.get(KEY_ENV) or "").strip()
    return value or None


def configured() -> bool:
    return key() is not None


def quiet_sdk_loggers() -> None:
    """Each SDK logger and every logger under it at WARNING. The SDK logs a request's options from a child
    (``anthropic._base_client``), and a child given its own level does not take its parent's, so each is set."""
    names = [name for name in list(logging.root.manager.loggerDict) if name.startswith(tuple(f"{n}." for n in SDK_LOGGERS))]
    for name in (*SDK_LOGGERS, *names):
        logging.getLogger(name).setLevel(logging.WARNING)


# Transport failures that come before any byte of a request goes out: no connection was made (ConnectError,
# ConnectTimeout) or none was free to use (PoolTimeout). The SDK raises its own error from them (``__cause__``). This
# depends on how the pinned SDK wraps them (anthropic 2.23.0, _base_client.py around line 2420: ``raise ... from err``).
# A cause that is missing, or anything else, counts as sent: a later SDK that wraps differently fails toward counting.
NEVER_SENT = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)


def never_sent(error: BaseException) -> bool:
    """Whether a provider error came before any of the request went out, so nothing can have been billed for it.
    A failure once a connection is in use (a read or write error, a read timeout) may follow a request received."""
    return isinstance(error, anthropic.APIConnectionError) and isinstance(error.__cause__, NEVER_SENT)


def _http_client():
    """None: the SDK builds its own. Tests put a client on a mock transport here."""
    return None


def client() -> "anthropic.AsyncAnthropic":
    """A new client for one question; use it as ``async with``, so its connections close when the question ends."""
    api_key = key()
    if api_key is None:
        raise NotConfigured(f"{KEY_ENV} is not set.")
    quiet_sdk_loggers()
    return anthropic.AsyncAnthropic(api_key=api_key, base_url=BASE_URL, max_retries=MAX_RETRIES,
                                    timeout=httpx2.Timeout(TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
                                    open_telemetry=NO_TELEMETRY, http_client=_http_client())
