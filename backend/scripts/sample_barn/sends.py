"""The seed sends nothing: no mail, no text, no push, no call to any outside
service.

Three layers, each enough on its own for the case it covers:

1. ``quiet_environment`` blanks every outside service's credentials in this
   process before the app is imported, so the app's own "not configured"
   branches are the ones that run.
2. ``nothing_leaves`` replaces the app's mail function for the length of a
   seed run with one that hands nothing to anybody and writes no log line
   (the app's own unconfigured branch logs the address it would have written
   to). It answers what that branch answers, so the rows the routes store are
   the rows an environment without a mail service stores.
3. ``nothing_leaves`` also refuses, and counts, every outbound HTTP request
   and mail connection this process attempts, whatever library makes it. The
   app's text and push senders are plain HTTP calls, so this is where they
   stop. The database driver does not use these paths and is not touched.

``held`` (returned by ``nothing_leaves``) says what was stopped. A seed run
expects ``held.attempts`` to be empty: the count is the proof, the refusal is
the guarantee.

Nothing here imports from the app until ``nothing_leaves`` runs.
"""
from __future__ import annotations

import sys
from contextlib import ExitStack, contextmanager
from typing import Any, Dict, Iterator, List, MutableMapping

#: Settings that belong to an outside service, by prefix. Blanked, never read.
OUTSIDE_SERVICE_PREFIXES = (
    "RESEND_", "TWILIO_", "FCM_", "EXPO_", "OPENAI_", "ANTHROPIC_", "STRIPE_", "SENTRY_", "DOCUSIGN_",
    "GOOGLE_CALENDAR_SYNC_", "RENDER_API_",
)
#: The same, by exact name.
OUTSIDE_SERVICE_SETTINGS = ("GOOGLE_APPLICATION_CREDENTIALS",)

#: What the app's mail function answers when no mail service is configured
#: (``mailer.send``). The stand-in answers the same.
NOT_SENT = {"status": "dev_logged", "dev": True}


class SendRefused(RuntimeError):
    """An outbound call was attempted during a seed run."""


class Held:
    """What a seed run stopped. ``mail`` counts calls to the app's mail
    function by template (never an address). ``attempts`` names each outbound
    path that was tried and refused; a seed run leaves it empty."""

    def __init__(self) -> None:
        self.mail: Dict[str, int] = {}
        self.attempts: List[str] = []

    def summary(self) -> Dict[str, Any]:
        return {"mail_not_sent": dict(sorted(self.mail.items())), "refused": list(self.attempts)}


def quiet_environment(env: MutableMapping[str, str]) -> List[str]:
    """Blank every outside service's settings in ``env``. Returns the names
    blanked (names only). Call before the app is imported: the app loads its
    settings file without replacing a value that is already set, a blank one
    included."""
    blanked = []
    for name in sorted(env):
        if name.startswith(OUTSIDE_SERVICE_PREFIXES) or name in OUTSIDE_SERVICE_SETTINGS:
            if env.get(name):
                blanked.append(name)
            env[name] = ""
    for name in ("RESEND_API_KEY", "STRIPE_API_KEY", "OPENAI_API_KEY", "SENTRY_DSN", "TWILIO_SMS_ENABLED"):
        env.setdefault(name, "")     # set and empty, so a settings file cannot supply one later
    return blanked


def _refusing(held: Held, path: str, *, asynchronous: bool = False):
    if asynchronous:
        async def refuse_async(*args: Any, **kwargs: Any):
            held.attempts.append(path)
            raise SendRefused(f"the sample barn seed sends nothing: {path} was refused")
        return refuse_async

    def refuse(*args: Any, **kwargs: Any):
        held.attempts.append(path)
        raise SendRefused(f"the sample barn seed sends nothing: {path} was refused")
    return refuse


def _outbound_paths() -> List[tuple]:
    """(owner, attribute, name, asynchronous) for every way out of this
    process that an installed library offers. A library that is not installed
    cannot be used to send, and is skipped."""
    paths: List[tuple] = []

    import http.client
    import smtplib
    paths.append((http.client.HTTPConnection, "request", "http.client", False))
    paths.append((smtplib.SMTP, "connect", "smtplib", False))

    try:
        import httpx
        paths.append((httpx.HTTPTransport, "handle_request", "httpx", False))
        paths.append((httpx.AsyncHTTPTransport, "handle_async_request", "httpx (async)", True))
    except ImportError:
        pass
    try:
        from urllib3.connectionpool import HTTPConnectionPool
        paths.append((HTTPConnectionPool, "urlopen", "urllib3", False))
    except ImportError:
        pass
    try:
        import aiohttp
        paths.append((aiohttp.ClientSession, "_request", "aiohttp", True))
    except ImportError:
        pass
    try:
        import resend
        paths.append((resend.Emails, "send", "resend", False))
    except ImportError:
        pass
    return paths


def _rebind(original: Any, replacement: Any) -> List[tuple]:
    """Point every loaded module's name for ``original`` at ``replacement``.
    The app's modules import the mail function under their own names, so
    replacing it in its home module alone would miss them. Returns what to
    put back."""
    changed = []
    for module in list(sys.modules.values()):
        names = getattr(module, "__dict__", None)
        if not isinstance(names, dict):
            continue
        for name, value in list(names.items()):
            if value is original:
                names[name] = replacement
                changed.append((names, name))
    return changed


@contextmanager
def nothing_leaves() -> Iterator[Held]:
    """Until the block ends, the app's mail function sends nothing and logs
    nothing, and every outbound request this process attempts is refused and
    counted."""
    import mailer

    held = Held()
    original_send = mailer.send

    async def not_sent(to: str = "", subject: str = "", template: Any = None, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        name = template if isinstance(template, str) and template else "untemplated"
        held.mail[name] = held.mail.get(name, 0) + 1
        return dict(NOT_SENT)

    rebound = _rebind(original_send, not_sent)
    with ExitStack() as restore:
        restore.callback(lambda: [names.__setitem__(name, original_send) for names, name in rebound])
        for owner, attribute, path, asynchronous in _outbound_paths():
            original = getattr(owner, attribute)
            setattr(owner, attribute, _refusing(held, path, asynchronous=asynchronous))
            restore.callback(setattr, owner, attribute, original)
        yield held
