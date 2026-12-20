"""A checkout whose record can't be saved before Stripe is called (the lead on #1670, 7799748398, 17 Dec 2026).

A checkout holds its bill, and for barn and trainer invoices saves a receipt, before it asks Stripe for a session
(``core/invoice_financial_commands.claim``, ``core/financial_effect_claims.claim``). When one of those writes fails,
Stripe has not been called and nothing was charged, so the payer is told the payment didn't start, once this attempt's
own hold has been released. When that release can't be confirmed the hold stays, and the payer is told so. Once Stripe
has been called none of this applies: the outcome is unknown and the hold stays.

Only a checkout's claim asks for this (``release_on_failure=True``). Refunds, voids, credits and adjustments keep
today's behaviour: held on any failure.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable, Iterable

from fastapi import HTTPException

logger = logging.getLogger(__name__)

CODE = "payment_not_recorded"
NOT_STARTED = ("Your payment didn't start, because we couldn't save a record of it. You haven't been charged. "
               "Wait a minute, refresh your bills and try again. If it happens again, contact whoever sent the bill.")
HELD = "You haven't been charged. This bill is on hold while its record is checked. Contact whoever sent the bill."


class PaymentNotRecorded(HTTPException):
    """503 ``payment_not_recorded``. ``held`` says whether the bill is still on hold."""

    def __init__(self, *, held: bool):
        super().__init__(503, {"code": CODE, "message": HELD if held else NOT_STARTED, "held": held})
        self.held = held


def refusal(*, held: bool) -> PaymentNotRecorded:
    return PaymentNotRecorded(held=held)


async def released(steps: Iterable[Callable[[], Awaitable[object]]], *, bill_id: str, attempt_id: str) -> PaymentNotRecorded:
    """Run the release ``steps`` in order (each matched by this attempt's id) and say what the payer is told: that the
    payment didn't start when every step was confirmed, or that the bill is on hold when one could not be."""
    try:
        for step in steps:
            await step()
    except Exception:
        logger.warning("payment_not_recorded: attempt %s on bill %s is still held; its release was not confirmed",
                       attempt_id, bill_id, exc_info=True)
        return refusal(held=True)
    logger.warning("payment_not_recorded: attempt %s on bill %s did not start; its hold was released",
                   attempt_id, bill_id)
    return refusal(held=False)
