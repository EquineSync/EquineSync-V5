"""routes/guardian_terms.py — a verified guardian agrees to the Terms of Service and Privacy Policy for a child's login
(#1587 PR 4, core/guardian_terms.py). Both routes 404 unless IDENTITY_FEATURES names guardian_terms and terms_prompt.

  GET  /me/guardian-terms                     the children this guardian is asked to agree for, in every barn
  POST /me/guardian-terms/{student_profile_id} the guardian agrees for one child: the versions shown, then each yes

Mounted without the barn's facility dependencies: the agreement is about the child's account, which isn't one barn's.
The Terms hold still applies (core.auth.get_current_user): a held guardian agrees for themselves first.
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import guardian_terms
from core import signup_requirements as rules
from core.client_ip import client_ip

NOT_LISTED = {"code": "guardian_terms_not_listed",
              "message": "This child isn't on your list. Reload the page to see the current list."}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["guardian-terms"])

    def _require_enabled() -> None:
        if not guardian_terms.enabled():
            raise HTTPException(404, "Not Found")

    async def _listing(user) -> dict:
        return {"terms_version": rules.TERMS_VERSION, "privacy_version": rules.PRIVACY_VERSION,
                "items": await guardian_terms.children_to_agree_for(db, user)}

    @router.get("/me/guardian-terms")
    async def children_to_agree_for(user=Depends(get_current_user)):
        _require_enabled()
        return await _listing(user)

    @router.post("/me/guardian-terms/{student_profile_id}")
    async def agree_for_child(student_profile_id: str, request: Request, payload: dict = Body(default_factory=dict),
                              user=Depends(get_current_user)):
        # As the guardian's own agreement is checked (routes/auth.py /auth/terms/accept): the versions shown first, so
        # a stale page reloads before anything else, then each document's own yes, exactly true.
        _require_enabled()
        refusal = rules.versions_refusal(payload, required=True)
        if refusal:
            raise HTTPException(409, refusal)
        missing = rules.missing_agreements(payload)
        if missing:
            raise HTTPException(422, rules.agreements_refusal(missing))
        try:
            row = await guardian_terms.agree(db, user, student_profile_id, ip=client_ip(request))
        except guardian_terms.NotListed:
            raise HTTPException(404, NOT_LISTED)
        if row is not None:
            # Filed in the child's barn, not the one the guardian is signed in to: this route serves every barn, and
            # the signed-in barn's audit readers have no business with another barn's child. A row is only written
            # for a link proven to the child's barn, so its barn_id is always set.
            await audit.record(
                action="guardian.terms_accepted_for_child", user=user, request=request, barn_id=row["barn_id"],
                resource_type="student_profile", resource_id=row["student_profile_id"],
                metadata={"terms_version": row["terms_version"], "privacy_version": row["privacy_version"],
                          "prior_state": row["prior_state"]},
            )
        return await _listing(user)

    return router
