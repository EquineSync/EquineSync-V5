"""
Email layer for EquineSync.

Design goals:
- Single send() entry-point usable from any endpoint.
- Provider-agnostic: today Resend, tomorrow could be SES/Postmark.
- Dev mode (no RESEND_API_KEY) logs the message body so the flow still works
  end-to-end without external dependencies.
- Templates live in /app/backend/email_templates/*.html and are simple
  str.format_map(SafeDict()) substitutions to avoid template engine overhead.
- Branded base layout wraps every email for a consistent EquineSync identity.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import email_look

logger = logging.getLogger("equinesync.mailer")

TEMPLATES_DIR = Path(__file__).parent / "email_templates"

#: RFC 2606 reserves these names for documentation and testing: mail addressed to them reaches nobody, and handing it
#: to the provider only earns a bounce against the sending domain. A domain is reserved when it is one of these second-
#: level names or under one, or when its top-level label is one of the reserved top-level names. Sample and test people
#: (the staging sample barn among them) are given such addresses so that nothing sent to them can reach a person.
RESERVED_TEST_DOMAINS = frozenset({"example.com", "example.net", "example.org"})
RESERVED_TEST_TOP_LEVEL = frozenset({"example", "test", "invalid", "localhost"})


def reserved_test_domain(address: Optional[str]) -> Optional[str]:
    """The reserved name an address is at, or None. Only the part after the last "@" is read; a trailing ">" (as in
    "Name <a@example.com>") and a trailing dot are ignored, and case does not matter. Anything but a string is None."""
    if not isinstance(address, str):
        return None
    text = address.strip().rstrip(">").strip()
    if "@" not in text:
        return None
    domain = text.rpartition("@")[2].strip().rstrip(".").lower()
    if not domain:
        return None
    for name in RESERVED_TEST_DOMAINS:
        if domain == name or domain.endswith("." + name):
            return name
    top = domain.rpartition(".")[2]
    return top if top in RESERVED_TEST_TOP_LEVEL else None


def _holds_reserved_addresses() -> bool:
    """Everywhere but the test suite (APP_ENV=test, which CI sets, and conftest sets unless APP_ENV is already set).
    There every send keeps today's path:
    conftest sets only a placeholder key, so tests that send stub the provider themselves, and many send to reserved
    addresses on purpose."""
    return os.environ.get("APP_ENV", "").strip().lower() != "test"


class SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _load_template(name: str) -> str:
    fp = TEMPLATES_DIR / f"{name}.html"
    if not fp.exists():
        raise FileNotFoundError(f"Template not found: {name}")
    return fp.read_text(encoding="utf-8")


def render(template: str, variables: Dict[str, Any], base: str = "_base") -> str:
    """Render a named HTML template with simple {var} substitution wrapped in a brand layout.

    ``base`` selects the wrapping layout (default ``_base``; auth/transactional
    emails use ``_base_auth`` which has a neutral, non-invite footer).
    """
    merged_vars = _email_defaults()
    merged_vars.update(variables or {})
    body = _load_template(template).format_map(SafeDict(merged_vars))
    base_tpl = _load_template(base)
    return base_tpl.format_map(SafeDict({**merged_vars, "content": body}))


def _clean_url(value: str, fallback: str) -> str:
    value = (value or "").strip().rstrip("/")
    if value.startswith(("https://", "http://")):
        return value
    return fallback


def _email_defaults() -> Dict[str, str]:
    website_url = _clean_url(os.environ.get("WEBSITE_URL", ""), "https://equine-sync.com")
    app_url = _clean_url(
        os.environ.get("APP_BASE_URL", "") or os.environ.get("PUBLIC_APP_URL", ""),
        "https://www.equine-sync.com",
    )
    download_url = _clean_url(
        os.environ.get("MOBILE_APP_DOWNLOAD_URL", "") or os.environ.get("APP_DOWNLOAD_URL", ""),
        app_url,
    )
    return {
        "website_url": html_lib.escape(website_url, quote=True),
        "app_url": html_lib.escape(app_url, quote=True),
        "logo_url": email_look.logo_address(),
        "download_url": html_lib.escape(download_url, quote=True),
    }


async def send(
    to: str,
    subject: str,
    template: Optional[str] = None,
    variables: Optional[Dict[str, Any]] = None,
    html: Optional[str] = None,
    text: Optional[str] = None,
    base: str = "_base",
    preserve_ambiguity: bool = False,
    invoice_notice_dispatch: Optional[str] = None,
) -> Dict[str, Any]:
    """Send a transactional email. Returns {status, id?, dev?}; a template that fails to render adds reason."""
    if template:
        # FF-29-R007: the template renders inside a try. One that fails to render (a stray brace in its markup, a
        # missing file) hands nothing to the provider, so it is a definite "error", answered here, never raised: raised
        # before the send's own try, it read as an unknown outcome to the invoice notice and as a 500 to the invite
        # routes. The answer and the log carry a fixed phrase and the error type, never the address or a value.
        try:
            html = render(template, variables or {}, base=base)
        except Exception as e:
            logger.warning("[mailer] not handed to the provider: template render failed template=%s error_type=%s",
                           template, type(e).__name__)
            return {"status": "error", "reason": "render_failed", "error": "template render failed", "dev": False}

    api_key = os.environ.get("RESEND_API_KEY", "").strip()
    sender = os.environ.get("RESEND_FROM", "EquineSync <hello@equine-sync.com>")

    # Link mails: logged without the address or a preview. admin_setup is the set-password link of an account a
    # platform administrator set up (core/admin_setup.py).
    recovery_message = template in ("verify_email", "password_reset", "admin_setup")
    if not api_key:
        if recovery_message:
            logger.warning("[mailer] recovery message undelivered: provider unconfigured")
            return {"status": "dev_logged", "dev": True}
        logger.warning(
            "[mailer:DEV] Email NOT sent (RESEND_API_KEY missing). to=%s subject=%s preview=%s",
            to, subject, (html or "")[:160].replace("\n", " ") + "…",
        )
        return {"status": "dev_logged", "dev": True}

    # A reserved test address is answered as an environment without a mail service answers: every caller already
    # handles that ("not configured"), and nothing is handed to the provider. The log names the reserved name only.
    reserved = reserved_test_domain(to) if _holds_reserved_addresses() else None
    if reserved:
        logger.info("[mailer] not handed to the provider: reserved test domain %s template=%s", reserved, template)
        return {"status": "dev_logged", "dev": True}

    import resend  # local import keeps optional dep light
    resend.api_key = api_key
    params = {"from": sender, "to": [to], "subject": subject}
    if invoice_notice_dispatch is not None:
        if len(invoice_notice_dispatch) != 64 or any(c not in '0123456789abcdef' for c in invoice_notice_dispatch):
            raise ValueError('Invalid invoice notice correlation')
        params['tags'] = [{'name': 'invoice_notice_dispatch', 'value': invoice_notice_dispatch}]
    if html: params["html"] = html
    if text: params["text"] = text

    # Directive 21 finding (21 Sep 2026): a successful send left no log line at
    # all, so an operator reading the service logs could not tell "sent" from
    # "never attempted". One line each way, address masked to its first three
    # characters like the audit metadata.
    masked_to = (to or "").split("@")[0][:3] + "…@" + ((to or "").split("@")[1] if "@" in (to or "") else "")
    try:
        result = await asyncio.to_thread(resend.Emails.send, params)
        logger.info("[mailer] sent to=%s subject=%s id=%s", masked_to, subject, result.get("id"))
        return {"status": "sent", "id": result.get("id"), "dev": False}
    except Exception as e:
        msg = str(e)

        # Sandbox mode: API works but recipient not allowed. Treat like dev mode so the
        # caller surfaces the magic link to the inviter for manual sharing.
        sandbox = "verify a domain" in msg.lower() or "testing emails" in msg.lower()
        if preserve_ambiguity:
            from resend.exceptions import ResendError
            rejected = isinstance(e, ResendError) and str(e.code) in {'400', '401', '403', '404', '422', '429'}
            # A timeout, 5xx, empty/malformed response or unknown exception may
            # follow provider acceptance. Do not authorize a blind resend.
            status = ('sandbox' if sandbox else 'error') if rejected else 'unknown'
            logger.warning('[mailer] send outcome=%s to=%s subject=%s error_type=%s',
                           status, masked_to, subject, type(e).__name__)
            return {'status': status, 'dev': bool(rejected and sandbox)}
        if recovery_message:
            logger.warning("[mailer] recovery message failed error_type=%s", type(e).__name__)
            return {"status": "sandbox" if sandbox else "error", "dev": sandbox}
        logger.warning("[mailer] send failed to=%s subject=%s error=%s", masked_to, subject, msg)
        return {"status": "sandbox" if sandbox else "error", "error": msg, "dev": sandbox}
