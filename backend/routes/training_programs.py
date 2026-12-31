"""Training programs and horse enrollment (FF-13-R001). See core/training_programs.py.

Every route answers 404 unless ``TRAINING_FEATURES`` names ``programs``.
"""
from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from core import audit, handover_notices, training_features
from core import training_days_off as days_off
from core import training_program_work as work
from core import training_program_updates as updates
from core import training_program_week as program_week
from core import training_programs as tp
from core import training_secondary_grants as secondary


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["training-programs"])

    def _on() -> None:
        if not training_features.enabled(training_features.PROGRAMS):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, kind: str, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type=kind,
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get("/training-programs")
    async def list_programs(user=Depends(get_current_user)):
        _on()
        return await tp.list_programs(db, user)

    @router.post("/training-programs")
    async def create_program(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.create_program(db, user, body)
        await _audit("training_program.created", user, request, "training_program", view["id"], {"terms_version": view["terms_version"]})
        return view

    @router.put("/training-programs/{program_id}/terms")
    async def update_terms(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.update_terms(db, user, program_id, body)
        await _audit("training_program.terms_changed", user, request, "training_program", program_id, {"terms_version": view["terms_version"]})
        return view

    @router.post("/training-programs/{program_id}/publish")
    async def publish(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.publish_program(db, user, program_id, body)
        await _audit("training_program.published", user, request, "training_program", program_id,
                     {"version": view["version"], "terms_version": view["terms_version"]})
        return view

    @router.post("/training-programs/{program_id}/draft-terms/decision")
    async def draft_terms(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.decide_draft_terms(db, user, program_id, body)
        await _audit("training_program.draft_terms_decided", user, request, "training_program", program_id,
                     {"decision": body.get("decision"), "terms_version": view["terms_version"]})
        return view

    @router.post("/training-programs/{program_id}/archive")
    async def archive(program_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.archive_program(db, user, program_id, body)
        await _audit("training_program.archived", user, request, "training_program", program_id, {})
        return view

    @router.get("/horses/{horse_id}/training-enrollments")
    async def enrollments(horse_id: str, user=Depends(get_current_user)):
        _on()
        return await tp.enrollments_view(db, user, horse_id)

    @router.post("/training-enrollments")
    async def propose(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.propose_enrollment(db, user, body)
        await _audit("training_enrollment.proposed", user, request, "training_enrollment", view["id"],
                     {"horse_id": view["horse_id"], "program_id": view["program_id"], "terms_version": view["terms_version"]})
        return view

    @router.post("/training-enrollments/{enrollment_id}/decision")
    async def decide(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.decide_enrollment(db, user, enrollment_id, body)
        await _audit("training_enrollment.decided", user, request, "training_enrollment", enrollment_id,
                     {"state": view["state"], "terms_version": view["terms_version"],
                      "handover_from_enrollment_id": view.get("handover_from_enrollment_id")})
        await _audit_handed_over(user, request, view)
        if view.get("handover_from_enrollment_id"):
            await handover_notices.deliver_safely(db, view["id"])
        return view

    @router.post("/training-enrollments/{enrollment_id}/end")
    async def end(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await tp.end_enrollment(db, user, enrollment_id, body)
        await _audit("training_enrollment.ended", user, request, "training_enrollment", enrollment_id, {"effective_to": view["effective_to"]})
        if view.get("handover_from_enrollment_id"):   # a waiting hand-over withdrawn (core.handover_notices)
            await handover_notices.deliver_safely(db, view["id"])
        return view

    @router.post("/training-enrollments/{enrollment_id}/handover")
    async def handover(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        if not training_features.enabled(training_features.ENROLLMENT_HANDOVER):
            raise HTTPException(404, "Not found")
        view = await tp.handover_enrollment(db, user, enrollment_id, body)
        await _audit("training_enrollment.handover_sent", user, request, "training_enrollment", enrollment_id,
                     {"to_enrollment_id": view["to"]["id"], "program_id": view["to"]["program_id"],
                      "state": view["to"]["state"], "effective_from": view["to"]["effective_from"]})
        await _audit_handed_over(user, request, view["to"])
        await handover_notices.deliver_safely(db, view["to"]["id"])
        return view

    @router.get("/training-enrollments/{enrollment_id}/handover-options")
    async def handover_options(enrollment_id: str, user=Depends(get_current_user)):
        # D2: the programs a running training could be handed over to, for whoever may send that hand-over.
        _on()
        if not training_features.enabled(training_features.ENROLLMENT_HANDOVER):
            raise HTTPException(404, "Not found")
        return await tp.handover_options(db, user, enrollment_id)

    @router.post("/training-enrollments/{enrollment_id}/handover-decision")
    async def handover_decision(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                user=Depends(get_current_user)):
        # Behind ``programs`` only, as the owner's decision is: a hand-over sent while enrollment_handover was on can
        # still be finished or declined after it is turned off.
        _on()
        view = await tp.trainer_decide_handover(db, user, enrollment_id, body)
        await _audit("training_enrollment.handover_decided", user, request, "training_enrollment", enrollment_id,
                     {"state": view["state"], "decision": body.get("decision"), "terms_version": view["terms_version"]})
        await _audit_handed_over(user, request, view)
        await handover_notices.deliver_safely(db, view["id"])
        return view

    async def _audit_handed_over(user, request: Request, new: Dict[str, Any]) -> None:
        """When a hand-over has finished, the training it replaced gets its own audit row, once (a replay adds none)."""
        if new.get("state") == "accepted" and new.get("handover_from_enrollment_id") and not await db.audit_log.find_one(
                {"action": "training_enrollment.handed_over", "resource_id": new["handover_from_enrollment_id"]}, {"_id": 1}):
            await _audit("training_enrollment.handed_over", user, request, "training_enrollment",
                         new["handover_from_enrollment_id"], {"to_enrollment_id": new["id"], "effective_from": new["effective_from"]})

    # FF-13-R003/R004/R005/R008/R010: dated work, actual work, completion, exceptions, corrections.
    @router.post("/training-enrollments/{enrollment_id}/work")
    async def plan_work(enrollment_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await work.plan_work(db, user, enrollment_id, body)
        if view["created_dates"]:  # a replay, or a day already planned, writes no new audit row
            await _audit("training_work.planned", user, request, "training_enrollment", enrollment_id, {"dates": view["created_dates"]})
        return view

    @router.get("/training-work/planning-options")
    async def planning_options(cursor: str = "", limit: int = Query(50, ge=1, le=200), user=Depends(get_current_user)):
        _on()
        return await work.planning_options(db, user, cursor, limit)

    @router.get("/training-work/{work_id}/performer-options")
    async def performer_options(work_id: str, cursor: str = "", limit: int = Query(50, ge=1, le=200),
                                user=Depends(get_current_user)):
        _on()
        return await work.performer_options(db, user, work_id, cursor, limit)

    @router.get("/training-work/queue")
    async def work_queue(date: str, user=Depends(get_current_user)):
        _on()
        return await work.queue(db, user, date)

    async def _work_step(action: str, fn, work_id: str, request: Request, body: Dict[str, Any], user):
        _on()
        view = await fn(db, user, work_id, body)
        await _audit(action, user, request, "training_work", work_id, {"state": view["state"], "version": view["version"]})
        return view

    @router.post("/training-work/{work_id}/complete")
    async def complete(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.completed", work.complete, work_id, request, body, user)

    @router.put("/training-work/{work_id}/notes")
    async def notes(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.notes_added", work.add_notes, work_id, request, body, user)

    @router.post("/training-work/{work_id}/brief-update")
    async def brief_update(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.brief_update_decided", work.brief_update, work_id, request, body, user)

    @router.post("/training-work/{work_id}/exception")
    async def exception(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.exception_recorded", work.record_exception, work_id, request, body, user)

    @router.post("/training-work/{work_id}/correction")
    async def correction(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.corrected", work.correct, work_id, request, body, user)

    # FF-13-R006/R007/R009: owner updates, truthful delivery, goal links.
    @router.get("/horses/{horse_id}/training-update-options")
    async def update_options(horse_id: str, date: Optional[str] = None, cursor: Optional[str] = None,
                             user=Depends(get_current_user)):
        _on()
        return await updates.update_options(db, user, horse_id, date, cursor)

    @router.get("/training-work/{work_id}/owner-update/preview")
    async def update_preview(work_id: str, user=Depends(get_current_user), goals: Optional[Literal["shown"]] = None):
        _on()
        # FF-13-R009: goals=shown is sent by an app that shows the goal line; an older app's preview has none
        return await updates.preview(db, user, work_id, goals_shown=goals == "shown")

    @router.post("/training-work/{work_id}/owner-update")
    async def update_publish(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        view = await updates.publish(db, user, work_id, body)
        await _audit("training_owner_update.published", user, request, "training_work", work_id,
                     {"update_id": view["id"], "audience_count": len(view.get("audience_user_ids") or []),
                      "notice": view["delivery"]["notice"]})
        await _email_readers(view["id"], user)
        return view

    async def _email_readers(update_id: str, user) -> None:
        """FF-29-R009 part (b2), COMMS_FEATURES=owner_update_email: queue the update
        for readers who chose an email for each update. Never blocks a publish."""
        from core import owner_update_email as oue
        if not oue.enabled():
            return
        try:
            from core.tenancy import resolve_barn_id
            doc = await db[updates.UPDATES].find_one({"id": update_id, "barn_id": resolve_barn_id(user)}, {"_id": 0})
            if doc:
                await oue.emit_training_update(db, doc, user.get("id"))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("training owner update email event failed for update=%s", update_id)

    @router.get("/horses/{horse_id}/training-updates")
    async def horse_updates(horse_id: str, user=Depends(get_current_user), view: Optional[Literal["family"]] = None):
        _on()
        return await updates.owner_updates(db, user, horse_id, family=view == "family")

    @router.post("/training-work/{work_id}/goals")
    async def link_goals(work_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await _work_step("training_work.goals_linked", updates.link_goals, work_id, request, body, user)

    # FF-13-R009: the practice items this session's trainer keeps, for linking to the session.
    @router.get("/training-work/{work_id}/practice-options")
    async def practice_options(work_id: str, user=Depends(get_current_user)):
        _on()
        return await updates.practice_options(db, user, work_id)

    # FF-13-R002: a horse's week side by side, with no workload verdict.
    @router.get("/horses/{horse_id}/training-week")
    async def horse_week(horse_id: str, week_of: str | None = None, user=Depends(get_current_user),
                         rides: Optional[Literal["shown"]] = None, days_off: Optional[Literal["shown"]] = None):
        _on()
        # FF-13-R002 C2: rides=shown is sent by an app that shows rider-added rides; an older app's week has none.
        # C3: days_off=shown likewise, by an app that shows planned days off.
        return await program_week.week(db, user, horse_id, week_of, rides_shown=rides == "shown",
                                       days_off_shown=days_off == "shown")

    # FF-13-R002 C3: a planned day off on the horse's week. Nobody is notified (founder, 24 Dec 2026).
    @router.post("/horses/{horse_id}/training-week/days-off", status_code=201)
    async def plan_day_off(horse_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _on()
        out = await days_off.plan(db, user, horse_id, body)
        if not out.pop("replayed"):   # a request sent again is answered as the first was, with no second audit row
            await _audit("training_day_off.planned", user, request, "training_day_off", out["day_off"]["id"],
                         {"horse_id": horse_id, "date": out["date"], "recorded_as": out["day_off"]["recorded_as"]})
        return out

    @router.post("/horses/{horse_id}/training-week/days-off/{day_off_id}/remove")
    async def remove_day_off(horse_id: str, day_off_id: str, request: Request, body: Optional[Dict[str, Any]] = Body(None),
                             user=Depends(get_current_user)):
        _on()
        out = await days_off.remove(db, user, horse_id, day_off_id, body)
        if not out.pop("replayed"):
            await _audit("training_day_off.removed", user, request, "training_day_off", day_off_id,
                         {"horse_id": horse_id, "date": out["date"]})
        return out

    # Training plan PR B: a temporary specialty or clinic trainer on a horse. 404 unless ``secondary_trainers`` is on too.
    def _secondary_on() -> None:
        _on()
        if not training_features.enabled(training_features.SECONDARY_TRAINERS):
            raise HTTPException(404, "Not found")

    @router.get("/horses/{horse_id}/secondary-trainers")
    async def list_secondary_trainers(horse_id: str, user=Depends(get_current_user)):
        _secondary_on()
        return await secondary.list_grants(db, user, horse_id)

    @router.post("/horses/{horse_id}/secondary-trainers")
    async def grant_secondary_trainer(horse_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                      user=Depends(get_current_user)):
        _secondary_on()
        view = await secondary.grant(db, user, horse_id, body)
        if not view.get("replayed"):
            await _audit("training_secondary_grant.granted", user, request, "training_secondary_grant", view["id"],
                         {"horse_id": view["horse_id"], "trainer_user_id": view["trainer_user_id"], "kind": view["kind"],
                          "granted_as": view["granted_as"]})
        return view

    @router.post("/secondary-trainers/{grant_id}/end")
    async def end_secondary_trainer(grant_id: str, request: Request, body: Dict[str, Any] = Body(...),
                                    user=Depends(get_current_user)):
        _secondary_on()
        view = await secondary.end_grant(db, user, grant_id, body)
        if not view.get("replayed"):
            await _audit("training_secondary_grant.ended", user, request, "training_secondary_grant", view["id"],
                         {"horse_id": view["horse_id"], "trainer_user_id": view["trainer_user_id"]})
        return view

    return router
