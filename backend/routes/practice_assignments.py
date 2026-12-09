"""Rider practice checklists, self-reports and trainer responses (FF-16). See core/practice_assignments.py.

Practice reads and writes require the practice switch. The grantor can find and
withdraw existing photo consent independently of the practice and media switches.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

from core import audit, practice_media, training_features
from core import practice_assignments as pa


def build_router(*, db, get_current_user) -> APIRouter:
    from routes.rider_programs import build_router as programs_router
    router = APIRouter(tags=["practice"])
    router.include_router(programs_router(db=db, get_current_user=get_current_user))

    def _on() -> None:
        if not training_features.enabled(training_features.PRACTICE):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, kind: str, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=kind, resource_id=resource_id,
                           outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/practice/available")
    async def practice_available(user=Depends(get_current_user)):
        _on()
        if training_features.enabled(training_features.RIDER_PROGRAMS) and user.get("role") == "trainer":
            return {"available": True, "rider_programs": True}
        return {"available": True}

    # FF-16-R001: the rider's profile and context, for staff and the rider's own family.
    @router.get("/riders/{rider_id}/profile")
    async def rider_profile_view(rider_id: str, response: Response, user=Depends(get_current_user)):
        from core import rider_profile
        _on()
        view = await rider_profile.profile(db, user, rider_id)
        if training_features.enabled(training_features.RIDER_PROGRAMS):
            from core import rider_programs
            response.headers["Cache-Control"] = "private, no-store"
            try:
                view["rider_program"] = await rider_programs.progress(db, user, rider_id)
            except HTTPException as error:
                if error.status_code not in (403, 404):
                    raise
        return view

    # FF-16-R009: the rider's recorded history, and a side-by-side comparison with no score.
    @router.get("/riders/{rider_id}/history")
    async def rider_history_view(rider_id: str, user=Depends(get_current_user)):
        from core import rider_history
        _on()
        return await rider_history.history(db, user, rider_id)

    @router.get("/riders/{rider_id}/history/compare")
    async def rider_history_compare(rider_id: str, select: str = "", user=Depends(get_current_user)):
        from core import rider_history
        _on()
        return await rider_history.compare(db, user, rider_id, select)

    @router.get("/riders/{rider_id}/practice")
    async def staff_view(rider_id: str, user=Depends(get_current_user)):
        _on()
        return await pa.staff_view(db, user, rider_id)

    @router.post("/riders/{rider_id}/practice-items")
    async def add_item(rider_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await pa.add_item(db, user, rider_id, body)
        await _audit("practice_item.added", user, request, "practice_item", view["id"],
                     {"rider_id": rider_id, "ai_drafted": bool(view.get("ai_drafted"))})
        return view

    @router.put("/riders/{rider_id}/practice-order")
    async def reorder(rider_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await pa.reorder(db, user, rider_id, body)
        await _audit("practice_item.reordered", user, request, "rider", rider_id, {"items": len(body["item_ids"])})
        return view

    @router.patch("/practice-items/{item_id}")
    async def change_item(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await pa.change_item(db, user, item_id, body)
        await _audit("practice_item.changed", user, request, "practice_item", item_id, {"version": view["version"], "status": view["status"]})
        return view

    @router.get("/my-practice/{rider_id}")
    async def family_view(rider_id: str, user=Depends(get_current_user)):
        _on()
        return await pa.family_view(db, user, rider_id)

    @router.post("/practice-items/{item_id}/reports")
    async def report(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await pa.report(db, user, item_id, body)
        await _audit("practice_report.submitted", user, request, "practice_report", view["id"], {"item_id": item_id})
        return view

    @router.put("/practice-reports/{report_id}/response")
    async def respond(report_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await pa.respond(db, user, report_id, body)
        await _audit("practice_report.responded", user, request, "practice_report", report_id,
                     {"shared": (view.get("response") or {}).get("shared")})
        return view

    def media_on():
        if not practice_media.enabled():
            practice_media.deny()

    private = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}

    @router.get("/practice-items/{item_id}/media-reviewer")
    async def media_reviewer(item_id: str, response: Response, user=Depends(get_current_user)):
        media_on()
        response.headers.update(private)
        return await practice_media.options(db, user, item_id)

    @router.post("/practice-items/{item_id}/media-consents")
    async def grant_media(item_id: str, response: Response, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        media_on()
        response.headers.update(private)
        return await practice_media.grant(db, user, item_id, body)

    @router.get("/my-practice-photo-consents")
    async def own_photo_consents(response: Response, user=Depends(get_current_user)):
        response.headers.update(private)
        return await practice_media.outstanding(db, user)

    @router.delete("/practice-media/{consent_id}")
    async def revoke_media(consent_id: str, user=Depends(get_current_user)):
        await practice_media.revoke(db, user, consent_id, personal=True)
        return Response(status_code=204, headers=private)

    @router.put("/practice-media/{consent_id}/file")
    async def upload_media(consent_id: str, request: Request, user=Depends(get_current_user)):
        media_on()
        await practice_media.upload(db, user, consent_id, request)
        return Response(status_code=204, headers=private)

    @router.get("/practice-reports/{report_id}/file")
    async def open_media(report_id: str, user=Depends(get_current_user)):
        media_on()
        content = await practice_media.open_file(db, user, report_id)
        return Response(content, media_type=practice_media.MIME, headers={
            **private, "Content-Disposition": 'attachment; filename="practice.png"', "Referrer-Policy": "no-referrer"})

    @router.delete("/practice-reports/{report_id}/file")
    async def revoke_report_media(report_id: str, user=Depends(get_current_user)):
        # The original grantor may withdraw even after their reviewer's role changes.
        from core.tenancy import barn_filter
        row = await db[pa.REPORTS].find_one(barn_filter(user, {"id": report_id, "reported_by_user_id": user["id"]}),
                                             {"private_consent_id": 1})
        if not row or not row.get("private_consent_id"):
            practice_media.deny()
        await practice_media.revoke(db, user, row["private_consent_id"])
        return Response(status_code=204, headers=private)

    return router
