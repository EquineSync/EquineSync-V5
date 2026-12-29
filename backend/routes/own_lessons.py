"""Participant/guardian lesson workspace; no staff editing authority. The one write is a family's own cancel (FF-15-R008).
A family's request to move a lesson is a lesson request (core/lesson_move_requests); its replacements are read here."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from core import barn_clock, lesson_client_cancel, lesson_move_requests, lesson_openings, lesson_questions, training_features
from core.own_lessons import workspace
from core.lesson_preparation import preparation
from core.tenancy import resolve_barn_id


async def _may_ask(db, user, riders) -> bool:
    """Whether this page should offer Find a lesson time: the environment has lesson requests, and this person may ask
    for at least one of these riders (a minor's own login may not, nor anyone whose age is unknown; the server decides)."""
    if not training_features.enabled(training_features.LESSONS):
        return False
    from core.lesson_booking_requests import riders_they_may_ask_for
    return bool(await riders_they_may_ask_for(db, user, [rider['id'] for rider in riders]))


class FamilyCancelIn(BaseModel):
    request_id: str


def build_router(*, db, get_current_user, operations_router=None):
    router = APIRouter()

    @router.get('/my-lessons')
    async def own_lessons(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
        view = await workspace(db, user)
        may_ask = await _may_ask(db, user, view['riders'])
        group_view = {}
        if may_ask and lesson_openings._group_on():
            from core import lesson_group_family
            try:
                bookings = await lesson_group_family.upcoming(db, user)
                group_view = {'group_lessons_available': True, 'group_bookings': bookings}
            except HTTPException as exc:
                if exc.status_code != 503 and not (exc.status_code == 404 and not lesson_openings._group_on()):
                    raise
                # Group storage can fail or the feature can roll back during a read. Keep private lessons
                # available after a fresh workspace authorization, and distinguish an unavailable schedule.
                view = await workspace(db, user)
                may_ask = await _may_ask(db, user, view['riders'])
                if may_ask and lesson_openings._group_on():
                    group_view = {'group_lessons_available': True, 'group_schedule_unavailable': True}
        if lesson_move_requests.available():  # FF-15-R008 A2a: a waiting move shows on its lesson, not "Ask to move it"
            waiting = await lesson_move_requests.waiting_for(db, resolve_barn_id(user), [row['id'] for row in view['lessons']])
            view['lessons'] = [{**row, 'move_waiting': waiting.get(row['id'])} for row in view['lessons']]
        # FF-14-R010 (b): the reader's own question on each use, and whether they may ask now (nothing while it is off).
        await lesson_questions.mark_uses(db, user, view['allowances'])
        zone = await barn_clock.barn_zone(db, resolve_barn_id(user))  # a lesson happens at the barn: its time reads on the barn's clock
        if not lesson_openings._group_on():
            group_view = {}
            for lesson in view['lessons']:
                lesson.pop('group', None)
                lesson.pop('group_cancel_policy', None)
            for row in view['allowances']:  # FF-14-R010 (a): a use names its lesson the same way
                for use in row.get('uses') or []:
                    if isinstance(use.get('lesson'), dict):
                        use['lesson'].pop('group', None)
        return {**view, 'barn_timezone': getattr(zone, 'key', None),
                'lesson_requests_available': may_ask,
                **group_view,
                'practice_available': training_features.enabled(training_features.PRACTICE),
                **({'cancellable_rider_ids': await lesson_client_cancel.cancellable_rider_ids(db, user, [rider['id'] for rider in view['riders']])}
                   if lesson_client_cancel.available() else {}),
                # FF-15-R008 A2a: who may ask to move a lesson, by the same rule as a cancel.
                **({'movable_rider_ids': await lesson_client_cancel.cancellable_rider_ids(db, user, [rider['id'] for rider in view['riders']])}
                   if lesson_move_requests.available() else {})}

    @router.post('/my-lessons/{lesson_id}/cancel')
    async def cancel_my_lesson(lesson_id: str, body: FamilyCancelIn, request: Request, user=Depends(get_current_user)):
        if not lesson_client_cancel.available():
            raise HTTPException(404, 'Not found')
        return await lesson_client_cancel.cancel(db, user, lesson_id, body, request, operations_router=operations_router)

    @router.get('/my-lessons/{lesson_id}/replacements')
    async def my_lesson_replacements(lesson_id: str, response: Response, user=Depends(get_current_user)):
        if not lesson_move_requests.available():
            raise HTTPException(404, 'Not found')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
        return await lesson_move_requests.replacements(db, user, lesson_id)

    @router.get('/my-lessons/{lesson_id}/preparation')
    async def lesson_preparation(lesson_id: str, request: Request, response: Response, user=Depends(get_current_user)):
        headers = {'Cache-Control': 'private, no-store', 'Vary': 'Authorization, X-Active-Barn'}
        try:
            if request.query_params:
                raise HTTPException(422, 'Lesson preparation does not accept additional data requests')
            result = await preparation(db, user, lesson_id)
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **headers}
            raise
        response.headers.update(headers)
        return result

    lesson_questions.register_routes(router, db, get_current_user)  # FF-14-R010 (b), off unless COMMS_FEATURES names it
    return router
