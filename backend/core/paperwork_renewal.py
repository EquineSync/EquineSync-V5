"""The barn's saved paperwork interval and its Settings editor."""

from typing import Annotated

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field

from core import audit, recovery_notifications
from core.editor_commands import identity, register_editor_command, version
from core.onboarding_commands import cas_fields
from core.tenancy import resolve_barn_id

ADAPTER = "paperwork_renewal"
INTERVAL_FIELD = "paperwork_renewal_days"
DEFAULT_DAYS = 365
COMMAND_FIELD = "paperwork_renewal_command"
# The field crosses the JSON boundary as a JavaScript number.
RenewalDays = Annotated[int, Field(strict=True, gt=0, le=2**53 - 1)]


class RenewalSettings(BaseModel):
    paperwork_renewal_days: RenewalDays


async def saved_days(db, barn_id):
    row = await db.barns.find_one({"id": barn_id}, {"_id": 0, INTERVAL_FIELD: 1})
    days = (row or {}).get(INTERVAL_FIELD)
    return days if isinstance(days, int) and not isinstance(days, bool) and days > 0 else None


def register(router, db, get_current_user):
    async def snapshot(user):
        key = {"id": resolve_barn_id(user)}
        current = await db.barns.find_one(key, {"_id": 0, INTERVAL_FIELD: 1, COMMAND_FIELD: 1})
        values = {INTERVAL_FIELD: current[INTERVAL_FIELD]} if current and INTERVAL_FIELD in current else {}
        return key, current, values

    async def source(subject_id: str, response: Response, review: bool = False, user=Depends(get_current_user)):
        context = {"adapter": ADAPTER, "subject_id": subject_id, "source_version": "everyday-editor:v1"}
        await recovery_notifications.authorize(db, user, context)
        _, _, values = await snapshot(user)
        response.headers["Cache-Control"] = "no-store"
        result = {"source_version": version(values)}
        if review:
            result["review"] = [{"label": "current barn interval", "values": values}]
        return result

    async def checked_snapshot(user, base):
        key, current, values = await snapshot(user)
        if version(values) != base:
            raise HTTPException(409, "Paperwork renewal changed. Review the current interval before saving.")
        return key, current

    async def preflight(body, user, context, base):
        await checked_snapshot(user, base)

    async def persist_effect(marker):
        await db.paperwork_renewal_editor_effects.update_one(
            {"_id": marker["_id"]}, {"$setOnInsert": {"result": marker["result"]}}, upsert=True,
        )

    async def execute(body, request, user, context, base, request_id):
        key, current = await checked_snapshot(user, base)
        previous = (current or {}).get(COMMAND_FIELD)
        if previous:
            # Preserve proof of the preceding save before CAS can replace its marker.
            await persist_effect(previous)
        fields = body.model_dump()
        result = {"ok": True, "status": "saved", "source_version": version(fields)}
        marker = {"_id": identity(user, ADAPTER, "save", request_id)["_id"], "result": result}
        await cas_fields(db.barns, key, current, {**fields, COMMAND_FIELD: marker})
        await audit.record(
            action="barn.settings.updated", user=user, request=request, resource_type="barn",
            resource_id=key["id"], metadata={"updated_fields": [INTERVAL_FIELD]},
        )
        await persist_effect(marker)
        return result

    async def reconcile(user, context, receipt):
        effect_id = receipt["_id"]
        row = await db.barns.find_one(
            {"id": resolve_barn_id(user), f"{COMMAND_FIELD}._id": effect_id}, {"_id": 0, COMMAND_FIELD: 1},
        )
        marker = row[COMMAND_FIELD] if row else await db.paperwork_renewal_editor_effects.find_one({"_id": effect_id})
        if marker:
            return {"state": "completed", "result": marker["result"]}

    router.add_api_route("/editor-sources/" + ADAPTER, source, methods=["GET"])
    register_editor_command(
        router, db=db, get_current_user=get_current_user, adapter=ADAPTER, action="save", model=RenewalSettings,
        authorize=recovery_notifications.authorize, preflight=preflight, execute=execute, reconcile=reconcile,
    )
