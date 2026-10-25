"""Optional billing-context assistance. No issuer or provider activation here."""
from fastapi import APIRouter, Depends, Request, Response
from core.ai_invoice_drafts import Bridge, Scope, Prepare, Review, Confirm, current_actor, enabled, recovery_enabled
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user, create_job, create_invoice, provider_configured=True):
    async def private_response(response: Response):
        response.headers['Cache-Control'] = 'no-store, private'

    router = APIRouter(prefix='/billing/ai-invoice-drafts', tags=['billing-ai-drafts'], dependencies=[Depends(private_response)])
    bridge = Bridge(db, create_job, create_invoice)

    @router.get('/capabilities')
    async def capabilities(user=Depends(get_current_user)):
        # Do not expose financial choices or private data on an ineligible role.
        from fastapi import HTTPException
        try:
            actor = await current_actor(db, user, require_activation=False)
        except HTTPException:
            return {'lane': 'billing_invoice_preparation', 'label': 'AI invoice draft preparation', 'available': False, 'recovery_available': False, 'manual_path': None, 'reason': 'Current facility invoice authority is required.'}
        available = enabled() and create_invoice is not None and provider_configured
        # `available` stays the generation answer existing clients read.
        # FF-38-R004: recovery is reported separately so a lane that is off
        # can still show existing preparations and their receipts truthfully.
        return {'lane': 'billing_invoice_preparation', 'label': 'AI invoice draft preparation', 'manual_path': '/billing', 'available': available,
                'recovery_available': recovery_enabled(),
                'reason': None if available else 'This optional AI billing lane is not activated or configured. Manual Billing remains available.',
                'issuer_kind': 'facility', 'issuer_id': resolve_barn_id(actor), 'effect': 'unsent_invoice_drafts_only'}

    @router.get('')
    async def list_preparations(user=Depends(get_current_user)):
        return await bridge.list_owned(user, recovery=True)

    @router.post('/context')
    async def context(body: Scope, user=Depends(get_current_user)):
        return await bridge.context(user, body)

    @router.post('', status_code=201)
    async def prepare(body: Prepare, request: Request, user=Depends(get_current_user)):
        if not provider_configured or create_invoice is None:
            from core.ai_invoice_drafts import fail
            fail('ai_invoice_lane_unavailable', 'AI preparation is not configured. Manual Billing remains available.', 503)
        return await bridge.prepare(user, body, request)

    @router.get('/create-receipts/{request_id}')
    async def create_receipt(request_id: str, user=Depends(get_current_user)):
        from core.ai_invoice_drafts import digest
        actor = await current_actor(db, user, recovery=True)
        proposal_id = 'ai_bill_' + digest([resolve_barn_id(actor), actor['id'], request_id])
        return await bridge.read(actor, proposal_id, recovery=True)

    @router.get('/{proposal_id}')
    async def read(proposal_id: str, user=Depends(get_current_user)):
        return await bridge.read(user, proposal_id, recovery=True)

    @router.post('/{proposal_id}/review')
    async def review(proposal_id: str, body: Review, user=Depends(get_current_user)):
        return await bridge.review(user, proposal_id, body)

    @router.post('/{proposal_id}/confirm')
    async def confirm(proposal_id: str, body: Confirm, request: Request, user=Depends(get_current_user)):
        return await bridge.confirm(user, proposal_id, body, request)

    @router.get('/{proposal_id}/commands/{request_id}')
    async def command(proposal_id: str, request_id: str, user=Depends(get_current_user)):
        return await bridge.command(user, proposal_id, request_id, recovery=True)

    @router.get('/{proposal_id}/receipt-check')
    async def receipt_check(proposal_id: str, user=Depends(get_current_user)):
        # Reconciles held confirm receipts from the server's own records. Not a
        # pure read: it publishes owner-confirmed outcomes (idempotent repair),
        # so it must never be cached.
        return await bridge.reconcile(user, proposal_id)

    return router
