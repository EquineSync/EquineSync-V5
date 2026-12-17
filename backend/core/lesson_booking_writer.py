"""The lesson booking an approved lesson request makes (FF-15-R010 slice 3b).

The booking itself lives in routes/operations.py: create_lesson's own checks (rider and horse records, safety stops,
the trainer, the guardian gate) and its fenced insert, so an approval books by exactly the path POST /lessons does.
It is attached to the operations router when that router is built, as the reschedule check is
(core/lesson_reschedule_guard.py), and the lesson-openings router is given that router. The approval's own write
(the request settling) runs in the same transaction as the lesson insert, so a request that changed or was withdrawn
leaves no lesson behind.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Tuple

from fastapi import HTTPException, Request

ATTRIBUTE = "_lesson_booking_writer"


@dataclass(frozen=True)
class BookingReplay:
    """An already committed booking found by a server-only transactional before hook.

    Returning this skips the new insert and its after hook. A normal after hook must
    never return a replay after a second lesson has already been inserted.
    """
    lesson: Dict[str, Any]
    result: Any


def attach(router, book: Callable[..., Awaitable[Tuple[Dict[str, Any], Any]]]) -> None:
    setattr(router, ATTRIBUTE, book)


async def book(router, fields: Dict[str, Any], request: Request, user: Dict[str, Any],
               also: Callable[..., Awaitable[Any]], *, before=None,
               group_join: bool = False) -> Tuple[Dict[str, Any], Any]:
    """Book and settle together. A group join may first validate or replay inside the same transaction.

    ``before`` and ``group_join`` are internal options, never fields accepted from
    an HTTP body. Existing request approvals receive exactly the original call.
    """
    writer = getattr(router, ATTRIBUTE, None) if router is not None else None
    if writer is None:  # fail closed: never an approval that skipped the lesson checks
        raise HTTPException(503, "Lesson booking is unavailable. Try again shortly.")
    options = {}
    if before is not None:
        options["before"] = before
    if group_join:
        options["group_join"] = True
    return await writer(fields, request, user, also, **options)
