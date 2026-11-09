"""routes/admin_portal/assist.py — the EquineSync admin assist surface (FD-2026-09-09-31).

Audited, reason-required, read-only reach into any account, any horse, and
any facility for EquineSync employees (platform roles), plus the feature
usability view and the Admin / Barn Admin naming rule. The rule and the
composition live in core/platform_assist.py.

* ``GET /admin/portal/assist/search?q=``                     super_admin, platform_admin, support_admin
* ``GET /admin/portal/assist/accounts/{user_id}``             the same; the whole account
* ``GET /admin/portal/assist/horses/{horse_id}``              the same; the whole ledger, unredacted
* ``GET /admin/portal/assist/facilities/{barn_id}``           the same; the facility, its members, horses
* ``GET /admin/portal/assist/features?days=``                 every platform role; usability signals
* ``GET /admin/portal/assist/naming``                         every platform role; the naming rule

Every read writes ``admin.assist.read.<scope>`` with the operator, the
reason, the target, and whether the record holds a minor's data. The four
customer-data reads (search, account, horse, facility) are **fail-closed**
(P01-E, decision D-08): the row must be acknowledged before the view is
returned, otherwise 503 ``audit_unavailable`` and nothing is disclosed. A
lookup of an id that does not exist writes its row (outcome ``not_found``)
before the 404, and a break-glass refusal writes its row (outcome ``denied``)
before the 403, so whether an id exists is never answered unaudited.
``features`` and ``naming`` carry no customer records and stay routine.

Founder 14i (9 Nov 2026): each read may carry an optional ``case_ref``, the
ticket or incident reference when one exists. It is never required; when
given it is stored as ``metadata.case_ref`` on the read's audit row.

The Assist screen sends the reason and the reference as percent-encoded
``X-Assist-Reason`` / ``X-Assist-Case-Ref`` headers, not in the URL, so they stay
out of access logs; the ``reason`` / ``case_ref`` query parameters still work, and
the header wins when both are sent.
"""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, Header, HTTPException, Request

from core import break_glass
from core import platform_assist as assist
from core.permissions import require_platform_role


def register(router, ctx) -> None:
    db = ctx.db
    get_current_user = ctx.get_current_user

    def _require_assist(user) -> None:
        require_platform_role(user, *assist.ASSIST_ROLES)

    async def _not_found(user, request, *, scope, target_kind, target_id, why, ref, message):
        # Whether an id exists is itself a disclosure: record the lookup first (fail-closed), then 404.
        await assist.record_access(db, user, scope=scope, target_kind=target_kind, target_id=target_id, reason=why,
                                   request=request, required=True, case_ref=ref, result="not_found")
        raise HTTPException(404, message)

    async def _denied(user, request, *, scope, target_kind, target_id, why, ref):
        # A break-glass 403 for an existing record differs from a missing one's 404: record it first too.
        await assist.record_access(db, user, scope=scope, target_kind=target_kind, target_id=target_id,
                                   reason=why, request=request, required=True, case_ref=ref, result="denied")

    @router.get("/admin/portal/assist/search")
    async def assist_search(request: Request, q: str = "", case_ref: Optional[str] = None,
                            case_ref_header: Optional[str] = Header(None, alias=assist.CASE_REF_HEADER),
                            user=Depends(get_current_user)):
        _require_assist(user)
        ref = assist.clean_case_ref(assist.from_header_or_query(case_ref_header, case_ref))
        rows = await assist.search_accounts(db, q)
        await assist.record_access(db, user, scope="search", target_kind="user", target_id=None,
                                   reason="account search", request=request, required=True, case_ref=ref,
                                   extra={"query_length": len((q or "").strip()), "results": len(rows)})
        return {"decision": assist.DECISION, "items": rows, "count": len(rows), "limit": assist.SEARCH_LIMIT}

    @router.get("/admin/portal/assist/accounts/{user_id}")
    async def assist_account(user_id: str, request: Request, reason: Optional[str] = None,
                             case_ref: Optional[str] = None,
                             reason_header: Optional[str] = Header(None, alias=assist.REASON_HEADER),
                             case_ref_header: Optional[str] = Header(None, alias=assist.CASE_REF_HEADER),
                             user=Depends(get_current_user)):
        _require_assist(user)
        why = assist.require_reason(assist.from_header_or_query(reason_header, reason))
        ref = assist.clean_case_ref(assist.from_header_or_query(case_ref_header, case_ref))
        view = await assist.account_view(db, user_id)
        if view is None:
            await _not_found(user, request, scope="account", target_kind="user", target_id=user_id, why=why,
                             ref=ref, message="Account not found.")
        if break_glass.enabled():
            # FF-42-R006: horse and invoice records are deep reads; the lookup names them only.
            view = break_glass.limit_account_view(view)
        await assist.record_access(db, user, scope="account", target_kind="user", target_id=user_id, reason=why,
                                   request=request, includes_minor_data=view["includes_minor_data"], required=True,
                                   case_ref=ref)
        return view

    @router.get("/admin/portal/assist/horses/{horse_id}")
    async def assist_horse(horse_id: str, request: Request, reason: Optional[str] = None,
                           case_ref: Optional[str] = None,
                           reason_header: Optional[str] = Header(None, alias=assist.REASON_HEADER),
                           case_ref_header: Optional[str] = Header(None, alias=assist.CASE_REF_HEADER),
                           user=Depends(get_current_user)):
        _require_assist(user)
        why = assist.require_reason(assist.from_header_or_query(reason_header, reason))
        ref = assist.clean_case_ref(assist.from_header_or_query(case_ref_header, case_ref))
        grant = None
        if break_glass.enabled():
            # FF-42-R006 (founder, 27 Oct 2026): a horse's record and ledger need
            # an open emergency access grant for its barn.
            located = await db.horses.find_one({"id": horse_id}, {"_id": 0, "barn_id": 1})
            if located is None:
                await _not_found(user, request, scope="horse", target_kind="horse", target_id=horse_id, why=why,
                                 ref=ref, message="Horse not found.")
            try:
                grant = await break_glass.require_grant(db, user, located.get("barn_id"))
            except HTTPException:
                await _denied(user, request, scope="horse", target_kind="horse", target_id=horse_id, why=why,
                              ref=ref)
                raise
        view = await assist.horse_view(db, horse_id)
        if view is None:
            await _not_found(user, request, scope="horse", target_kind="horse", target_id=horse_id, why=why,
                             ref=ref, message="Horse not found.")
        extra = {"barn_id": (view.get("horse") or {}).get("barn_id")}
        if grant:
            extra["break_glass_grant_id"] = grant["id"]
        await assist.record_access(db, user, scope="horse", target_kind="horse", target_id=horse_id, reason=why,
                                   request=request, includes_minor_data=view["includes_minor_data"], required=True,
                                   extra=extra, case_ref=ref)
        return view

    @router.get("/admin/portal/assist/facilities/{barn_id}")
    async def assist_facility(barn_id: str, request: Request, reason: Optional[str] = None,
                              case_ref: Optional[str] = None,
                              reason_header: Optional[str] = Header(None, alias=assist.REASON_HEADER),
                              case_ref_header: Optional[str] = Header(None, alias=assist.CASE_REF_HEADER),
                              user=Depends(get_current_user)):
        _require_assist(user)
        why = assist.require_reason(assist.from_header_or_query(reason_header, reason))
        ref = assist.clean_case_ref(assist.from_header_or_query(case_ref_header, case_ref))
        grant = None
        if break_glass.enabled():
            try:
                grant = await break_glass.require_grant(db, user, barn_id)
            except HTTPException:
                await _denied(user, request, scope="facility", target_kind="barn", target_id=barn_id, why=why,
                              ref=ref)
                raise
        view = await assist.facility_view(db, barn_id)
        if view is None:
            await _not_found(user, request, scope="facility", target_kind="barn", target_id=barn_id, why=why,
                             ref=ref, message="Facility not found.")
        extra = {"member_count": view["member_count"], "horse_count": view["horse_count"]}
        if grant:
            extra["break_glass_grant_id"] = grant["id"]
        await assist.record_access(db, user, scope="facility", target_kind="barn", target_id=barn_id, reason=why,
                                   request=request, includes_minor_data=view["includes_minor_data"], required=True,
                                   extra=extra, case_ref=ref)
        return view

    @router.get("/admin/portal/assist/features")
    async def assist_features(request: Request, days: int = 30, user=Depends(get_current_user)):
        require_platform_role(user, *assist.FEATURES_ROLES)
        report = await assist.feature_usability(db, days=days)
        await assist.record_access(db, user, scope="features", target_kind="platform", target_id=None,
                                   reason="feature usability review", request=request,
                                   extra={"window_days": report["window_days"]})
        return report

    @router.get("/admin/portal/assist/naming")
    async def assist_naming(user=Depends(get_current_user)):
        require_platform_role(user, *assist.FEATURES_ROLES)
        return assist.naming()
