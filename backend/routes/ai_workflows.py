"""Normal authenticated API for prospective AI workflows."""

from fastapi import APIRouter, Depends, Response, Request, HTTPException
from pydantic import ValidationError
from core.ai_workflows import (
    Coordinator,
    Create,
    Command,
    create_id,
    command_key,
    WORKFLOWS,
    COMMANDS,
    command_projection,
    ReadOnlyRejection,
)
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user, create_job):
    router = APIRouter(prefix="/ai/workflows", tags=["ai-workflows"])
    coordinator = Coordinator(db, create_job)

    def private(response):
        response.headers["Cache-Control"] = "no-store, private"

    @router.post("", status_code=201)
    async def create(body: Create, response: Response, user=Depends(get_current_user)):
        private(response)
        return await coordinator.create(body.model_dump(), user)

    @router.get("")
    async def listing(response: Response, user=Depends(get_current_user)):
        from core.ai_workflows import current_actor

        private(response)
        await current_actor(db, user)
        rows = (
            await db[WORKFLOWS]
            .find({"user_id": user["id"], "barn_id": resolve_barn_id(user)})
            .sort("updated_at", -1)
            .limit(25)
            .to_list(25)
        )
        return {"workflows": [await coordinator.projection(w, user) for w in rows]}

    @router.get("/create-requests/{request_id}")
    async def create_receipt(
        request_id: str, response: Response, user=Depends(get_current_user)
    ):
        private(response)
        return await coordinator.response(
            create_id(user, request_id),
            user,
            {"_id": command_key(create_id(user, request_id), request_id)},
        )

    @router.get("/{workflow_id}")
    async def read(
        workflow_id: str, response: Response, user=Depends(get_current_user)
    ):
        private(response)
        return await coordinator.response(workflow_id, user)

    @router.get("/{workflow_id}/commands/{request_id}")
    async def receipt(
        workflow_id: str,
        request_id: str,
        response: Response,
        user=Depends(get_current_user),
    ):
        private(response)
        await coordinator.load(workflow_id, user)
        command = await db[COMMANDS].find_one(
            {
                "_id": command_key(workflow_id, request_id),
                "user_id": user["id"],
                "barn_id": resolve_barn_id(user),
            }
        )
        if not command:
            raise HTTPException(
                404, "No command receipt is available; retain the original request."
            )
        return await coordinator.response(workflow_id, user, command)

    @router.post("/{workflow_id}/commands")
    async def command(
        workflow_id: str,
        body: Command,
        request: Request,
        response: Response,
        user=Depends(get_current_user),
    ):
        private(response)
        try:
            return await coordinator.command(
                workflow_id, body.model_dump(), request, user
            )
        except ReadOnlyRejection as rejected:
            # The free period's refusal, with the receipt beside its words (core/ai_workflows.ReadOnlyRejection).
            from fastapi.encoders import jsonable_encoder
            from fastapi.responses import JSONResponse
            from core import paywall_gate
            refusal = paywall_gate.free_period_read_only_refusal()
            return JSONResponse(
                status_code=refusal.status_code,
                content={"detail": refusal.detail, **jsonable_encoder(rejected.result)},
                headers={**refusal.headers, "Cache-Control": response.headers["Cache-Control"]},
            )
        except ValidationError as exc:
            raise HTTPException(
                422, "Invalid workflow input; no new confirmation was accepted."
            ) from exc

    return router
