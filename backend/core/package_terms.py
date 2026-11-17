"""Lesson package credit-expiry terms (FF-14-R006).

Founder, 31 Oct 2026: each trainer decides whether a package's lesson credits expire.
If they do, the trainer chooses what happens at expiry: the credits are forfeit (the
default) or refunded, and a refund is issued as account credit or as cash.

The terms are set on the package and snapshotted on each purchase, so a later change to
the package never changes what a buyer accepted. A purchase's credits expire
``expires_after_days`` after they are issued. An expired credit covers no lesson that
starts at or after the expiry; its balance stays as it is. What happens at expiry (a
forfeit record, account credit or a cash refund) is a separate step with Finance and is
not done here: nothing in this module moves money or credits.

Expiry has its own switch (lead, 16 Nov 2026): ``TRAINING_FEATURES=credit_expiry``, which
needs ``packages`` too. While it is off, no package takes or shows expiring terms, a
purchase snapshots none (``snapshot``), and no credit expires (``in_force``).

What switching it on reaches (founder, 16 Nov 2026, "All expiring purchases"): every
purchase whose snapshotted terms say its credits expire, including credits whose date
passed while the switch was off. That is fair because terms are snapshotted only while the
switch is on, and checkout refuses expiring terms the buyer was not shown (``seen_matches``),
so no buyer is held to terms they did not see.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

TERMS_VERSION = 1
MAX_DAYS = 1095  # three years
AT_EXPIRY = ("forfeit", "refund")
REFUND_FORMS = ("account_credit", "cash")


def expiry_on() -> bool:
    """Whether lesson credits may expire at all in this environment."""
    from core import training_features
    return (training_features.enabled(training_features.PACKAGES)
            and training_features.enabled(training_features.CREDIT_EXPIRY))


def expiring(purchase: Dict[str, Any]) -> bool:
    """Whether a purchase's snapshotted terms say its credits expire."""
    terms = purchase.get("credit_expiry")
    return isinstance(terms, dict) and terms.get("expires") is True


def in_force(purchase: Dict[str, Any]) -> bool:
    """Whether a purchase's expiry acts now: its terms say the credits expire, and expiry is on."""
    return expiring(purchase) and expiry_on()


def snapshot(terms: Any) -> Optional[Dict[str, Any]]:
    """The terms a purchase made now keeps: the package's expiring terms while expiry is on;
    otherwise none, so the purchase never expires, whatever the package stored."""
    if not (isinstance(terms, dict) and terms.get("expires") is True and expiry_on()):
        return None
    return dict(terms)


_TERM_FIELDS = ("expires", "expires_after_days", "at_expiry", "refund_form", "terms_version")


def seen_matches(kept: Optional[Dict[str, Any]], seen: Any) -> bool:
    """Whether the buyer was shown the expiring terms a purchase would keep (CodeRabbit, 16 Nov 2026).
    Terms that don't expire need no showing; expiring ones must match what the shop showed, field by field."""
    if kept is None:
        return True
    return isinstance(seen, dict) and all(seen.get(field) == kept.get(field) for field in _TERM_FIELDS)


def clean(raw: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The stored terms for a new package, or None when the package's credits never expire."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"expires", "expires_after_days", "at_expiry", "refund_form"}:
        raise HTTPException(422, "credit_expiry has expires, expires_after_days, at_expiry and refund_form only.")
    expires = raw.get("expires", False)
    if not isinstance(expires, bool):
        raise HTTPException(422, "credit_expiry.expires is true or false.")
    if not expires:
        if any(raw.get(key) is not None for key in ("expires_after_days", "at_expiry", "refund_form")):
            raise HTTPException(422, "Credits that do not expire take no expiry period or expiry action.")
        return None
    if not expiry_on():
        raise HTTPException(422, "Expiring lesson credits are not available yet.")
    days = raw.get("expires_after_days")
    if type(days) is not int or not 1 <= days <= MAX_DAYS:
        raise HTTPException(422, f"credit_expiry.expires_after_days is a whole number of days from 1 to {MAX_DAYS}.")
    at_expiry = "forfeit" if raw.get("at_expiry") is None else raw["at_expiry"]
    if at_expiry not in AT_EXPIRY:
        raise HTTPException(422, "credit_expiry.at_expiry is forfeit or refund.")
    refund_form = raw.get("refund_form")
    if at_expiry == "refund" and refund_form not in REFUND_FORMS:
        raise HTTPException(422, "A refund at expiry is issued as account_credit or cash; choose one.")
    if at_expiry == "forfeit" and refund_form is not None:
        raise HTTPException(422, "Forfeited credits take no refund form.")
    return {"expires": True, "expires_after_days": days, "at_expiry": at_expiry,
            "refund_form": refund_form if at_expiry == "refund" else None, "terms_version": TERMS_VERSION}


def expires_at(terms: Optional[Dict[str, Any]], issued_at: Optional[str]) -> Optional[str]:
    """When a purchase's credits expire, from its snapshotted terms and when they were issued."""
    if not (isinstance(terms, dict) and terms.get("expires")):
        return None
    issued = _instant(issued_at)
    days = terms.get("expires_after_days")
    if issued is None or type(days) is not int or days < 1:
        raise ValueError("The package's expiry terms or issue time are not readable.")
    return (issued + timedelta(days=days)).isoformat()


def usable_for(purchase: Dict[str, Any], lesson_start: Any, now: Optional[datetime] = None) -> bool:
    """Whether a purchase's credits may cover a lesson starting at ``lesson_start``.

    A lesson that starts before the expiry may use the credit even if it is completed
    after. A lesson whose start can't be read, or has no time zone, is judged at the
    current time. Terms that say the credits expire but carry no readable expiry are
    never usable: fail closed. A lesson moved to an earlier start by its trainer could
    still reach a credit after expiry; the at-expiry step (forfeit or refund due, with
    Finance) takes expired credits out of the balance, which closes that.
    Terms not in force (bought while expiry was off, or expiry off now) never expire.
    """
    if not in_force(purchase):
        return True
    ends = _instant(purchase.get("credit_expires_at"))
    if ends is None:
        return False
    at = _instant(lesson_start) or now or datetime.now(timezone.utc)
    return at < ends


def selection_key(purchase: Dict[str, Any]):
    """Soonest-expiring credits first, then the oldest; credits that never expire last."""
    ends = _instant(purchase.get("credit_expires_at")) if in_force(purchase) else None
    return (ends is None, ends or datetime.max.replace(tzinfo=timezone.utc), str(purchase.get("activated_at") or ""))


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


_PURCHASE_EXPIRY_FIELDS = ("credit_expiry", "credit_expires_at", "credit_expiry_unreadable")


def shown_package(package: Dict[str, Any]) -> Dict[str, Any]:
    """A package as screens see it: no expiry terms while expiry is off, since none would act."""
    if expiry_on() or "credit_expiry" not in package:
        return package
    return {key: value for key, value in package.items() if key != "credit_expiry"}


# The applied outcomes that moved credits (core/trainer_package_expiry FORFEITED, REFUND_DUE): only these stay
# explained while expiry is off. An unreadable or nothing-left outcome moved nothing, and usable_for lets those
# credits cover lessons, so the screens must not say they expired (the lead's reviewer, 17 Nov 2026).
_MOVED_OUTCOMES = frozenset({"forfeited", "refund_due"})


def _credits_moved_at_expiry(purchase: Dict[str, Any]) -> bool:
    """Whether credits sit in the forfeit or the refund due. A lesson reopened after a nothing-left expiry sends its
    credit there (trainer_package_expiry.returned_credit) while the outcome still reads nothing_left."""
    try:
        return int(purchase.get("forfeited_credits") or 0) + int(purchase.get("refund_due_credits") or 0) > 0
    except (TypeError, ValueError):
        return True  # a count that can't be read is shown, not hidden


def shown_purchase(purchase: Dict[str, Any]) -> Dict[str, Any]:
    """A purchase as screens see it: its expiry only while in force, or once an expiry applied to it
    moved its credits (a forfeit or refund due already on record stays explained)."""
    if in_force(purchase) or (purchase.get("expiry_applied_key") and (
            purchase.get("expiry_outcome") in _MOVED_OUTCOMES or _credits_moved_at_expiry(purchase))):
        return purchase
    return {key: value for key, value in purchase.items() if key not in _PURCHASE_EXPIRY_FIELDS}
