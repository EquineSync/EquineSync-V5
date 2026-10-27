"""Siri (iOS App Intents) voice actions: switch, origin and server-side rules.

Founder approval, 27 Oct 2026 (siri-build-plan.md). App Intents call the same
``/api`` routes as the app and carry ``X-Client-Origin: siri``.

``VOICE_FEATURES`` (comma list, unset by default) must name ``siri``;
otherwise every request carrying that origin is refused. This is a rollout
switch, not a security boundary: the same calls are allowed from the app, so
nothing here grants authority. Every route still checks role, barn and facility.

Rules a client-side screen used to carry that a voice client must not skip are
enforced here, starting with the feed-instruction review (Today.jsx asks the
person to load the current instructions before completing a feed task).
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, Mapping, Optional

from fastapi import HTTPException

ENV_VAR = "VOICE_FEATURES"
SIRI = "siri"
ORIGIN_HEADER = "x-client-origin"
REFUSAL = {"code": "voice_actions_unavailable",
           "message": "Voice actions are not available here. Use the EquineSync app."}


def enabled(feature: str = SIRI, env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return feature in {part.strip().lower() for part in raw.split(",") if part.strip()}


def origin_of(headers) -> Optional[str]:
    """``siri`` when the request says it came from Siri, else None."""
    value = (headers.get(ORIGIN_HEADER) if headers is not None else None) or ""
    return SIRI if value.strip().lower() == SIRI else None


class VoiceOriginGate:
    """Pure ASGI: refuse Siri-origin requests while the switch is off."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and not enabled():
            # The first header wins, as Starlette's Request.headers.get reads it.
            raw = next((v for k, v in scope.get("headers") or [] if k.lower() == b"x-client-origin"), b"")
            if origin_of({ORIGIN_HEADER: raw.decode("latin-1")}):
                body = json.dumps({"detail": REFUSAL}).encode()
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


async def feed_plans(db, barn_id: str, task: Dict[str, Any]) -> Optional[list]:
    """Each linked horse's current feed plan, as the Today page loads it before
    a feed completion (GET /horses/{id}/feed). None when the task has no
    linked horse or a linked horse is unavailable: nothing to review."""
    from core import feed_schedule as fs
    horse_ids = task.get("linked_horse_ids") or []
    if not horse_ids:
        return None
    plans = []
    for horse_id in horse_ids:
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
        if not horse:
            return None
        plans.append({"horse_id": horse_id, "feed": await fs.horse_feed_view(db, barn_id=barn_id, horse=horse)})
    return plans


def instruction_binding(task: Dict[str, Any], plans: Optional[list] = None) -> str:
    """What a person reviews before completing a feed task: the task's own
    instructions and every linked horse's current feed plan. A changed meal,
    not only a changed task, invalidates an earlier read-back."""
    return hashlib.sha256(json.dumps(
        [task.get("id"), task.get("updated_at"), task.get("template_id"),
         task.get("linked_horse_ids"), task.get("payload"), plans],
        sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


async def require_feed_review(db, *, task_id: str, user: Dict[str, Any], tenant_id: str,
                              client_completion_id: str, binding: Optional[str]) -> None:
    """A Siri completion of a feed task must name the instructions it read back.

    An exact replay of an already recorded completion passes: completing the
    task changes it, so the binding a retry carries is stale by design."""
    from core.tenancy import resolve_barn_id
    barn_id = resolve_barn_id(user)
    task = await db.tasks.find_one({"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id}, {"_id": 0})
    if not task or task.get("category") != "feed":
        return  # not found is the engine's answer; other categories have no review rule
    if await db.task_completions.find_one({"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id,
                                           "client_completion_id": client_completion_id}, {"_id": 1}):
        return
    plans = await feed_plans(db, barn_id, task)
    if plans is None:
        raise HTTPException(409, {"code": "feed_plan_unavailable",
                                  "message": "This feed task has no horse with a readable feed plan. Use the app."})
    if binding != instruction_binding(task, plans):
        raise HTTPException(409, {"code": "feed_instructions_review_required",
                                  "message": "The feeding instructions changed or were not read back. "
                                             "Hear the current instructions, then confirm again."})
