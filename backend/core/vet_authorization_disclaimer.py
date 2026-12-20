"""The disclaimer on the emergency vet Authorization Record (#1588): the full and short texts as approved (17 Dec 2026),
when each is shown, and the record of an agreement.

A person agrees before they see the record:
- the full text, the first time they open a page that shows the record;
- the short notice 30 days after their last agreement to either text, and every 30 days after that;
- the full text again 180 days (six 30-day intervals) after their last agreement to it. The short notice due then is
  skipped, and comes back 30 days after that agreement.
Only an agreement to the current version and words counts (its version and the hash of the text it was given to), so
new words ask everyone for the full text again even if the version were left unchanged. An agreement that can't be
read (not a record, no usable time, a time in the future) counts as none: the full text is shown.

Each agreement is kept on the person's user row, one field per text, with the time, the version, a hash of the exact
text shown and the IP it was given from. Like the Terms agreement it holds an IP, so it is a secret field
(core/helpers.USER_SECRET_FIELDS) and only the person's own account export returns it.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

VERSION = "2026-12-17"
FULL = "full"
SHORT = "short"
KINDS = (FULL, SHORT)
FIELDS = {FULL: "emergency_vet_disclaimer_full", SHORT: "emergency_vet_disclaimer_short"}
SHORT_INTERVAL = timedelta(days=30)
FULL_INTERVAL = timedelta(days=180)

# The approved wording, with its typing errors corrected. Paragraphs are shown in order.
TEXTS = {
    FULL: (
        "This Authorization Record holds the horse owner's own instructions for emergency veterinary care. The options "
        "cover whether the barn may authorize treatment before the owner is reached, any spending limit or conditions, "
        "and which veterinarian to call first, and which veterinarian providers are approved or not allowed. By "
        "selecting agree a user confirms he/she understands EquineSync only stores and displays the owner's "
        "instructions. EquineSync does not provide veterinary or emergency care, does not contact a veterinarian, and "
        "does not authorize treatment.",
        "These instructions are an arrangement between the owner, the barn and the veterinarian. EquineSync is not a "
        "party to that arrangement. This record does not replace any consent, agreement or form that the veterinarian "
        "or the barn requires.",
        "EquineSync does not guarantee that this record will be available, seen or followed in an emergency, for "
        "example during a service outage or without an internet connection.",
        "The owner is responsible for keeping these instructions up to date. They end when the horse changes owner, and "
        "the new owner must set their own instructions. EquineSync advises that Barn Owners and Staff should still try "
        "to reach the owner whenever they can, and whenever a medical event occurs with a horse in their care. "
        "EquineSync is not liable for the actions taken by any user of the platform or services provided by "
        "EquineSync. By selecting agree the user releases EquineSync from any and all liability, and understands "
        "EquineSync is not a party in any agreement between the users of the platform and its services including but not limited "
        "to the horse owner and any contracted party or provider of care, training, services, or veterinarian care.",
        "All decisions related to a horse's care belong to the horse's owner, and it is the owner's responsibility to "
        "ensure their directives are received and understood by the horse's care providers. Decisions include but are not "
        "limited to choices about the horse's care, the costs of that care, and what services are allowed. Those "
        "choices remain with the owner and the professionals the owner has delegated care decisions or contracted. To "
        "the extent the law allows, EquineSync's liability is limited as set out in the Terms of Service. Please "
        "confirm agreement and understanding of this disclosure to proceed.",
    ),
    SHORT: (
        "Please confirm agreement and understanding to the following: EquineSync stores this owner's instructions but "
        "does not provide veterinary care, contact a vet, or authorize treatment, and cannot guarantee this record is "
        "seen or current. Barn Owners, Managers, Staff, Trainers, and Other Care Providers are advised to reach the "
        "horse's owner to confirm directives, and this is especially important in the event of an emergency. "
        "EquineSync is not responsible or liable for any misunderstanding of the horse's owner's directives, and is "
        "not a party to any contract or agreement involving users of EquineSync, the platform, or services.",
    ),
}


def text_sha256(kind: str) -> str:
    """The hash of the exact text shown for `kind`, kept with each agreement."""
    return hashlib.sha256("\n\n".join(TEXTS[kind]).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return _now().isoformat()


def _agreed_at(entry: Any, kind: str, now: datetime) -> Optional[datetime]:
    """When an agreement to the current words of `kind` was given, or None when there is no such agreement that can be
    read."""
    if not isinstance(entry, dict) or entry.get("version") != VERSION or entry.get("text_sha256") != text_sha256(kind):
        return None
    raw = entry.get("agreed_at")
    if not isinstance(raw, str):
        return None
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if at.tzinfo is None or at > now:
        return None
    return at


def due(user: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """Which text this person must agree to before they see the record now: FULL, SHORT or None."""
    now = now or _now()
    full_at = _agreed_at(user.get(FIELDS[FULL]), FULL, now)
    if full_at is None or now >= full_at + FULL_INTERVAL:
        return FULL
    short_at = _agreed_at(user.get(FIELDS[SHORT]), SHORT, now)
    last = max(full_at, short_at) if short_at else full_at
    return SHORT if now >= last + SHORT_INTERVAL else None


def status(user: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the page needs: the text due (None when nothing is), its paragraphs, the version and the text's hash."""
    kind = due(user, now)
    return {"due": kind, "version": VERSION, "paragraphs": list(TEXTS[kind]) if kind else [],
            "text_sha256": text_sha256(kind) if kind else None}


def agreement_record(kind: str, *, agreed_at: str, ip: Optional[str]) -> Dict[str, Any]:
    """An agreement to `kind`, given now: the route has checked the version shown and the box."""
    return {"version": VERSION, "agreed_at": agreed_at, "text_sha256": text_sha256(kind), "ip": ip}
