"""An account a platform administrator sets up with a free period (free-period slice 2).

The design on #1928 (7648275355), the lead's answer to it (7648678475) and the lead's answers on #1670 (7881200950):
- The account is created with no usable password. That is the stored hash itself: ``MARKER`` and random hex, which
  bcrypt cannot read, so both ``verify_pwd`` functions answer False and signing in fails as a wrong password does.
  Nothing reads a leading "!" as "deleted" (account deletion writes "!" and hex, without this marker).
- A set-password link is a password-reset token (core/auth_tokens.py), lasting ``config.admin_setup_link_ttl_hours``,
  and the page that uses it is the ordinary reset page. A password set through a reset token while the hash still
  carries the marker verifies the address, in the same write (core/password_reset_sessions.py): the link was mailed
  to it.
- A new link can be sent while the account is a set-up one, not deleted, with the marker still in place. It voids the
  account's unused reset tokens first, so the older link stops working.
"""
from __future__ import annotations

import html
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

logger = logging.getLogger(__name__)

SIGNUP_SOURCE = "admin_setup"          # core/paywall_gate.SIGN_UP_SOURCES reads it as a sign-up
INVITE_KIND = "admin_setup"            # core/outbound_invites.KINDS
MARKER = "!admin_setup:"
TEMPLATE = "admin_setup"
SUBJECT = "Your EquineSync account is ready"


def marker_hash() -> str:
    """A stored password hash no password matches, saying the account has never had a usable password."""
    return MARKER + secrets.token_hex(32)


def is_marked(password_hash: Any) -> bool:
    return isinstance(password_hash, str) and password_hash.startswith(MARKER)


def deleted(person: Optional[Mapping[str, Any]]) -> bool:
    status = str((person or {}).get("account_status") or "").strip().lower()
    return status == "deleted" or bool((person or {}).get("deleted_at"))


def link_pending(person: Optional[Mapping[str, Any]]) -> bool:
    """Whether a set-password link may be sent to this account: set up here, not deleted, still with no password."""
    return (bool(person) and person.get("signup_source") == SIGNUP_SOURCE and not deleted(person)
            and is_marked(person.get("password_hash")))


def end_words(end: datetime) -> str:
    """An end as the admin screen writes it, in UTC: "Mar 1, 2027, 5:00 PM UTC"."""
    at = end.astimezone(timezone.utc)
    hour = at.hour % 12 or 12
    return f"{at:%b} {at.day}, {at.year}, {hour}:{at:%M} {'AM' if at.hour < 12 else 'PM'} UTC"


def ttl_words(hours: int) -> str:
    if hours % 24 == 0:
        days = hours // 24
        return "1 day" if days == 1 else f"{days} days"
    return "1 hour" if hours == 1 else f"{hours} hours"


async def void_links(db, user_id: str) -> None:
    """The account's unused reset tokens, used now: a link sent before stops working."""
    from core.auth_tokens import PURPOSE_PASSWORD_RESET
    await db.auth_tokens.update_many(
        {"user_id": user_id, "purpose": PURPOSE_PASSWORD_RESET, "used": False},
        {"$set": {"used": True, "used_at": datetime.now(timezone.utc).isoformat()}})


async def send_link(db, person: Mapping[str, Any], *, plan_name: str, ends_at: datetime) -> bool:
    """Issue a set-password link and mail it. True only when the mail service took it, so a caller can give the
    invite cap's claim back otherwise. No link is issued when this service has no paired page to send it to."""
    import mailer
    from core.auth_tokens import PURPOSE_PASSWORD_RESET, issue_token
    from core.config import admin_setup_link_ttl_hours, recovery_frontend_url
    base = recovery_frontend_url()
    if not base:
        return False
    ttl = admin_setup_link_ttl_hours()
    # As forgot-password issues one: the token keeps the account's session epoch, which the reset page checks.
    from core.session_epochs import user_epoch
    raw = await issue_token(db, person["id"], PURPOSE_PASSWORD_RESET, ttl, session_version=user_epoch(person))
    try:
        sent = await mailer.send(
            to=person["email"], subject=SUBJECT, template=TEMPLATE, base="_base_auth",
            # The name is what an administrator typed: escaped, as the mailer puts values into the HTML as given.
            variables={"full_name": html.escape(person.get("full_name") or "there"),
                       "plan_name": html.escape(plan_name),
                       "end_date": end_words(ends_at), "set_up_url": f"{base}/reset-password?token={raw}",
                       "ttl_label": ttl_words(ttl)})
    except Exception:
        logger.warning("admin_setup: the set-password mail could not be handed to the mail service")
        return False
    return not (isinstance(sent, dict) and sent.get("status") in ("error", "sandbox", "dev_logged"))
