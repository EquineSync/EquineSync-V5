"""Tenancy helpers (Phase 4A) — canonical barn-scoping primitives.

Pure and dependency-light: NO database access and NO import from ``server.py``.
These establish the FOUNDATION for multi-tenancy — a single canonical barn id,
a legacy-safe resolver (missing => primary), a query-filter builder, and a
document stamper. **Phase 4A does NOT yet apply these to route reads/writes**
(that is Phase 4B); they live here to be unit-tested and adopted incrementally.

Source-of-truth rule: the user DOCUMENT's ``barn_id`` is authoritative for any
authorization/scoping decision — never the JWT claim (the claim is forward-compat
only).

Task-engine alias note: the task engine + ``media`` collection use
``tenant_id="default"`` which maps to canonical ``barn_id="primary"`` for the
founder/demo barn. That reconciliation is deferred to the dedicated Phase 4B
task-engine sub-phase; nothing here touches ``tenant_id``.
"""
from __future__ import annotations

from fastapi import Request  # module level: annotations are strings here, resolved in this module

from contextvars import ContextVar
from typing import Any, Dict, Optional

# Free period slice 1b: the payment gate's answer for the request the facility gate is judging
# (core.paywall_gate.refusal), kept as (user id, barn id, answer), so a handler that narrows what the gate lets through
# reuses it (read_only_refusal) instead of reading it again, and only for the same person in the same barn: the gate is
# also called directly for the same person switched into another barn (core/owner_document_contexts). The gate clears
# it first, before anything else, so an answer kept for an earlier request run in the same task (an in-process
# transport runs successive requests in one task; a server runs each in its own) is never reused.
_UNREAD = object()
_GATE_REFUSAL: ContextVar = ContextVar("paywall_gate_refusal", default=_UNREAD)

PRIMARY_BARN_ID = "primary"


def current_barn_rows(horse: Dict[str, Any]) -> Dict[str, Any]:
    """A horse's health rows in the barn it's at. After a move or a sale to another barn the old barn keeps its originals
    under the same horse id and the new barn holds copies of what travels (horse_moves.carry_health_history), so a read
    by horse id alone mixes both barns and shows each record twice."""
    return {"horse_id": horse.get("id"), "barn_id": horse.get("barn_id")}


def resolve_barn_id(user: Optional[Dict[str, Any]]) -> str:
    """Authoritative barn id for a user document.

    Missing/empty => ``PRIMARY_BARN_ID`` so legacy/backfilled users are never
    locked out (mirrors the ``email_verified`` "missing => verified" pattern).
    """
    if not user:
        return PRIMARY_BARN_ID
    return user.get("barn_id") or PRIMARY_BARN_ID


def barn_filter(user: Optional[Dict[str, Any]], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build a Mongo filter scoped to the user's barn, merged with ``extra``.

    Hardening (Phase 4A): caller-provided ``extra`` can NEVER replace the
    resolved barn scope. ``extra`` is merged first, then the authoritative
    ``barn_id`` is set last so a conflicting ``extra["barn_id"]`` is ignored.
    """
    q: Dict[str, Any] = {}
    if extra:
        q.update(extra)
    q["barn_id"] = resolve_barn_id(user)
    return q


def stamp_barn(user: Optional[Dict[str, Any]], doc: Dict[str, Any]) -> Dict[str, Any]:
    """Stamp the caller's barn id onto a document destined for insert.

    Normalizes to the caller's barn (a document must never be written into
    another barn via this helper). Returns the same dict for chaining.
    """
    doc["barn_id"] = resolve_barn_id(user)
    return doc


# ----------------------------------------------------------------------
# Phase Admin-4b — soft-disable facility enforcement.
#
# A facility (barn) can be soft-disabled by a platform admin from the
# Admin Portal. The barn document then carries `status="disabled"`.
# `make_require_active_facility` returns a FastAPI dependency that:
#
#   - calls `get_current_user` (cached per-request — does not re-decode
#     the JWT or re-read the user doc),
#   - bypasses the gate if the user has a `platform_role` (platform
#     admins must still operate on disabled facilities through the
#     Admin Portal),
#   - reads ONE projected field (`status`) from `barns` for the user's
#     resolved barn id,
#   - raises a generic `403 Facility unavailable` if the barn is
#     disabled.
#
# The dependency is attached at `include_router(..., dependencies=[…])`
# scope on every product/tenant-data router. It is intentionally NOT
# attached to /auth, /admin/portal, /admin (legacy seed), /system, the
# anonymous Stripe webhooks, or any platform-admin-only router —
# see `PHASE_ADMIN_4B_README.md` for the full inventory.
# ----------------------------------------------------------------------
def make_require_active_facility(db, get_current_user):
    """Return a FastAPI dependency that blocks barn-scoped users whose
    facility is soft-disabled. Platform-role users (any value in
    `core.permissions.PLATFORM_ROLES`) always pass through.

    Usage (in `server.py`):

        require_active_facility = make_require_active_facility(db, get_current_user)
        PRODUCT_FACILITY_DEPS = [Depends(require_active_facility)]
        api_router.include_router(build_horses_router(...),
                                  dependencies=PRODUCT_FACILITY_DEPS)

    Codex round-1 hardening: the bypass only fires for KNOWN platform
    roles. A user with `platform_role="hacker"` (or any other
    unrecognised value) is NOT bypassed — they are checked against
    the facility-status gate like any other barn-scoped user. This
    closes the silent-elevation hole where a hand-edited / compromised
    user document could ride past tenancy enforcement by setting a
    garbage `platform_role` value.
    """
    # Imports kept local so this module remains framework-agnostic for
    # the existing pure unit tests on `resolve_barn_id` etc.
    from fastapi import Depends, HTTPException, Request
    from core.permissions import PLATFORM_ROLES, platform_role as _platform_role

    async def _require_active_facility(user=Depends(get_current_user), request: Request = None):
        _GATE_REFUSAL.set(_UNREAD)   # slice 1b: nothing kept from an earlier call is reused (read_only_refusal)
        # Codex round-1 fix: bypass only for KNOWN platform_role
        # values. `platform_role()` lowercases + strips; we check
        # the result against the canonical PLATFORM_ROLES set so an
        # injected unknown role string ("hacker", "admin", "owner",
        # "") falls through to the facility gate.
        if _platform_role(user) in PLATFORM_ROLES and _privileged_ok(user):
            return user  # P01-D (D-03): the bypass needs a privileged session
        # Founder, 10 Nov 2026 ("we need to collect payment info before access is granted"): a self-serve horse owner
        # whose own workspace has no paid plan in force is refused here, before the ghost-barn and dunning paths below
        # (their workspace often has no barns row yet, and the horse-owner dunning carve-out is for paying customers).
        # Pure checks first, so only an account the gate could cover pays its reads: that owner, and, while
        # PAYWALL_GATE_ROLES names the role, a self-serve barn owner or trainer. While it names barn_owner the barn
        # rule costs every management account that is not platform staff one read of their barn, and more only in a
        # barn made by sign-up. PAYWALL_GATE_DISABLED=1 turns it off (core/paywall_gate).
        # The sharing editor's own private-draft calls are let past it (_sharing_draft_call), so an owner can always
        # revoke access they gave, and so are the calls that pay a bill already issued to them (BILL_PAYMENT_ROUTES)
        # and the billing age confirmation's draft, which paying one can need.
        from core import paywall_gate
        # The same refusal in a barn made by sign-up that has never paid (core.paywall_gate, the barn rule).
        # Slice 1b (decision 2, 15 Dec 2026; FINANCE_FEATURES=free_period): when the refused workspace's last plan was
        # a free period that ended unpaid, it is read-only instead: reads pass (_free_period_read_only_passes), a
        # write gets 403 with the free period's words.
        refused = await paywall_gate.refusal(db, user)
        _GATE_REFUSAL.set((user.get("id"), user.get("barn_id"), refused))
        if (refused and not (request is not None and _route_key(request) in BILL_PAYMENT_ROUTES)
                and not await _sharing_draft_call(db, user, request)):
            if refused != paywall_gate.FREE_PERIOD_READ_ONLY:
                raise HTTPException(status_code=paywall_gate.STATUS_CODE, detail=paywall_gate.DETAIL)
            if not _free_period_read_only_passes(request):
                raise paywall_gate.free_period_read_only_refusal()
        barn_id = user.get("barn_id") or resolve_barn_id(user)
        if not barn_id:
            return user
        # Single projected read — hot-path safe. `dunning_restricted` rides
        # along on the same read (G1 dunning engine, core/dunning.py) so
        # this stays a one-query gate rather than two.
        barn = await db.barns.find_one(
            {"id": barn_id}, {"_id": 0, "status": 1, "dunning_restricted": 1, "dunning_read_only": 1},
        )
        if not barn:
            # Ghost barn (legacy / mis-stamped user) — leave to existing
            # tenancy isolation. Do NOT 403 here or legitimate legacy
            # users would lock themselves out.
            return user
        if (barn.get("status") or "").strip().lower() == "disabled":
            # Generic, non-enumerating response — does not reveal whether
            # the barn exists, who disabled it, or why.
            raise HTTPException(status_code=403, detail="Facility unavailable")
        # Dunning day-60 restriction (core/dunning.py). Unlike the disabled
        # check above, this one names the reason: the whole point is to get
        # the account paid up, not to hide why access stopped. A
        # `horse_owner` is never blocked here, at any dunning stage — the
        # founder's explicit data-continuity carve-out — so this check
        # comes after the unconditional `disabled` check but is otherwise
        # independent of it.
        horse_owner = (user.get("role") or "").strip().lower() == "horse_owner"
        from core.dunning import read_only_enabled
        if read_only_enabled():
            # FF-35-R006 (founder, C37): from day 14 past due the barn is read-only, replacing the
            # day-60 block. Reads and exports stay; nothing new is recorded or changed, except payments
            # and safety actions (ALLOWED_WHILE_READ_ONLY, which also lists the reads that are POSTs).
            # A direct call with no request has no method to
            # judge: report_selection's and ai_workflows' late re-checks run inside a gated request, and
            # ai_workflow_cleanup (a background job) only deletes private provider files.
            if ((barn.get("dunning_read_only") or barn.get("dunning_restricted")) and not horse_owner
                    and request is not None and request.method not in ("GET", "HEAD", "OPTIONS")
                    and not _allowed_while_read_only(request)):
                raise HTTPException(status_code=403, detail=READ_ONLY_DETAIL)
            return user
        if barn.get("dunning_restricted") and not horse_owner:
            raise HTTPException(
                status_code=403,
                detail="Account access restricted — subscription payment required",
            )
        return user

    # The module uses postponed annotations and imports Request locally, so FastAPI cannot resolve the
    # string "Request" from this module's globals; give it the class itself.
    _require_active_facility.__annotations__["request"] = Request
    return _require_active_facility


async def require_active_facility_to_write(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The facility gate, called directly just before a write it has no request for: an AI workflow's official save
    rechecks it inside a request the gate already admitted (core/ai_workflows.current_actor). A direct call has no
    method to judge, so the gate lets a workspace read-only after its free period through
    (_free_period_read_only_passes), as it must for a read or a cleanup; told it is a write, this refuses it with the
    free period's 403, as the gate refuses a write it can see (CodeRabbit on #2036). The gate's own answer for this
    call is read, not the payment gate again. Dunning's read-only check is left as it is for a direct call. With
    FINANCE_FEATURES lacking free_period this is the gate alone."""
    from core import paywall_gate
    admitted = await make_require_active_facility(db, lambda: None)(user)
    if _GATE_REFUSAL.get() == (user.get("id"), user.get("barn_id"), paywall_gate.FREE_PERIOD_READ_ONLY):
        raise paywall_gate.free_period_read_only_refusal()
    return admitted


# FF-35-R006: what a read-only barn may still do besides GET, as (method, route template) pairs, so a
# later PUT or DELETE on the same path is not let through. Matched on the route's template, never the URL,
# so a path parameter cannot make one request look like another. test_nonpayment_read_only pins this list
# against the app's gated routes.
ALLOWED_WHILE_READ_ONLY = frozenset({
    # Reads that are POSTs: each handler was read to confirm it records nothing for the barn (an audit
    # row is not a record).
    ("POST", "/api/reports/export"),
    ("POST", "/api/reports/export/file"),
    ("POST", "/api/reports/families/{family}/export"),
    ("POST", "/api/reports/custom-builder"),
    ("POST", "/api/service-provider/reports/{family}/export"),
    ("POST", "/api/staff-portal/payroll-export"),
    ("POST", "/api/payroll-rules/summary"),
    ("POST", "/api/integrations/quickbooks/export"),
    ("POST", "/api/integrations/google-calendar/export"),
    ("POST", "/api/integrations/push-notifications/preview"),
    ("POST", "/api/notifications/digest/preview"),
    ("POST", "/api/notifications/weekly-recap/preview"),
    ("POST", "/api/inbox/gmail/search"),
    ("POST", "/api/recovery-drafts/dispositions"),    # receipts for drafts already discarded: a find, nothing written
    # Customers keep paying the barn's and trainers' invoices (founder, C45, 2 Nov).
    ("POST", "/api/invoices/{invoice_id}/checkout"),
    ("POST", "/api/billing/trainer-invoices/{invoice_id}/checkout"),
    # Safety is never blocked (lead ruling 2 Nov, founder may overrule): a safeguarding report, revoking or
    # restricting a guardian's link (not lifting a restriction), and staff clocking in and out.
    ("POST", "/api/safeguarding/reports"),
    ("POST", "/api/student-profiles/{student_id}/guardian-links/{link_id}/revoke"),
    ("POST", "/api/student-profiles/{student_id}/guardian-links/{link_id}/restrict"),
    ("POST", "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict"),
    ("POST", "/api/student-profiles/editor-commands/care_editor_access_guardian/restrict/withdraw"),   # one that never arrived
    ("POST", "/api/staff-portal/time-clock/clock-in"),
    ("POST", "/api/staff-portal/time-clock/{record_id}/clock-out"),
    # #1588: agreeing to the Authorization Record's disclaimer, without which the page hides the owner's emergency
    # vet instructions. It writes only the person's own agreement, never the barn's records.
    ("POST", "/api/emergency-authorization/disclaimer/agree"),
    # Horse continuity (FF-07-R007; lead 7 Nov, confirmed by the founder 8 Nov 22:29Z): sales between barns,
    # transfers for a minor owner and departures go ahead while the barn is read-only for nonpayment. Each route keeps
    # its own check of who may act; this only stops the barn's nonpayment refusing it. The editor routes are the same
    # create and cancel, as the owner's page sends them, each with its withdraw: closing one that never arrived.
    ("POST", "/api/horse-transfers"),
    ("POST", "/api/horse-stays"),
    ("POST", "/api/horse-transfers/editor-commands/care_editor_transfer/create"),
    ("POST", "/api/horse-transfers/editor-commands/care_editor_transfer/create/withdraw"),
    ("POST", "/api/horse-transfers/{transfer_id}/barn-approve"),
    ("POST", "/api/horse-transfers/{transfer_id}/accept"),
    ("POST", "/api/horse-transfers/{transfer_id}/cancel"),
    ("POST", "/api/horse-transfers/editor-commands/care_editor_transfer/cancel"),
    ("POST", "/api/horse-transfers/editor-commands/care_editor_transfer/cancel/withdraw"),
    ("POST", "/api/horse-stays/{stay_id}/departure"),
    ("POST", "/api/horse-stays/{stay_id}/finish"),
    # The owner's page saves a private draft before it starts a transfer. routes/input_recovery.py opens these for the
    # transfer editor's drafts only, as the gate can't see which editor a draft belongs to.
    ("POST", "/api/recovery-drafts/open"),
    ("PUT", "/api/recovery-drafts/{draft_id}"),
    ("DELETE", "/api/recovery-drafts/{draft_id}"),
})

# The continuity group above (FF-07-R007), confirmed by the founder 8 Nov 22:29Z.
HORSE_CONTINUITY_WHILE_READ_ONLY = frozenset(path for path in ALLOWED_WHILE_READ_ONLY
                                             if path[1].startswith(("/api/horse-transfers", "/api/horse-stays"))
                                             or path in {("POST", "/api/recovery-drafts/open"),
                                                         ("PUT", "/api/recovery-drafts/{draft_id}"),
                                                         ("DELETE", "/api/recovery-drafts/{draft_id}")})
READ_ONLY_DETAIL = ("This barn is read-only until the subscription payment is made. "
                    "Viewing and exporting records still work.")


async def read_only_refusal(db, user: Dict[str, Any], *, free_period: bool = True):
    """The refusal a handler raises for a write the gate lets through but the handler must narrow (FF-07-R007), or
    None. Slice 1b: a workspace read-only after its free period ended unpaid (core.paywall_gate.free_period_read_only,
    FINANCE_FEATURES=free_period) gets the free period's 403, words and code, unless ``free_period`` is False: a call
    the payment gate keeps open to an account it refuses (the sharing editor's and the billing age confirmation's
    drafts, _OPEN_DRAFT_ADAPTERS) is not narrowed more than it is when the account is locked. The facility gate's own
    answer for this request is reused when it has one. Otherwise dunning's, as before: its switch is on, their barn is
    past due, and they're neither a horse owner nor a platform admin in session. With the free-period switch off
    nothing more is read, and nothing kept is looked at: a request the gate has not judged yet (the calendar status
    asks before it while the switch is off) never reuses what it kept for an earlier request in the same task."""
    from core import finance_features, paywall_gate
    if free_period and finance_features.enabled(finance_features.FREE_PERIOD):
        known = _GATE_REFUSAL.get()
        if known is not _UNREAD and known[:2] == (user.get("id"), user.get("barn_id")):
            lapsed = known[2] == paywall_gate.FREE_PERIOD_READ_ONLY
        else:
            lapsed = await paywall_gate.free_period_read_only(db, user)
        if lapsed:
            return paywall_gate.free_period_read_only_refusal()
    from fastapi import HTTPException
    from core.dunning import read_only_enabled
    from core.permissions import PLATFORM_ROLES, platform_role
    if not read_only_enabled() or (user.get("role") or "").strip().lower() == "horse_owner":
        return None
    if platform_role(user) in PLATFORM_ROLES and _privileged_ok(user):
        return None
    barn_id = user.get("barn_id") or resolve_barn_id(user)
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "dunning_read_only": 1, "dunning_restricted": 1}) if barn_id else None
    if barn and (barn.get("dunning_read_only") or barn.get("dunning_restricted")):
        return HTTPException(403, READ_ONLY_DETAIL)
    return None


async def read_only_for(db, user: Dict[str, Any]) -> bool:
    """Whether the person's workspace is read-only (``read_only_refusal``), for the screens' own probes: a medication
    order's ``can_order``, a calendar's ``can_connect``."""
    return await read_only_refusal(db, user) is not None


# Sharing a horse stays open to an owner who has not paid, so access they gave can always be revoked (review,
# 12 Nov 2026). The card saves through its editor (useCareEditor): the editor's source and command routes and the
# sharing routes are on routers behind the payment gate alone (SHARING_ROUTES, make_require_paid_owner_optional_auth),
# and the editor's private draft lives under /recovery-drafts, behind the facility gate. Of the draft calls, only the
# ones that editor makes are let through, and only for a draft of its own adapter: the open names the adapter in its
# body; a call on a draft is judged by the adapter that draft was opened with. Matched on the route template and
# method, never the URL. A failed disposition sweep is ignored by the editor, so it is not listed.
SHARING_ADAPTER = "care_editor_access_sharing"
SHARING_ROUTES = frozenset({
    ("GET", "/api/horses/member-sharing"),
    ("GET", "/api/horses/{horse_id}/member-sharing"),
    ("PUT", "/api/horses/{horse_id}/member-sharing"),
    ("GET", "/api/editor-sources/" + SHARING_ADAPTER),
    ("POST", "/api/editor-commands/" + SHARING_ADAPTER + "/save"),
    ("GET", "/api/editor-commands/" + SHARING_ADAPTER + "/save/{request_id}"),
    ("POST", "/api/editor-commands/" + SHARING_ADAPTER + "/save/withdraw"),   # closing a save that never arrived
})
# Founder 21h, 14 Nov 2026 ("let them pay"; scope, lead 15 Nov 2026): an owner who has not paid EquineSync can still
# pay a bill already issued to them, a barn's, a provider's or a trainer's, because that money is owed to someone else.
# These are the calls My bills makes to list, show and pay such a bill (pages/MyBills, components/
# OwnerBillingCard, OwnerProviderInvoicesCard, TrainerPayerInvoices, BillingAgeConfirmation, HistoricalInvoices, and the
# provider bill's own page). Each route still checks the person may see or pay that bill. Buying anything new (a
# trainer's package), disputes and every product read stay refused. Matched on method and route template, never the
# URL; both payment checks read it (the facility gate and the paid-owner gate).
BILL_PAYMENT_ROUTES = frozenset({
    # what is owed and who pays it
    ("GET", "/api/billing/capabilities"),
    ("GET", "/api/billing/age-eligibility"),
    ("POST", "/api/billing/age-confirmation"),
    ("GET", "/api/billing/age-confirmation/receipts/{request_id}"),
    ("GET", "/api/billing/my-responsibilities"),
    ("GET", "/api/billing/my-history"),
    ("GET", "/api/billing/my-package-purchases"),   # past purchases only; buying one stays refused
    # a barn's bill
    ("GET", "/api/billing/my-invoices"),
    ("POST", "/api/invoices/{invoice_id}/viewed"),
    ("GET", "/api/invoices/{invoice_id}/fee-preview"),
    ("POST", "/api/invoices/{invoice_id}/checkout"),
    ("GET", "/api/invoices/{invoice_id}/document"),
    ("GET", "/api/invoices/{invoice_id}/attachments/{attachment_id}"),
    # a provider's bill
    ("GET", "/api/billing/my-provider-invoices"),
    ("GET", "/api/provider-invoices/payment-options"),
    ("GET", "/api/provider-invoices/{invoice_id}/pricing"),
    ("GET", "/api/provider-invoices/{invoice_id}/branding"),
    ("POST", "/api/provider-invoices/{invoice_id}/checkout"),
    # a trainer's bill
    ("GET", "/api/billing/trainer-invoices"),
    ("GET", "/api/billing/trainer-invoices/{invoice_id}/payment-preview"),
    ("POST", "/api/billing/trainer-invoices/{invoice_id}/checkout"),
    # the payer's own barn credit, and their answer to a request to move it (FF-34-R004; decided 24 Dec 2026): credit
    # stays with the barn it was paid to, so it is theirs to see and answer for whatever their own plan. The billing
    # person's view of an invoice's credit (/api/invoices/{invoice_id}/barn-credit...) is the barn's, and stays gated.
    ("GET", "/api/billing/my-barn-credit"),
    ("GET", "/api/billing/barn-credit-transfers"),
    ("POST", "/api/billing/barn-credit-transfers/{transfer_id}/{answer}"),
})
_OPEN_TO_UNPAID = SHARING_ROUTES | BILL_PAYMENT_ROUTES
# The private drafts an unpaid owner's editors keep (founder 21h; review 15 Nov 2026): the sharing editor's, and the
# billing age confirmation on My bills, which saves its draft before it confirms (components/BillingAgeConfirmation).
BILLING_AGE_ADAPTER = "billing_age_confirmation"
_OPEN_DRAFT_ADAPTERS = frozenset({SHARING_ADAPTER, BILLING_AGE_ADAPTER})
OPEN_DRAFT_ADAPTERS = _OPEN_DRAFT_ADAPTERS   # for the drafts' handler (routes/input_recovery, free period slice 1b)
_SHARING_DRAFT_OPEN = ("POST", "/api/recovery-drafts/open")
_SHARING_DRAFT_CALLS = frozenset({
    ("GET", "/api/recovery-drafts/{draft_id}"),
    ("PUT", "/api/recovery-drafts/{draft_id}"),
    ("DELETE", "/api/recovery-drafts/{draft_id}"),
})


def _route_key(request):
    return (request.method, getattr(request.scope.get("route"), "path_format", None))


async def _sharing_draft_call(db, user, request) -> bool:
    """Whether this request is one of the sharing editor's or the billing age confirmation's own private-draft calls
    (_OPEN_DRAFT_ADAPTERS)."""
    if request is None:
        return False
    key = _route_key(request)
    if key == _SHARING_DRAFT_OPEN:
        try:
            body = await request.json()   # FastAPI has read and cached it for the route already
        except Exception:
            return False
        return isinstance(body, dict) and body.get("adapter") in _OPEN_DRAFT_ADAPTERS
    if key not in _SHARING_DRAFT_CALLS:
        return False
    from uuid import UUID
    from core.input_recovery import COLLECTION
    try:
        draft_id = str(UUID(str(request.path_params.get("draft_id"))))   # as routes/input_recovery stores it
    except (TypeError, ValueError):
        return False
    row = await db[COLLECTION].find_one({"draft_id": draft_id, "user_id": user.get("id")}, {"_id": 0, "adapter": 1})
    return (row or {}).get("adapter") in _OPEN_DRAFT_ADAPTERS


def _allowed_while_read_only(request) -> bool:
    route = request.scope.get("route")
    return (request.method, getattr(route, "path_format", None)) in ALLOWED_WHILE_READ_ONLY


def _free_period_read_only_passes(request) -> bool:
    """What a workspace read-only after its free period may still do (core.paywall_gate.refusal): what a barn read-only
    for nonpayment may (FF-35-R006): reads, and ALLOWED_WHILE_READ_ONLY: the POSTs that are reads (exports, previews),
    payments, the safety and continuity writes (safeguarding, guardians, the time clock, horse transfers and stays) and
    the private drafts' saves, some of which their handlers narrow further (read_only_refusal). A direct call with no
    request has no method to judge and is let through, as the dunning check lets it."""
    return request is None or request.method in ("GET", "HEAD", "OPTIONS") or _allowed_while_read_only(request)


def _privileged_ok(user) -> bool:
    from core import privileged_session
    return privileged_session.ok(user)


def make_require_active_facility_optional_auth(db, security):
    """Phase 15 variant of `require_active_facility` for routers that
    mix authenticated tenant endpoints with anonymous Stripe webhooks
    and public marketing routes (e.g. `routes/subscriptions.py`).

    Behaviour:
      * No Authorization header → pass through (anonymous; e.g. a
        Stripe webhook signed via header signature, or a public
        `GET /billing/plans-public`). The downstream route runs.
      * Authorization header is invalid → pass through (the route's
        own `Depends(get_current_user)` will 401 normally).
      * Authenticated user with a KNOWN platform_role → pass through.
      * Authenticated user with a disabled facility → generic
        `403 {"detail": "Facility unavailable"}`. The facility is the
        barn the request works in: the home barn is resolved and
        ``X-Active-Barn`` applied first, as get_current_user does, so a
        member working in another barn is judged by that barn, not
        their home barn. A barn the person doesn't belong to is left to
        the route: a signed-in route's get_current_user refuses it with
        the membership words.

    The dependency reads ONE projected field (`status`) from `barns`
    only when a user is actually decoded (plus the membership read when
    ``X-Active-Barn`` names another barn). It never short-circuits
    auth.
    """
    from fastapi import Depends, HTTPException
    import jwt as _jwt
    from core.active_barn import HEADER as ACTIVE_BARN_HEADER, apply_active_barn
    from core.config import JWT_SECRET, JWT_ALG
    from core.permissions import PLATFORM_ROLES, platform_role as _platform_role

    async def _gate(request: Request, creds=Depends(security)):
        if not creds:
            return None  # anonymous → webhook / public route; pass through
        try:
            payload = _jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
        except Exception:
            # Malformed/expired token — let the route's own auth dep
            # surface the 401 with its normal message.
            return None
        user = await db.users.find_one({"id": payload.get("sub")}, {"_id": 0})
        if not user:
            return None
        if _platform_role(user) in PLATFORM_ROLES:
            # P01-D (D-03): the bypass needs a privileged session, evaluated
            # from this token (this gate runs before get_current_user).
            from core import privileged_session
            verdict = await privileged_session.evaluate(db, user, payload, None)
            if verdict.get("ok"):
                return None
        user = {**user, "barn_id": resolve_barn_id(user)}   # the home barn as get_current_user resolves it
        requested = (request.headers.get(ACTIVE_BARN_HEADER) or "").strip()
        if requested and requested != user["barn_id"]:
            try:
                await apply_active_barn(db, user, requested)
            except HTTPException:
                return None   # not a member there: the route's own get_current_user refuses it
        barn_id = user.get("barn_id") or resolve_barn_id(user)
        if not barn_id:
            return None
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1})
        if barn and (barn.get("status") or "").strip().lower() == "disabled":
            raise HTTPException(status_code=403, detail="Facility unavailable")
        return None

    return _gate


def make_require_paid_owner_optional_auth(db, security):
    """The payment gate alone, for routers mounted without the facility gate whose reads still serve an owner's product
    data (horses, the dashboard, pulse, horse moves, owner intake, the owner's provider and trainer bills and packages;
    lead, 12 Nov 2026). Founder, 10 Nov 2026: "we need to collect payment info before access is granted".

    It changes no one but the accounts core.paywall_gate.applies_to covers (a self-serve horse owner on a paid owner
    plan in their own workspace; a self-serve barn owner or trainer likewise while PAYWALL_GATE_ROLES names the
    role) whose workspace has no paid plan in force and was never paid for: those get 402
    ``payment_required``, and the app sends them to billing; with FINANCE_FEATURES=free_period, one whose last plan was
    a free period that ended unpaid is read-only instead (core.paywall_gate.refusal): its reads pass and a write gets
    403 with the free period's words and code. A paid-once owner in dunning still reads (has_paid's
    carve-out), and PAYWALL_GATE_DISABLED=1 opens everything. Optional auth, like the facility variant above: no token,
    or one that does not decode, passes through so the route's own get_current_user answers, and anonymous routes (a
    webhook) are untouched.

    Refinements (review, 12 Nov 2026):
    - sharing a horse stays open (SHARING_ROUTES, matched on method and route template), so an owner can always revoke
      access they gave;
    - paying a bill already issued stays open (BILL_PAYMENT_ROUTES; founder 21h, 14 Nov 2026), so money owed to someone
      else can always be paid; buying something new does not;
    - the request is judged in the barn it names with ``X-Active-Barn``, as get_current_user does, so an owner working
      in a facility they belong to is not refused where the facility gate lets them in;
    - an account the route itself refuses (suspended, deleted or disabled, signed out everywhere, email not verified,
      awaiting review) is let through to the route, so it gets the route's own answer, not "payment required".

    Cost: every request on these routers whose bearer token decodes, other than the sharing and bill-payment routes, pays one users read
    here (plus a membership check when ``X-Active-Barn`` names another barn), on top of the route's own
    get_current_user. applies_to and barn_rule_may_apply are pure, so only an account one of them fits goes on to
    the reads (has_paid's; for the barn rule, the barn and, for a barn made by sign-up, what follows). With
    FINANCE_FEATURES=free_period, an account so refused pays at most two more (the barn's last plan and its row, read
    once with what has_paid read).
    """
    from fastapi import Depends, HTTPException
    import jwt as _jwt
    from auth_security import session_revoked
    from core.auth import pending_account_blocked
    from core.config import JWT_SECRET, JWT_ALG, user_verification_ok
    from core import paywall_gate, terms_prompt
    from core.active_barn import HEADER as ACTIVE_BARN_HEADER, apply_active_barn

    def _route_refuses(user, payload, path) -> bool:
        # get_current_user's own refusals (core/auth.py), in its order, so they keep their status and words.
        ended = (str(user.get("account_status") or "").strip().lower() in {"suspended", "deleted", "disabled"}
                 or user.get("disabled"))
        return bool(ended or session_revoked(user, payload) or not user_verification_ok(user)
                    or pending_account_blocked(user, path) or terms_prompt.hold_blocks(user, path))

    async def _gate(request: Request, creds=Depends(security)):
        if not creds or _route_key(request) in _OPEN_TO_UNPAID:
            return None
        try:
            payload = _jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
        except Exception:
            return None
        user = await db.users.find_one({"id": payload.get("sub")}, {"_id": 0})
        if user and terms_prompt.hold_enabled():
            # #1587: the hold reads a login's linked profile when its own row records no age, and so does this mirror,
            # or it would stand aside for a hold get_current_user doesn't apply. Only such an account is read for.
            await terms_prompt.load_linked_age(db, user)
        if not user or _route_refuses(user, payload, request.url.path):
            return None
        requested = (request.headers.get(ACTIVE_BARN_HEADER) or "").strip()
        if requested and requested != user.get("barn_id"):
            user = dict(user)
            try:
                await apply_active_barn(db, user, requested)
            except HTTPException:
                return None   # not a member there: the route's own get_current_user refuses it
        refused = await paywall_gate.refusal(db, user)
        if refused == paywall_gate.PAYMENT_REQUIRED:
            raise HTTPException(status_code=paywall_gate.STATUS_CODE, detail=paywall_gate.DETAIL)
        # Slice 1b: read-only after a free period that ended unpaid, as the facility gate judges it.
        if refused == paywall_gate.FREE_PERIOD_READ_ONLY and not _free_period_read_only_passes(request):
            raise paywall_gate.free_period_read_only_refusal()
        return None

    return _gate


async def facility_status_for(db, user: Optional[Dict[str, Any]]) -> str:
    """Return `"active"` or `"disabled"` for the caller's barn.

    Used by `/api/auth/me` so the frontend can render a generic
    facility-unavailable banner without exposing internal state.
    A missing barn doc resolves to `"active"` (legacy-safe).
    """
    if not user:
        return "active"
    barn_id = user.get("barn_id") or resolve_barn_id(user)
    if not barn_id:
        return "active"
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "status": 1})
    if not barn:
        return "active"
    return "disabled" if (barn.get("status") or "").strip().lower() == "disabled" else "active"


# F-25-3 (2 Oct 2026): one barn record. The facility profile the setup wizard
# edits used to live in ``barn`` while everything else (status, plan, Stripe
# Connect, fee policy, billing settings) lives in ``barns``. The profile now
# lives in ``barns`` too. Until the one-time migration has run for a barn, its
# profile is still read from ``barn``; ``profile_in_barns`` on the ``barns`` row
# says which side is authoritative, so a read is never stale either way.
BARN_PROFILE_FIELDS = (
    "name", "facility_type", "disciplines", "address", "timezone", "contact_email", "contact_phone",
    "logo_url", "banner_url", "quiet_hours_enabled", "quiet_hours_start", "quiet_hours_end",
)
BARN_PROFILE_FLAG = "profile_in_barns"


def _has_value(value) -> bool:
    return value not in (None, "", [], {})


def _project(doc, projection):
    if not doc:
        return doc
    wanted = [k for k, v in (projection or {}).items() if v and k != "_id"]
    if not wanted:
        return {k: v for k, v in doc.items() if k != "_id"}
    return {k: doc[k] for k in wanted if k in doc}


async def find_barn_doc(db, barn_id, projection=None):
    """The barn's one record: the ``barns`` row, with the facility profile.

    Every existence check and every read of a barn's name, time zone or
    settings goes through here, so no caller needs to know that an
    un-migrated barn still keeps its profile in the old ``barn`` collection
    (F-25-2 was an invite route that checked only one of the two).
    """
    if not barn_id:
        return None
    platform = await db.barns.find_one({"id": barn_id}, {"_id": 0})
    if platform and platform.get(BARN_PROFILE_FLAG):
        return _project(platform, projection)
    legacy = await db.barn.find_one({"id": barn_id}, {"_id": 0})
    if not platform and not legacy:
        return None
    doc = {**(legacy or {}), **(platform or {})}
    for field in BARN_PROFILE_FIELDS:  # un-migrated: the wizard's collection is authoritative for the profile
        if legacy and _has_value(legacy.get(field)):
            doc[field] = legacy[field]
    return _project(doc, projection)


# barns.id is unique (approved on #1670, 7807512970; the lead's points on #2101, 7807824714): a person's workspace
# created by a checkout and a comp grant in the same instant is one row, and the second insert fails (its callers read
# the row that won, or try again). Startup builds it as a block of its own (core/lifespan.py, "barn_ids").
# MongoDB's default name, on purpose: three saves already make this same index without a name (the barn clock's,
# core/notification_editor_commands.py; core/onboarding_commands.cas_fields; core/care_editor_commands.py), and MongoDB
# refuses one index under two names, so any other name would fail startup's block where a save made it first, and each
# such save where startup did (the independent review of this change).
BARN_ID_INDEX = "id_1"


async def ensure_barn_id_index(db) -> None:
    """The unique index on barns.id. Raises if rows already share an id; startup runs it as a block of its own, so that
    failure is reported on /api/health/ready (which then answers 503) and stops nothing else. The rows are listed by
    scripts/barn_id_duplicate_inventory.py, read-only."""
    await db.barns.create_index([("id", 1)], unique=True, name=BARN_ID_INDEX)


async def write_barn_profile(db, barn_id, fields, *, session=None) -> None:
    """Write facility profile fields to the barn's one record and mark it
    authoritative. Callers pass the whole profile (the settings form does).

    ``session``: barn creation writes a new barn's profile inside its own transaction (core.barn_joining), so a
    creation that does not commit leaves no barn behind. Passed on only when given: older stand-in collections take
    no such argument."""
    await db.barns.update_one({"id": barn_id}, {"$set": {**fields, "id": barn_id, BARN_PROFILE_FLAG: True}}, upsert=True,
                              **({"session": session} if session is not None else {}))
