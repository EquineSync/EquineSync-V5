"""Private party nomination and planning review, under both environment switches."""
from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response

from core import event_estimate_reviews as reviews


def build_router(*, db, get_current_user):
    def available(response: Response):
        if not reviews.enabled():
            raise HTTPException(404, "Not found")
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(dependencies=[Depends(available)])
    party = "/training-events/{event_id}/estimate/{rider_id}/designations"
    personal = "/event-estimate-designations"

    @router.get(party + "/choices")
    async def choices(event_id: str, rider_id: str, q: str = Query("", max_length=120), user=Depends(get_current_user)):
        return await reviews.choices(db, user, event_id, rider_id, q)

    @router.post(party + "/lookup")
    async def lookup(event_id: str, rider_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        if not isinstance(body.get("email"), str):
            raise HTTPException(422, "Enter a complete email address.")
        return await reviews.choices(db, user, event_id, rider_id, email=body["email"])

    @router.post(party)
    async def nominate(event_id: str, rider_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "nominate", body, event=event_id, rider=rider_id)

    @router.post(party + "/withdraw")
    async def withdraw(event_id: str, rider_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "withdraw", body, event=event_id, rider=rider_id)

    @router.post(party + "/send-again")
    async def send_again(event_id: str, rider_id: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """FF-36-R001: a nominator shares the current estimate again after the last one expired unanswered."""
        return await reviews.command(db, user, "send_again", body, event=event_id, rider=rider_id)

    @router.get(personal + "/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return await reviews.listings(db, user, capability=True)

    @router.get(personal)
    async def assignments(user=Depends(get_current_user)):
        return await reviews.listings(db, user)

    @router.get(personal + "/subjects")
    async def subjects(user=Depends(get_current_user)):
        return await reviews.subjects(db, user)

    @router.post(personal + "/{identity}/accept")
    async def accept(identity: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "accept", body, identity=identity)

    @router.post(personal + "/{identity}/end")
    async def end(identity: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "end", body, identity=identity)

    @router.get(personal + "/{identity}/review")
    async def review(identity: str, user=Depends(get_current_user)):
        return await reviews.review(db, user, identity)

    @router.post(personal + "/{identity}/review")
    async def respond(identity: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "respond", body, identity=identity)

    @router.post(personal + "/{identity}/review/recover-current")
    async def recover(identity: str, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        return await reviews.command(db, user, "recover", body, identity=identity)

    return router
