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
# #1780: a training substitution's reach, for the horse it would move the session to too (routes/operations.py,
# ``_training_substitution_reach``). Its editor command's preflight asks it of a delegate, so that refusal is a rejected
# command too; the session's other checks stay the route's, as before.
TRAINING_ATTRIBUTE = "_training_substitution_reach"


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


def attach_training(router, reach: Callable[..., Awaitable[None]]) -> None:
    setattr(router, TRAINING_ATTRIBUTE, reach)


async def check_training_reach(router, user: Dict[str, Any], session_row: Dict[str, Any], body: Any) -> None:
    """The delegator's reach for the session's horses and the one ``body`` (TrainingSubstitutionIn) moves it to."""
    reach = getattr(router, TRAINING_ATTRIBUTE, None)
    if reach is None:  # fail closed, as above
        raise HTTPException(503, "Training substitution checks are unavailable. Try again shortly.")
    await reach(user, session_row, body)
