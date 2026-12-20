"""The seed sends nothing: no mail, no text, no push, no call to any outside
service.

Three layers, each enough on its own for the case it covers:

1. ``quiet_environment`` blanks every outside service's credentials in this
   process before the app is imported, so the app's own "not configured"
   branches are the ones that run.
2. ``nothing_leaves`` replaces the body of the app's mail function for the
   length of a seed run with one that hands nothing to anybody and writes no
   log line (the app's own unconfigured branch logs the address it would
   have written to). It answers what that branch answers, so the rows the
   routes store are the rows an environment without a mail service stores.
   The body is replaced, not the name: routes keep the function in closures
   and tables of their own, and every one of those must reach the stand-in.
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

from contextlib import ExitStack, contextmanager
from typing import Any, Dict, Iterator, List, Mapping, MutableMapping, Optional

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
    path that was tried and refused; a seed run leaves it empty.

    ``letters`` keeps, in memory only, what the app would have mailed: some
    steps only continue through a link the app sends by mail (accepting an
    invitation, confirming an address), and the seed takes the link from
    here. Nothing in it is ever printed, logged or stored."""

    def __init__(self) -> None:
        self.mail: Dict[str, int] = {}
        self.attempts: List[str] = []
        self.letters: List[Dict[str, Any]] = []

    def summary(self) -> Dict[str, Any]:
        return {"mail_not_sent": dict(sorted(self.mail.items())), "refused": list(self.attempts)}

    def last_letter(self, to: str, template: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The most recent letter the app would have sent to ``to``."""
        for letter in reversed(self.letters):
            if (letter["to"] or "").lower() == (to or "").lower() and template in (None, letter["template"]):
                return letter
        return None


_holding: Optional[Held] = None


def _hold_mail(args: tuple, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """What the stand-in for the app's mail function does with a call."""
    names = ("to", "subject", "template", "variables", "html", "text")
    call = {**dict(zip(names, args)), **kwargs}
    template = call.get("template")
    name = template if isinstance(template, str) and template else "untemplated"
    if _holding is not None:
        _holding.mail[name] = _holding.mail.get(name, 0) + 1
        _holding.letters.append({"to": call.get("to"), "template": name, "variables": dict(call.get("variables") or {}),
                                 "html": call.get("html"), "text": call.get("text")})
    return dict(NOT_SENT)


async def _stand_in(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    # This body runs in place of the app's mail function, with that function's globals: it may name nothing
    # from this module except through an import.
    from scripts.sample_barn import sends
    return sends._hold_mail(args, kwargs)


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
    for name in ("RESEND_API_KEY", "STRIPE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "SENTRY_DSN",
                 "TWILIO_SMS_ENABLED"):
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
        # httpx2 (the AI assistant's SDK runs on it, and starlette's TestClient builds on it once it is installed) has
        # transports of its own, which the httpx ones above do not cover. The TestClient's in-process transport is
        # neither, so the seed still reaches the app's routes.
        import httpx2
        paths.append((httpx2.HTTPTransport, "handle_request", "httpx2", False))
        paths.append((httpx2.AsyncHTTPTransport, "handle_async_request", "httpx2 (async)", True))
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


@contextmanager
def nothing_leaves() -> Iterator[Held]:
    """Until the block ends, the app's mail function sends nothing and logs
    nothing, and every outbound request this process attempts is refused and
    counted."""
    global _holding
    import mailer

    if _holding is not None:
        raise RuntimeError("nothing_leaves is already on")
    held = Held()
    send = mailer.send
    saved = (send.__code__, send.__defaults__, send.__kwdefaults__)

    def put_back() -> None:
        global _holding
        send.__code__, send.__defaults__, send.__kwdefaults__ = saved
        _holding = None

    with ExitStack() as restore:
        _holding = held
        restore.callback(put_back)
        # The function object stays the one every route already holds; only what it does changes.
        send.__code__, send.__defaults__, send.__kwdefaults__ = _stand_in.__code__, None, None
        for owner, attribute, path, asynchronous in _outbound_paths():
            original = getattr(owner, attribute)
            setattr(owner, attribute, _refusing(held, path, asynchronous=asynchronous))
            restore.callback(setattr, owner, attribute, original)
        yield held


# ---- notices the app queues for its dispatcher ------------------------------------------------------------------

#: Where the app queues a notice for its dispatcher (``notifications.drain_once``).
NOTICE_COLLECTION = "task_events"

#: How long a notice the seed queued stays out of a running server's reach.
#: The seed delivers its notices itself well inside this; the lease only
#: matters to a run that is stopped half way, which leaves this long to run
#: the teardown (or the seed again) before a server would deliver them.
NOTICE_LEASE_HOURS = 6

#: The name the seed's claim carries, so a claimed notice can be told apart.
NOTICE_CLAIM_TOKEN = "sample-barn-seed"

#: What every sample person who signs in sets, through the app's own
#: preference route, as soon as their account exists: notices arrive in the
#: app only. Text messages are off by default and the seed never opts anyone
#: in. One place, so a ruling changes one thing.
QUIET_PREFERENCES = {"email_enabled": False, "push_enabled": False, "digest_enabled": False}

#: Said in every run's report. A server running on the target reads the barn on
#: its own schedule; the seed starts none of these jobs and cannot stop one.
#: The auto-nudge mails each person whose setup record is not complete once it
#: has been untouched for three days, daily (``routes/reports.send_nudges``).
#: The app starts such a record for a barn manager who accepts an invitation
#: (``routes/invites.py``) and for anyone who reads their setup progress, as the
#: manager's dashboard does (``GET /onboarding/progress``). Only a facility admin
#: or barn owner may complete setup, and only their own; the seed makes nobody
#: in either role. For an adult ``minor_communication.notice_addresses`` reads
#: no switch. The owner daily digest and the weekly recap are recurring sends,
#: held for a person whose Email or digest switch is off
#: (``owner_digest._resolve_owner_email``), which ``QUIET_PREFERENCES`` sets; a
#: person who turns one back on is mailed. The daily digest carries owner
#: updates only where ``core/owner_update_email.enabled`` (both features named).
#: Every mail needs the server's mail key (``mailer.send``).
SCHEDULED_JOBS = (
    "Scheduled jobs on the target read this barn too. The auto-nudge (off with DISABLE_AUTO_NUDGES) mails, every "
    "day, each person whose setup is not complete once it has been untouched for three days, and no switch of theirs "
    "holds it. The app starts a setup when a barn manager accepts an invitation and when anyone opens the manager's "
    "dashboard or a setup screen, and no sample person may complete one: after this seed the invited barn manager is "
    "mailed, and after a capture each person the dashboard was opened as. The owner daily "
    "digest (off with DISABLE_OWNER_DIGEST), which carries the owner updates published here where COMMS_FEATURES "
    "names owner_update_email and dispatch_ledger, and the weekly recap (off with DISABLE_OWNER_WEEKLY_RECAP) are "
    "held by each sample person's Email and digest switches, which are off. Mail leaves only where the server has a "
    "mail key. Check the target's scheduled jobs before a seed.")


def _claim() -> Dict[str, str]:
    """The seed's claim on a notice, in the dispatcher's own field and form,
    lasting ``NOTICE_LEASE_HOURS`` from now."""
    from datetime import timedelta

    import notifications

    until = notifications._now() + timedelta(hours=NOTICE_LEASE_HOURS)
    return {"token": NOTICE_CLAIM_TOKEN, "until": notifications._iso(until)}


def claim_new_notice(collection_name: str, row: MutableMapping[str, Any]) -> None:
    """Claim a queued notice as it is stored (the ``on_insert`` hook of
    ``tags.tagging``).

    A server running on the same database looks for queued notices every few
    seconds and would deliver one the seed queued, by mail too, before the
    seed got to it. The dispatcher skips a notice another pass has claimed, so
    the seed stores each of its notices already claimed, in the dispatcher's
    own field and form, and then delivers it itself with no mailer
    (``run.settle_notices``). A notice the app queues with an upsert is
    claimed the same way, when the upsert inserts it."""
    if collection_name != NOTICE_COLLECTION or row.get("dispatched_at"):
        return
    row.setdefault("dispatch_claim", _claim())


def keep_notice_claim(collection_name: str, update: Any) -> Any:
    """Keep the seed's claim on a notice the dispatcher puts back unfinished
    (the ``on_update`` hook of ``tags.tagging``).

    The app's dispatcher lets go of a notice it has not finished: after an
    error, to try again, and when mail is held until quiet hours end. A
    server on the same database would then take it. So where the app's own
    update gives up the claim without marking the notice done, the update
    that runs sets the seed's claim again instead, with a new lease, in the
    one write. A notice the dispatcher finishes gives up its claim as the
    app means it to. Returns the update to run; the app's own is never
    changed in place."""
    if collection_name != NOTICE_COLLECTION or not isinstance(update, Mapping):
        return update
    unset = update.get("$unset")
    setting = update.get("$set") if isinstance(update.get("$set"), Mapping) else {}
    if not isinstance(unset, Mapping) or "dispatch_claim" not in unset or setting.get("dispatched_at"):
        return update
    kept = {operator: fields for operator, fields in update.items() if operator != "$unset"}
    others = {field: value for field, value in unset.items() if field != "dispatch_claim"}
    if others:
        kept["$unset"] = others
    kept["$set"] = {**setting, "dispatch_claim": _claim()}
    return kept


@contextmanager
def own_claims_not_waited_for() -> Iterator[None]:
    """Until the block ends, a message sent in this process does not wait for
    a pass that holds its notice.

    The app delivers a message's notice inside the request that sends it
    (``notifications.dispatch_now``). Where another pass holds the notice, it
    asks again for up to ``DISPATCH_WAIT_SECONDS`` and then leaves the notice
    to that pass. During a seed run the holder is always the seed itself
    (``claim_new_notice``), which delivers once the pack is built
    (``run.settle_notices``): the wait could only run out, once for every
    message. Here the app asks once and leaves the notice at once, with the
    answer the wait would have ended in. Nothing it stores is different, and
    the app's own setting is untouched in every other process."""
    import notifications

    wait = notifications.DISPATCH_WAIT_SECONDS
    notifications.DISPATCH_WAIT_SECONDS = 0
    try:
        yield
    finally:
        notifications.DISPATCH_WAIT_SECONDS = wait
