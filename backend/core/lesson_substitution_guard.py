"""The lesson substitution's own checks, shared by the route and its editor command.

The checks live in routes/operations.py (``_substitution_plan``: the replacement records, a safety stop, the lease
and, on a new horse or rider, its overlaps; they write nothing) and are attached to the operations router when it is
built, as core/lesson_reschedule_guard.py is. The editor-command wrapper (core/finance_editor_commands.py) runs them
in its preflight, so a refused substitution comes back as a rejected command, never as a command left pending; the
route runs them again for direct callers, and its overlap check once more inside its transaction.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from fastapi import HTTPException

ATTRIBUTE = "_lesson_substitution_guard"


def attach(router, check: Callable[..., Awaitable[Dict[str, Any]]], in_scope: Callable[..., Awaitable[bool]]) -> None:
    setattr(router, ATTRIBUTE, (check, in_scope))


def _guard(router):
    guard = getattr(router, ATTRIBUTE, None)
    if guard is None:  # fail closed: never a substitution that skipped its check
        raise HTTPException(503, "Lesson substitution checks are unavailable. Try again shortly.")
    return guard


async def in_scope(router, user: Dict[str, Any], lesson_id: str) -> bool:
    """Whether this user may change this lesson (the route's own scope)."""
    return await _guard(router)[1](user, lesson_id)


async def check(router, user: Dict[str, Any], lesson: Dict[str, Any], body: Any) -> Dict[str, Any]:
    """The substitution's plan, or an HTTPException for a refused one. ``body`` is the route's LessonSubstitutionIn."""
    return await _guard(router)[0](user, lesson, body)
