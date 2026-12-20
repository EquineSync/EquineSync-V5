"""An account a platform administrator sets up with a free period (free-period slice 2).

The design on #1928 (7648275355), the lead's answer to it (7648678475) and the lead's answers on #1670 (7881200950):
- The account is created with no usable password. That is the stored hash itself: ``MARKER`` and random hex, which
  bcrypt cannot read, so both ``verify_pwd`` functions answer False and signing in fails as a wrong password does.
  Nothing reads a leading "!" as "deleted" (account deletion writes "!" and hex, without this marker).
- A set-password link is a password-reset token (core/auth_tokens.py), lasting ``config.admin_setup_link_ttl_hours``,
  and the page that uses it is the ordinary reset page. A password set through a reset token while the hash still
  carries the marker verifies the address, in the same write (core/password_reset_sessions.py): the link was mailed
  to it.
- A new link can be sent while the account is a set-up one that can still sign in (not deleted, suspended or disabled),
  with the marker still in place. Once the mail service has taken it, the account's other unused reset tokens are
  voided, so the older link stops working; a link the mail service did not take leaves the older one working.
- Each set-up writes its address's key (``ADDRESS_KEYS``) in its transaction, so two set-ups for one address at the
  same moment conflict, and the second, tried again, finds the first's account (``users.email`` has no unique index).
  The key is a keyed hash of the address (``auth_abuse.identifier_tag``), as the outbound-invite counters keep: it
  outlives a deleted account, and the conflict needs only equality.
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
ADDRESS_KEYS = "admin_setup_addresses"   # one document per address set up here: {_id: its keyed hash, user_id, at}
TEMPLATE = "admin_setup"
SUBJECT = "Your EquineSync account is ready"


def marker_hash() -> str:
    """A stored password hash no password matches, saying the account has never had a usable password."""
    return MARKER + secrets.token_hex(32)


def is_marked(password_hash: Any) -> bool:
    return isinstance(password_hash, str) and password_hash.startswith(MARKER)


def ended(person: Optional[Mapping[str, Any]]) -> bool:
    """A login nobody can use: deleted, suspended or disabled (core/guardian_managed_login.ended_login_status)."""
    from core.guardian_managed_login import ended_login_status
    return bool(ended_login_status(dict(person or {})))


def link_pending(person: Optional[Mapping[str, Any]]) -> bool:
    """Whether a set-password link may be sent to this account: set up here, a login that can still be used, still
    with no password."""
    return (bool(person) and person.get("signup_source") == SIGNUP_SOURCE and not ended(person)
            and is_marked(person.get("password_hash")))


_keys_ready: set = set()


async def ensure_address_keys(db) -> None:
    """Create ``ADDRESS_KEYS`` before a transaction writes it (as core/comped_plans.ensure_collections does): two
    transactions creating one collection conflict. Once per database and process."""
    from pymongo.errors import CollectionInvalid, OperationFailure
    key = (id(getattr(db, "client", None)), getattr(db, "name", None))
    if key in _keys_ready:
        return
    try:
        await db.create_collection(ADDRESS_KEYS, check_exists=False)
    except CollectionInvalid:
        pass
    except OperationFailure as error:
        if error.code != 48:   # NamespaceExists
            raise
    _keys_ready.add(key)


async def claim_address(db, address: str, user_id: str, now: str, *, session) -> None:
    """Write the address's key in the set-up's transaction. A second transaction writing it at the same moment
    conflicts and is tried again from the start. An address set up before keeps its key, which is written over: the
    account check beside it decides whether the address is taken. The key is a keyed hash, never the address."""
    from core.auth_abuse import identifier_tag
    await db[ADDRESS_KEYS].update_one({"_id": identifier_tag(address)}, {"$set": {"user_id": user_id, "at": now}},
                                      upsert=True, session=session)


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


async def unused_links(db, user_id: str) -> list:
    """The token hashes of the account's unused reset links, read before a new one is issued: only these are voided
    once it went out (``void_links``)."""
    from core.auth_tokens import PURPOSE_PASSWORD_RESET
    rows = await db.auth_tokens.find({"user_id": user_id, "purpose": PURPOSE_PASSWORD_RESET, "used": False},
                                     {"_id": 0, "token_hash": 1}).to_list(None)
    return [row["token_hash"] for row in rows if row.get("token_hash")]


async def void_links(db, user_id: str, *, tokens: list) -> None:
    """Those reset links, used now: a link sent before stops working. ``tokens`` are the hashes ``unused_links``
    read before this send, so a link another send issued at the same moment is left alone, and the later one works."""
    from core.auth_tokens import PURPOSE_PASSWORD_RESET
    if not tokens:
        return
    await db.auth_tokens.update_many(
        {"user_id": user_id, "purpose": PURPOSE_PASSWORD_RESET, "used": False, "token_hash": {"$in": list(tokens)}},
        {"$set": {"used": True, "used_at": datetime.now(timezone.utc).isoformat()}})


async def send_link(db, person: Mapping[str, Any], *, plan_name: str, ends_at: datetime) -> Optional[str]:
    """Issue a set-password link and mail it. The new token's hash only when the mail service took it, so a caller
    can give the invite cap's claim back otherwise, and voids older links only once a new one went out. No link is
    issued when this service has no paired page to send it to. A link the mail service did not take keeps its token:
    a send whose answer was lost may still arrive, and nobody else holds it."""
    import mailer
    from core.auth_tokens import PURPOSE_PASSWORD_RESET, _hash, issue_token
    from core.config import admin_setup_link_ttl_hours, recovery_frontend_url
    base = recovery_frontend_url()
    if not base:
        return None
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
        return None
    if isinstance(sent, dict) and sent.get("status") in ("error", "sandbox", "dev_logged"):
        return None
    return _hash(raw)
