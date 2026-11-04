"""Read-only participant/guardian lesson workspace; no staff editing authority."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from core import barn_clock, training_features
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


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get('/my-lessons')
    async def own_lessons(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization, X-Active-Barn'
        view = await workspace(db, user)
        zone = await barn_clock.barn_zone(db, resolve_barn_id(user))  # a lesson happens at the barn: its time reads on the barn's clock
        return {**view, 'barn_timezone': getattr(zone, 'key', None),
                'lesson_requests_available': await _may_ask(db, user, view['riders']),
                'practice_available': training_features.enabled(training_features.PRACTICE)}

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

    return router
