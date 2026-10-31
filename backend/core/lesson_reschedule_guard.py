"""The manual lesson reschedule's conflict check, shared by the route and its editor command.

The check itself lives in routes/operations.py (it uses that router's guardian and student
helpers) and is attached to the operations router when it is built, so each assembled app uses
its own router's database. The editor-command wrapper (core/finance_editor_commands.py) runs it
in its preflight, so a refused time comes back as a rejected command, never as a command left
pending; the route runs it again for direct callers.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from fastapi import HTTPException

ATTRIBUTE = "_lesson_reschedule_guard"


def attach(router, check: Callable[..., Awaitable[Dict[str, Any]]], in_scope: Callable[..., Awaitable[bool]]) -> None:
    setattr(router, ATTRIBUTE, (check, in_scope))


def _guard(router):
    guard = getattr(router, ATTRIBUTE, None)
    if guard is None:  # fail closed: never a move that skipped its check
        raise HTTPException(503, "Lesson reschedule checks are unavailable. Try again shortly.")
    return guard


async def in_scope(router, user: Dict[str, Any], lesson_id: str) -> bool:
    """Whether this user may move this lesson (the route's own scope)."""
    return await _guard(router)[1](user, lesson_id)


async def check(router, user: Dict[str, Any], lesson: Dict[str, Any], start_time: str, duration_min: Any) -> Dict[str, Any]:
    """{"start_time": the time to store, "warnings": [...]}, or an HTTPException for a refused time."""
    return await _guard(router)[0](user, lesson, start_time, duration_min)
